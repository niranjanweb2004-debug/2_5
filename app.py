# app.py
"""
ShopManager single-file app (dashboard with revenue & best-sellers charts,
customer-required sales, payments, invoices, customer history).
Run:
  pip install flask flask-login flask-sqlalchemy pandas reportlab
  python app.py
"""
import os, uuid, json, re
from datetime import datetime, timedelta
from functools import wraps
from io import BytesIO

from flask import (Flask, render_template, request, redirect, url_for,
                   flash, send_file, jsonify)
from flask_sqlalchemy import SQLAlchemy
from flask_login import (LoginManager, login_user, logout_user, login_required,
                         current_user, UserMixin)
from werkzeug.security import generate_password_hash, check_password_hash
import pandas as pd
from reportlab.lib.pagesizes import A6, landscape
from reportlab.pdfgen import canvas
from reportlab.lib.units import mm

# ---------- CONFIG ----------
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
TEMPLATES_DIR = os.path.join(BASE_DIR, 'templates')
STATIC_DIR = os.path.join(BASE_DIR, 'static')
DB_PATH = os.path.join(BASE_DIR, 'store.db')
SECRET_KEY = os.environ.get('SECRET_KEY', 'dev-secret-change-me')

os.makedirs(TEMPLATES_DIR, exist_ok=True)
os.makedirs(STATIC_DIR, exist_ok=True)
os.makedirs(os.path.join(STATIC_DIR, 'css'), exist_ok=True)
os.makedirs(os.path.join(STATIC_DIR, 'js'), exist_ok=True)

app = Flask(__name__, template_folder=TEMPLATES_DIR, static_folder=STATIC_DIR)
app.config['SECRET_KEY'] = SECRET_KEY
app.config['SQLALCHEMY_DATABASE_URI'] = f"sqlite:///{DB_PATH}"
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
db = SQLAlchemy(app)
login = LoginManager(app)
login.login_view = 'login'

# ---------- HELPERS & MODELS ----------
def gen_id(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"

class RoleEnum:
    ADMIN = "admin"
    CASHIER = "cashier"

class SubscriptionStatus:
    ACTIVE = "active"
    EXPIRED = "expired"
    CANCELLED = "cancelled"

class User(UserMixin, db.Model):
    __tablename__ = 'users'
    user_id = db.Column(db.String, primary_key=True, default=lambda: gen_id("U"))
    name = db.Column(db.String(100))
    email = db.Column(db.String(200), unique=True, index=True, nullable=False)
    password_hash = db.Column(db.String(200), nullable=False)
    role = db.Column(db.String(20), default=RoleEnum.CASHIER)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    subscription = db.relationship('Subscription', uselist=False, backref='user')
    def get_id(self): return self.user_id
    def set_password(self, password): self.password_hash = generate_password_hash(password)
    def check_password(self, password): return check_password_hash(self.password_hash, password)

class Subscription(db.Model):
    __tablename__ = 'subscriptions'
    subscription_id = db.Column(db.String, primary_key=True, default=lambda: gen_id("SUB"))
    user_id = db.Column(db.String, db.ForeignKey('users.user_id'), nullable=False)
    plan = db.Column(db.String(50), nullable=False)
    start_date = db.Column(db.DateTime, default=datetime.utcnow)
    end_date = db.Column(db.DateTime, nullable=False)
    status = db.Column(db.String(20), default=SubscriptionStatus.ACTIVE)
    def is_active(self):
        now = datetime.utcnow()
        return self.status == SubscriptionStatus.ACTIVE and self.end_date >= now
    def days_left(self):
        delta = self.end_date - datetime.utcnow()
        return max(delta.days, 0)

class Customer(db.Model):
    __tablename__ = 'customers'
    customer_id = db.Column(db.String, primary_key=True, default=lambda: gen_id("C"))
    name = db.Column(db.String(200), nullable=False, index=True)
    phone = db.Column(db.String(50), nullable=True, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    sales = db.relationship('Sale', backref='customer', lazy=True)
    payments = db.relationship('Payment', backref='customer', lazy=True)

    def balance(self):
        total_sales = db.session.query(db.func.coalesce(db.func.sum(Sale.total_price),0.0)).filter(Sale.customer_id==self.customer_id).scalar() or 0.0
        total_paid = db.session.query(db.func.coalesce(db.func.sum(Payment.amount),0.0)).filter(Payment.customer_id==self.customer_id).scalar() or 0.0
        return round(total_sales - total_paid, 2)

class Product(db.Model):
    __tablename__ = 'products'
    product_id = db.Column(db.String, primary_key=True, default=lambda: gen_id("P"))
    name = db.Column(db.String(200), nullable=False, index=True)
    price = db.Column(db.Float, nullable=False)
    purchase_price = db.Column(db.Float, nullable=True)
    quantity_in_stock = db.Column(db.Integer, default=0, index=True)
    category = db.Column(db.String(100))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class Sale(db.Model):
    __tablename__ = 'sales'
    sale_id = db.Column(db.String, primary_key=True, default=lambda: gen_id("S"))
    sale_datetime = db.Column(db.DateTime, default=datetime.utcnow)
    total_price = db.Column(db.Float, nullable=False)
    total_cost = db.Column(db.Float, nullable=True)
    cashier_id = db.Column(db.String, db.ForeignKey('users.user_id'), nullable=True)
    customer_id = db.Column(db.String, db.ForeignKey('customers.customer_id'), nullable=True)
    comments = db.Column(db.String, nullable=True)
    items = db.relationship('SaleItem', backref='sale', cascade='all, delete-orphan')
    payments = db.relationship('Payment', backref='sale', lazy=True)

    def amount_paid(self):
        s = db.session.query(db.func.coalesce(db.func.sum(Payment.amount),0.0)).filter(Payment.sale_id==self.sale_id).scalar() or 0.0
        return round(s, 2)
    def due_amount(self):
        return round(self.total_price - self.amount_paid(), 2)

class SaleItem(db.Model):
    __tablename__ = 'sale_items'
    id = db.Column(db.Integer, primary_key=True)
    sale_id = db.Column(db.String, db.ForeignKey('sales.sale_id'))
    product_id = db.Column(db.String, db.ForeignKey('products.product_id'))
    product_name = db.Column(db.String(200))
    quantity_sold = db.Column(db.Integer, nullable=False)
    unit_price = db.Column(db.Float, nullable=False)
    unit_cost = db.Column(db.Float, nullable=True)
    line_total = db.Column(db.Float, nullable=False)

class Payment(db.Model):
    __tablename__ = 'payments'
    payment_id = db.Column(db.String, primary_key=True, default=lambda: gen_id("PAY"))
    customer_id = db.Column(db.String, db.ForeignKey('customers.customer_id'), nullable=True)
    sale_id = db.Column(db.String, db.ForeignKey('sales.sale_id'), nullable=True)
    amount = db.Column(db.Float, nullable=False)
    method = db.Column(db.String(50), nullable=True)
    note = db.Column(db.String, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

with app.app_context():
    db.create_all()

# ---------- LOGIN ----------
@login.user_loader
def load_user(user_id):
    return User.query.get(user_id)

def subscription_required(f):
    @wraps(f)
    def wrapped(*args, **kwargs):
        sub = getattr(current_user, 'subscription', None)
        if not sub or not sub.is_active():
            flash("This feature requires an active subscription. You get a free 7-day trial on registration.", "warning")
            return redirect(url_for('subscription'))
        return f(*args, **kwargs)
    return wrapped

# ---------- TEMPLATES & STATIC AUTO-BUILDER ----------
def ensure_files():
    files = {
        'base.html': BASE_HTML,
        'dashboard.html': DASHBOARD_HTML,
        'products.html': PRODUCTS_HTML,
        'product_form.html': PRODUCT_FORM_HTML,
        'product_lookup.html': PRODUCT_LOOKUP_HTML,
        'sales.html': SALES_HTML,
        'sale_form.html': SALE_FORM_HTML,
        'invoice.html': INVOICE_HTML,
        'login.html': LOGIN_HTML,
        'register.html': REGISTER_HTML,
        'subscription.html': SUBSCRIPTION_HTML,
        'customers.html': CUSTOMERS_HTML,
        'customer_view.html': CUSTOMER_VIEW_HTML,
        'search_customers.html': SEARCH_CUSTOMERS_HTML,
        'customers_due.html': CUSTOMERS_DUE_HTML,
        'customers_advance.html': CUSTOMERS_ADVANCE_HTML
    }
    for name, content in files.items():
        path = os.path.join(TEMPLATES_DIR, name)
        if not os.path.exists(path):
            with open(path, 'w', encoding='utf-8') as f:
                f.write(content)
    css_path = os.path.join(STATIC_DIR, 'css', 'custom.css')
    if not os.path.exists(css_path):
        with open(css_path, 'w', encoding='utf-8') as f:
            f.write(CSS_CONTENT)
    js_path = os.path.join(STATIC_DIR, 'js', 'sale_cart.js')
    if not os.path.exists(js_path):
        with open(js_path, 'w', encoding='utf-8') as f:
            f.write(SALE_CART_JS)
    dash_js = os.path.join(STATIC_DIR, 'js', 'dashboard.js')
    if not os.path.exists(dash_js):
        with open(dash_js, 'w', encoding='utf-8') as f:
            f.write(DASHBOARD_JS)

# ---------- TEMPLATES ----------
BASE_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>ShopManager</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/css/bootstrap.min.css" rel="stylesheet">
<script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
<link rel="stylesheet" href="{{ url_for('static', filename='css/custom.css') }}"></head><body>
<nav class="navbar navbar-expand-lg navbar-dark bg-primary"><div class="container-fluid">
<a class="navbar-brand" href="{{ url_for('dashboard') }}">ShopManager</a>
<div class="d-flex">
{% if current_user.is_authenticated %}
  <span class="navbar-text me-3 text-white">Hi, {{ current_user.name }}</span>
  <a class="btn btn-outline-light btn-sm me-2" href="{{ url_for('subscription') }}">Subscription</a>
  <a class="btn btn-light btn-sm" href="{{ url_for('logout') }}">Logout</a>
{% else %}
  <a class="btn btn-light btn-sm" href="{{ url_for('login') }}">Login</a>
{% endif %}
</div></div></nav>
<div class="container-fluid"><div class="row">
<nav class="col-md-2 bg-light sidebar py-3">
<ul class="nav flex-column">
<li class="nav-item"><a class="nav-link" href="{{ url_for('dashboard') }}">Dashboard</a></li>
<li class="nav-item"><a class="nav-link" href="{{ url_for('products') }}">Products</a></li>
<li class="nav-item"><a class="nav-link" href="{{ url_for('product_lookup') }}">Product Lookup</a></li>
<li class="nav-item"><a class="nav-link" href="{{ url_for('sales') }}">Sales / Billing</a></li>
<li class="nav-item"><a class="nav-link" href="{{ url_for('new_sale') }}">New Sale</a></li>
<li class="nav-item"><a class="nav-link" href="{{ url_for('customers') }}">Customer History</a></li>
<li class="nav-item"><a class="nav-link" href="{{ url_for('search_customers') }}">Search Customer</a></li>
<li class="nav-item"><a class="nav-link" href="{{ url_for('customers_due') }}">Customers with Due</a></li>
<li class="nav-item"><a class="nav-link" href="{{ url_for('customers_advance') }}">Customers with Advance</a></li>
<li class="nav-item"><a class="nav-link" href="{{ url_for('export_products') }}">Export Products</a></li>
<li class="nav-item"><a class="nav-link" href="{{ url_for('export_sales') }}">Export Sales</a></li>
</ul></nav>
<main class="col-md-10 py-4">
{% with messages = get_flashed_messages(with_categories=true) %}
  {% if messages %}
    {% for cat, msg in messages %}
      <div class="alert alert-{{ cat }} alert-dismissible fade show" role="alert">{{ msg }}
        <button type="button" class="btn-close" data-bs-dismiss="alert"></button>
      </div>
    {% endfor %}
  {% endif %}
{% endwith %}
{% block content %}{% endblock %}
</main></div></div>
<script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/js/bootstrap.bundle.min.js"></script>
<script src="{{ url_for('static', filename='js/dashboard.js') }}"></script>
</body></html>"""

DASHBOARD_HTML = """{% extends "base.html" %}{% block content %}
<h2>Dashboard</h2>
<div class="row">
  <div class="col-md-3"><div class="card mb-3 p-3"><h6>Revenue (Total)</h6><h3>₹ {{ '%.2f'|format(total_revenue or 0.0) }}</h3>
  <small class="text-muted">Profit: ₹ {{ '%.2f'|format(total_profit or 0.0) }}</small></div></div>
  <div class="col-md-3"><div class="card mb-3 p-3"><h6>Items Sold</h6><h3>{{ total_items_sold or 0 }}</h3>
  <small class="text-muted">Total bills: {{ total_bills or 0 }}</small></div></div>
  <div class="col-md-6"><div class="card p-3"><h6>Low Stock</h6>
    {% if low_stock %}<ul>{% for p in low_stock %}<li>{{ p.name }} — {{ p.quantity_in_stock }}</li>{% endfor %}</ul>{% else %}<p>No low stock items</p>{% endif %}
  </div></div>
</div>

<div class="row mt-3">
  <div class="col-md-8">
    <div class="card p-3">
      <h6>Due Amounts (Last 30 days)</h6>
      <canvas id="dueChart" style="height:240px;"></canvas>
      <div class="small text-muted mt-2">Chart shows total due per day based on sales created (sales total - payments on that sale).</div>
    </div>
  </div>
  <div class="col-md-4">
    <div class="card p-3">
      <h6>Detail: Customers with due by date</h6>
      <div id="dueList" style="max-height:320px; overflow:auto;"></div>
    </div>
  </div>
</div>

<div class="row mt-4">
  <div class="col-md-6">
    <div class="card p-3">
      <h6>Sales Trend (Last 30 Days - Revenue)</h6>
      <canvas id="revenueChart" style="height:240px;"></canvas>
    </div>
  </div>
  <div class="col-md-6">
    <div class="card p-3">
      <h6>Best Selling Products (Units Sold)</h6>
      <canvas id="bestChart" style="height:240px;"></canvas>
    </div>
  </div>
</div>

<script>
async function loadDueData(){
  const res = await fetch('/api/due_by_day');
  const data = await res.json();
  const labels = data.labels;
  const values = data.values;
  const details = data.details;
  const ctx = document.getElementById('dueChart')?.getContext('2d');
  if(ctx){
    if(window._dueChart) window._dueChart.destroy();
    window._dueChart = new Chart(ctx,{type:'bar',data:{labels:labels,datasets:[{label:'Total Due',data:values,fill:true,tension:0.25}]},options:{responsive:true,scales:{y:{beginAtZero:true}}}});
  }
  const container = document.getElementById('dueList');
  container.innerHTML = '';
  if(details.length===0){ container.innerHTML = '<p>No dues in last 30 days</p>'; return; }
  const byDate = {};
  details.forEach(d=>{
    byDate[d.date] = byDate[d.date] || [];
    byDate[d.date].push(d);
  });
  for(const date of Object.keys(byDate).sort().reverse()){
    const arr = byDate[date];
    const node = document.createElement('div');
    let html = `<strong>${date}</strong><ul>`;
    arr.forEach(it=>{ html += `<li>${it.customer_name || 'Unknown'} ${it.phone ? '('+it.phone+')' : ''} — ₹ ${it.due.toFixed(2)}</li>`; });
    html += '</ul>';
    node.innerHTML = html;
    container.appendChild(node);
  }
}

async function loadRevenue(){
  const res = await fetch('/api/revenue_30_days');
  const data = await res.json();
  const ctx = document.getElementById('revenueChart');
  if(ctx){
      if(window._revChart) window._revChart.destroy();
      window._revChart = new Chart(ctx, {
        type: 'line',
        data: { labels: data.labels, datasets: [{ label: 'Revenue', data: data.values, fill: false, tension: 0.3 }] },
        options: { responsive:true, scales:{ y:{ beginAtZero:true }} }
      });
  }
}

async function loadBest(){
  const res = await fetch('/api/best_sellers');
  const data = await res.json();
  const ctx = document.getElementById('bestChart');
  if(ctx){
      if(window._bestChart) window._bestChart.destroy();
      window._bestChart = new Chart(ctx, {
        type: 'bar',
        data: { labels: data.labels, datasets: [{ label: "Units Sold", data: data.values }] },
        options: { responsive:true, scales:{ y:{ beginAtZero:true }} }
      });
  }
}

document.addEventListener('DOMContentLoaded', ()=>{ loadDueData(); loadRevenue(); loadBest(); });
</script>
{% endblock %}"""

# PRODUCTS, SALES, SALE FORM, INVOICE, CUSTOMERS templates (concise)
PRODUCTS_HTML = """{% extends "base.html" %}{% block content %}<h2>Products</h2><a href="{{ url_for('add_product') }}" class="btn btn-primary mb-3">Add Product</a>
<table class="table table-striped"><thead><tr><th>SKU</th><th>Name</th><th>Price</th><th>Stock</th><th>Category</th><th>Actions</th></tr></thead><tbody>
{% for p in products %}<tr><td>{{ p.product_id }}</td><td>{{ p.name }}</td><td>₹ {{ '%.2f'|format(p.price) }}</td><td>{{ p.quantity_in_stock }}</td><td>{{ p.category or '-' }}</td>
<td><a class="btn btn-sm btn-secondary" href="{{ url_for('edit_product', product_id=p.product_id) }}">Edit</a>
<form style="display:inline" method="post" action="{{ url_for('delete_product', product_id=p.product_id) }}"><button class="btn btn-sm btn-danger" onclick="return confirm('Delete?')">Delete</button></form></td></tr>{% endfor %}
</tbody></table>{% endblock %}"""

PRODUCT_FORM_HTML = """{% extends "base.html" %}{% block content %}<h2>{{ action }} Product</h2>
<form method="post"><div class="mb-3"><label>Name</label><input class="form-control" name="name" required value="{{ product.name if product else '' }}"></div>
<div class="mb-3"><label>Price</label><input class="form-control" name="price" type="number" step="0.01" required value="{{ product.price if product else '' }}"></div>
<div class="mb-3"><label>Purchase Price (optional)</label><input class="form-control" name="purchase_price" type="number" step="0.01" value="{{ product.purchase_price if product and product.purchase_price is not none else '' }}"></div>
<div class="mb-3"><label>Quantity</label><input class="form-control" name="quantity_in_stock" type="number" required value="{{ product.quantity_in_stock if product else 0 }}"></div>
<div class="mb-3"><label>Category</label><input class="form-control" name="category" value="{{ product.category if product else '' }}"></div>
<button class="btn btn-primary">{{ action }}</button> <a href="{{ url_for('products') }}" class="btn btn-secondary">Cancel</a></form>{% endblock %}"""

PRODUCT_LOOKUP_HTML = """{% extends "base.html" %}{% block content %}<h2>Product Lookup</h2>
<div class="mb-3"><input id="lookup" class="form-control" placeholder="Type product name and press Search"></div><button onclick="doSearch()" class="btn btn-primary mb-3">Search</button><div id="results"></div>
<script>async function doSearch(){ const q=document.getElementById('lookup').value.trim(); if(!q){ alert('Enter product name'); return; } const res=await fetch('/api/products?q='+encodeURIComponent(q)+'&limit=50'); const data=await res.json(); const container=document.getElementById('results'); container.innerHTML=''; if(data.length===0){ container.innerHTML='<p>No product found</p>'; return; } let html='<table class=\"table table-sm\"><thead><tr><th>Name</th><th>SKU</th><th>Stock</th><th>Price</th></tr></thead><tbody>'; data.forEach(p=>{ html+=`<tr><td>${p.name}</td><td>${p.product_id}</td><td>${p.quantity_in_stock}</td><td>₹ ${p.price.toFixed(2)}</td></tr>`; }); html+='</tbody></table>'; container.innerHTML=html; }</script>{% endblock %}"""

SALES_HTML = """{% extends "base.html" %}{% block content %}<h2>Sales / Billing</h2><a href="{{ url_for('new_sale') }}" class="btn btn-primary mb-3">New Sale</a>
<table class="table table-striped"><thead><tr><th>Sale ID</th><th>Date</th><th>Customer</th><th>Total</th><th>Paid</th><th>Due</th><th>Actions</th></tr></thead><tbody>
{% for s in sales %}<tr><td>{{ s.sale_id }}</td><td>{{ s.sale_datetime }}</td>
<td>{% if s.customer %}{{ s.customer.name }} {% if s.customer.phone %} ({{ s.customer.phone }}){% endif %}{% else %}-{% endif %}</td>
<td>₹ {{ '%.2f'|format(s.total_price) }}</td><td>₹ {{ '%.2f'|format(s.amount_paid()) }}</td><td>₹ {{ '%.2f'|format(s.due_amount()) }}</td>
<td><a class="btn btn-sm btn-outline-primary" href="{{ url_for('invoice', sale_id=s.sale_id) }}">Invoice</a></td></tr>{% endfor %}</tbody></table>{% endblock %}"""

SALE_FORM_HTML = """{% extends "base.html" %}{% block content %}
<h2>Create Sale / Invoice</h2>
<div class="row mb-3">
  <div class="col-md-6"><input id="product_search" class="form-control" placeholder="Search product by name (type & press Enter or click Add)">
    <div class="small text-muted mt-1">Autocomplete: type name, press Enter or click item.</div><div id="suggestions" class="list-group mt-1"></div>
  </div>
  <div class="col-md-6"><button class="btn btn-secondary" onclick="clearCart()">Clear Cart</button></div>
</div>
<form id="saleForm" method="post" action="{{ url_for('new_sale') }}">
  <input type="hidden" name="cart_json" id="cart_json">
  <div class="row mb-3">
    <div class="col-md-4"><input id="customer_name" class="form-control" name="customer_name" placeholder="Customer name (required)" required></div>
    <div class="col-md-4"><input id="customer_phone" class="form-control" name="customer_phone" placeholder="Mobile number (10 digits) (required)" required></div>
    <div class="col-md-4"><input class="form-control" name="comments" placeholder="Comments / Note (optional)"></div>
  </div>
  <div class="table-responsive"><table class="table table-bordered" id="cart_table">
    <thead><tr><th>Product</th><th>Unit Price</th><th>Qty</th><th>Line Total</th><th></th></tr></thead>
    <tbody id="cart_body"></tbody>
    <tfoot><tr><td colspan="3" class="text-end"><strong>Total:</strong></td><td id="cart_total">₹ 0.00</td><td></td></tr></tfoot>
  </table></div>
  <button type="button" class="btn btn-success" onclick="submitSale()">Create Sale & Save</button>
  <a href="{{ url_for('sales') }}" class="btn btn-secondary">Cancel</a>
</form>
<script src="{{ url_for('static', filename='js/sale_cart.js') }}"></script>

<script>
// client-side validation before submit
function validName(n){ return /^[A-Za-z\\s]{2,}$/.test(n); }
function validPhone(p){ return /^\\d{10}$/.test(p); }

function submitSale(){
  const name = document.getElementById('customer_name').value.trim();
  const phone = document.getElementById('customer_phone').value.trim();
  if(!name){ alert('Customer name is required'); return; }
  if(!phone){ alert('Customer phone is required'); return; }
  if(!validName(name)){ alert('Invalid customer name (letters and spaces only, min 2 chars)'); return; }
  if(!validPhone(phone)){ alert('Invalid phone: must be 10 digits'); return; }
  if(CART.length===0){ alert('Cart empty'); return; }
  const payload = CART.map(x=> ({product_id:x.product_id, qty:x.qty}) );
  document.getElementById('cart_json').value = JSON.stringify(payload);
  document.getElementById('saleForm').submit();
}
</script>
{% endblock %}"""

INVOICE_HTML = """{% extends "base.html" %}{% block content %}
<h2>Invoice: {{ sale.sale_id }}</h2>
<p>Date: {{ sale.sale_datetime }}</p>
<p>Customer: {% if sale.customer %}{{ sale.customer.name }} {% if sale.customer.phone %} ({{ sale.customer.phone }}){% endif %}{% else %}Walk-in{% endif %}</p>
{% if sale.comments %}<p><strong>Note:</strong> {{ sale.comments }}</p>{% endif %}
<table class="table"><thead><tr><th>Product</th><th>Qty</th><th>Unit</th><th>Line Total</th></tr></thead>
<tbody>{% for it in items %}<tr><td>{{ it.product_name }}</td><td>{{ it.quantity_sold }}</td><td>₹ {{ '%.2f'|format(it.unit_price) }}</td><td>₹ {{ '%.2f'|format(it.line_total) }}</td></tr>{% endfor %}</tbody></table>
<h4>Total: ₹ {{ '%.2f'|format(sale.total_price) }}</h4>
<p>Paid: ₹ {{ '%.2f'|format(sale.amount_paid()) }} — Due: ₹ {{ '%.2f'|format(sale.due_amount()) }}</p>

<div class="mt-3">
  <button class="btn btn-success" id="collectBtn">Collect Payment</button>
  <a class="btn btn-primary" href="{{ url_for('invoice_pdf', sale_id=sale.sale_id) }}">Download Receipt</a>
</div>

<div id="collectBox" style="display:none; margin-top:12px;">
  <div class="card p-3">
    <h6>Collect Payment for {{ sale.sale_id }} — Total ₹ {{ '%.2f'|format(sale.total_price) }}</h6>
    <form id="collectForm">
      <div class="row">
        <div class="col-md-3"><input id="collect_amount" class="form-control" placeholder="Amount to collect" required></div>
        <div class="col-md-3"><input id="collect_method" class="form-control" placeholder="Method (cash/upi/card)"></div>
        <div class="col-md-4"><input id="collect_note" class="form-control" placeholder="Note (optional)"></div>
        <div class="col-md-2"><button type="button" id="collectSubmit" class="btn btn-primary">Record Payment</button></div>
      </div>
    </form>
  </div>
</div>

<script>
document.getElementById('collectBtn').onclick = function(){ document.getElementById('collectBox').style.display = 'block'; window.scrollTo(0, document.body.scrollHeight); };

document.getElementById('collectSubmit').onclick = async function(){
  const amt = Number(document.getElementById('collect_amount').value || 0);
  if(!amt || amt<=0){ alert('Enter positive amount'); return; }
  const method = document.getElementById('collect_method').value || null;
  const note = document.getElementById('collect_note').value || null;

  const res = await fetch('{{ url_for("record_payment", sale_id=sale.sale_id) }}', {
    method: 'POST',
    headers: { 'Content-Type':'application/json', 'X-Requested-With':'XMLHttpRequest' },
    body: JSON.stringify({ amount: amt, method: method, note: note })
  });
  const j = await res.json();
  if(j.success){
    alert('Payment recorded');
    location.reload();
  } else {
    alert('Error: ' + (j.error || 'unknown'));
  }
};
</script>
{% endblock %}"""

CUSTOMERS_HTML = """{% extends "base.html" %}{% block content %}<h2>Customers</h2>
<table class="table table-striped"><thead><tr><th>Name</th><th>Phone</th><th>Balance</th><th>Joined</th><th>Actions</th></tr></thead><tbody>
{% for c in customers %}<tr><td>{{ c.name }}</td><td>{{ c.phone or '-' }}</td><td>{% set bal=c.balance() %}{% if bal>0 %}<span class="text-danger">₹ {{ '%.2f'|format(bal) }} (Due)</span>{% elif bal<0 %}<span class="text-success">₹ {{ '%.2f'|format(-bal) }} (Advance)</span>{% else %}₹ 0.00{% endif %}</td><td>{{ c.created_at }}</td>
<td><a class="btn btn-sm btn-primary" href="{{ url_for('view_customer', customer_id=c.customer_id) }}">View</a></td></tr>{% endfor %}
</tbody></table>{% endblock %}"""

CUSTOMER_VIEW_HTML = """{% extends "base.html" %}{% block content %}<h2>Customer: {{ customer.name }}</h2>
<p>Phone: {{ customer.phone or '-' }}</p>
<p>Current Balance: {% set bal=customer.balance() %}{% if bal>0 %}<span class="text-danger">₹ {{ '%.2f'|format(bal) }} (Due)</span>{% elif bal<0 %}<span class="text-success">₹ {{ '%.2f'|format(-bal) }} (Advance)</span>{% else %}₹ 0.00{% endif %}</p>

<h4>Sales</h4>
<table class="table"><thead><tr><th>Sale</th><th>Date</th><th>Total</th><th>Paid</th><th>Due</th><th>Actions</th></tr></thead><tbody>
{% for s in sales %}<tr><td>{{ s.sale_id }}</td><td>{{ s.sale_datetime }}</td><td>₹ {{ '%.2f'|format(s.total_price) }}</td><td>₹ {{ '%.2f'|format(s.amount_paid()) }}</td><td>₹ {{ '%.2f'|format(s.due_amount()) }}</td>
<td><a class="btn btn-sm btn-outline-primary" href="{{ url_for('invoice', sale_id=s.sale_id) }}">Invoice</a></td></tr>{% endfor %}</tbody></table>

<h4>Payments</h4>
<table class="table"><thead><tr><th>Payment ID</th><th>Date</th><th>Amount</th><th>Method</th><th>Note</th></tr></thead><tbody>
{% for p in payments %}<tr><td>{{ p.payment_id }}</td><td>{{ p.created_at }}</td><td>₹ {{ '%.2f'|format(p.amount) }}</td><td>{{ p.method or '-' }}</td><td>{{ p.note or '-' }}</td></tr>{% endfor %}
</tbody></table>
{% endblock %}"""

SEARCH_CUSTOMERS_HTML = """{% extends "base.html" %}{% block content %}<h2>Search Customers</h2>
<form method="get" action="{{ url_for('search_customers') }}" class="mb-3"><div class="row">
<div class="col-md-4"><input class="form-control" name="q" placeholder="Search by name or phone" value="{{ q }}"></div>
<div class="col-md-2"><button class="btn btn-primary">Search</button></div></div></form>
{% if results is defined %}<h4>Results for '{{ q }}'</h4>{% if results|length == 0 %}<p>No matches</p>{% else %}<ul>{% for c in results %}<li><a href="{{ url_for('view_customer', customer_id=c.customer_id) }}">{{ c.name }} — {{ c.phone or '—' }}</a></li>{% endfor %}</ul>{% endif %}{% endif %}{% endblock %}"""

CUSTOMERS_DUE_HTML = """{% extends "base.html" %}{% block content %}<h2>Customers with Due</h2>
<table class="table"><thead><tr><th>Name</th><th>Phone</th><th>Due Amount</th><th>Actions</th></tr></thead><tbody>
{% for c in customers %}{% set bal=c.balance() %}{% if bal>0 %}<tr><td>{{ c.name }}</td><td>{{ c.phone or '-' }}</td><td>₹ {{ '%.2f'|format(bal) }}</td><td><a class="btn btn-sm btn-primary" href="{{ url_for('view_customer', customer_id=c.customer_id) }}">View</a></td></tr>{% endif %}{% endfor %}</tbody></table>{% endblock %}"""

CUSTOMERS_ADVANCE_HTML = """{% extends "base.html" %}{% block content %}<h2>Customers with Advance</h2>
<table class="table"><thead><tr><th>Name</th><th>Phone</th><th>Advance Amount</th><th>Actions</th></tr></thead><tbody>
{% for c in customers %}{% set bal=c.balance() %}{% if bal<0 %}<tr><td>{{ c.name }}</td><td>{{ c.phone or '-' }}</td><td>₹ {{ '%.2f'|format(-bal) }}</td><td><a class="btn btn-sm btn-primary" href="{{ url_for('view_customer', customer_id=c.customer_id) }}">View</a></td></tr>{% endif %}{% endfor %}</tbody></table>{% endblock %}"""

LOGIN_HTML = """{% extends "base.html" %}{% block content %}<h2>Login</h2>
<form method="post"><div class="mb-3"><label>Email</label><input class="form-control" name="email" required></div>
<div class="mb-3"><label>Password</label><input class="form-control" name="password" type="password" required></div><button class="btn btn-primary">Login</button> <a href="{{ url_for('register') }}" class="btn btn-link">Register</a></form>{% endblock %}"""

REGISTER_HTML = """{% extends "base.html" %}{% block content %}<h2>Register</h2>
<form method="post"><div class="mb-3"><label>Name</label><input class="form-control" name="name" required></div>
<div class="mb-3"><label>Email</label><input class="form-control" name="email" type="email" required></div>
<div class="mb-3"><label>Password</label><input class="form-control" name="password" type="password" required></div>
<div class="mb-3"><label>Role</label><select name="role" class="form-control"><option value="cashier" selected>Cashier</option><option value="admin">Admin</option></select></div>
<button class="btn btn-success">Register</button></form>{% endblock %}"""

SUBSCRIPTION_HTML = """{% extends "base.html" %}{% block content %}<h2>Subscription</h2>{% if subscription %}<p>Plan: {{ subscription.plan }}</p><p>Start: {{ subscription.start_date }}</p><p>End: {{ subscription.end_date }}</p><p>Status: {{ subscription.status }}</p><p>Days left: {{ subscription.days_left() }}</p>{% else %}<p>No subscription found.</p>{% endif %}{% endblock %}"""

CSS_CONTENT = """body { font-family: system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial; } .sidebar { min-height: 100vh; } #suggestions { max-height: 250px; overflow:auto; }"""

# SALE_CART_JS (unchanged)
SALE_CART_JS = """
let CART = []; const SUGGEST_LIMIT=20; const suggestionsEl=document.getElementById('suggestions'); const searchInput=document.getElementById('product_search');
async function fetchSuggestions(q){ if(!q) return []; const res=await fetch('/api/products?q='+encodeURIComponent(q)+'&limit='+SUGGEST_LIMIT); return await res.json(); }
if (searchInput) {
  searchInput.addEventListener('keyup', async (e)=>{ const q=e.target.value.trim(); if(e.key==='Enter'){ e.preventDefault(); const list=await fetchSuggestions(q); if(list.length>0){ addProductToCart(list[0]); searchInput.value=''; suggestionsEl.innerHTML=''; } return; } if(q.length<1){ suggestionsEl.innerHTML=''; return; } const list=await fetchSuggestions(q); suggestionsEl.innerHTML=''; list.forEach(p=>{ const a=document.createElement('a'); a.href='#'; a.className='list-group-item list-group-item-action'; a.textContent=p.name+' (₹'+p.price.toFixed(2)+', stock:'+p.quantity_in_stock+')'; a.onclick=(ev)=>{ ev.preventDefault(); addProductToCart(p); searchInput.value=''; suggestionsEl.innerHTML=''; }; suggestionsEl.appendChild(a); }); });
}

function addProductToCart(p){ const existing=CART.find(x=>x.product_id===p.product_id); if(existing){ existing.qty+=1; existing.line_total=existing.qty*existing.unit_price; } else { CART.push({product_id:p.product_id,name:p.name,unit_price:Number(p.price),qty:1,line_total:Number(p.price)}); } renderCart(); }
function renderCart(){ const tbody=document.getElementById('cart_body'); if(!tbody) return; tbody.innerHTML=''; let total=0; CART.forEach((it,idx)=>{ const tr=document.createElement('tr'); tr.innerHTML=`<td>${it.name}</td><td>₹ ${it.unit_price.toFixed(2)}</td><td><input type="number" min="1" class="form-control qty-input" data-idx="${idx}" value="${it.qty}" style="width:100px"></td><td>₹ ${it.line_total.toFixed(2)}</td><td><button class="btn btn-sm btn-danger" data-idx="${idx}">Remove</button></td>`; tbody.appendChild(tr); total+=it.line_total; }); const totalEl=document.getElementById('cart_total'); if(totalEl) totalEl.textContent='₹ '+total.toFixed(2); attachCartEvents(); }
function attachCartEvents(){ document.querySelectorAll('.qty-input').forEach(inp=>{ inp.onchange=(e)=>{ const idx=e.target.dataset.idx; let v=parseInt(e.target.value)||1; CART[idx].qty=v; CART[idx].line_total=CART[idx].unit_price*v; renderCart(); }; }); document.querySelectorAll('button.btn-danger').forEach(btn=>{ btn.onclick=(e)=>{ const idx=e.target.dataset.idx; CART.splice(idx,1); renderCart(); }; }); }
function clearCart(){ CART=[]; renderCart(); }
"""

DASHBOARD_JS = """document.addEventListener('DOMContentLoaded', function(){ });"""

ensure_files()

# ---------- API endpoints ----------
@app.route('/api/products')
@login_required
def api_products():
    q = request.args.get('q','').strip()
    limit = min(int(request.args.get('limit',20)), 200)
    if not q:
        return jsonify([])
    pattern = f"%{q}%"
    results = Product.query.filter(Product.name.ilike(pattern)).order_by(Product.name).limit(limit).all()
    out = [{'product_id': p.product_id, 'name': p.name, 'price': p.price, 'quantity_in_stock': p.quantity_in_stock, 'category': p.category} for p in results]
    return jsonify(out)

# New API: due_by_day for last 30 days (labels, values, details)
@app.route('/api/due_by_day')
@login_required
def api_due_by_day():
    today = datetime.utcnow().date()
    start = today - timedelta(days=29)
    labels = []
    values = []
    details = []
    for d in (start + timedelta(days=i) for i in range(30)):
        labels.append(d.isoformat())
        day_start = datetime(d.year, d.month, d.day)
        day_end = day_start + timedelta(days=1)
        sales = Sale.query.filter(Sale.sale_datetime >= day_start, Sale.sale_datetime < day_end).all()
        total_due = 0.0
        for s in sales:
            due = s.due_amount()
            if due > 0:
                total_due += due
                details.append({'date': d.isoformat(), 'customer_name': (s.customer.name if s.customer else ''), 'phone': (s.customer.phone if s.customer else ''), 'due': due})
        values.append(round(total_due, 2))
    return jsonify({'labels': labels, 'values': values, 'details': details})

# New API: revenue for last 30 days
@app.route('/api/revenue_30_days')
@login_required
def api_revenue_30_days():
    today = datetime.utcnow().date()
    start = today - timedelta(days=29)
    labels = []
    values = []
    for i in range(30):
        d = start + timedelta(days=i)
        day_start = datetime(d.year, d.month, d.day)
        day_end = day_start + timedelta(days=1)
        total = db.session.query(db.func.coalesce(db.func.sum(Sale.total_price), 0.0)).filter(
            Sale.sale_datetime >= day_start, Sale.sale_datetime < day_end
        ).scalar() or 0.0
        labels.append(d.isoformat())
        values.append(float(total))
    return jsonify({'labels': labels, 'values': values})

# New API: best selling products (top 10)
@app.route('/api/best_sellers')
@login_required
def api_best_sellers():
    rows = db.session.query(
        SaleItem.product_name,
        db.func.sum(SaleItem.quantity_sold).label("units")
    ).group_by(SaleItem.product_name).order_by(db.desc("units")).limit(10).all()
    labels = [r[0] for r in rows]
    values = [int(r[1]) for r in rows]
    return jsonify({'labels': labels, 'values': values})

# ---------- Normal routes ----------
@app.route('/')
@login_required
def dashboard():
    total_revenue = db.session.query(db.func.coalesce(db.func.sum(Sale.total_price),0.0)).scalar() or 0.0
    total_cost = db.session.query(db.func.coalesce(db.func.sum(Sale.total_cost),0.0)).scalar() or 0.0
    total_profit = total_revenue - total_cost
    total_items_sold = db.session.query(db.func.coalesce(db.func.sum(SaleItem.quantity_sold),0)).scalar() or 0
    total_bills = db.session.query(db.func.count(Sale.sale_id)).scalar() or 0
    low_stock = Product.query.filter(Product.quantity_in_stock <= 10).limit(50).all()
    return render_template('dashboard.html', total_revenue=total_revenue, total_profit=total_profit,
                           total_items_sold=total_items_sold, total_bills=total_bills, low_stock=low_stock)

# Auth
@app.route('/register', methods=['GET','POST'])
def register():
    if request.method=='POST':
        name = request.form.get('name','').strip()
        email = request.form.get('email','').strip().lower()
        pw = request.form.get('password','')
        role = request.form.get('role') or RoleEnum.CASHIER
        if not name or not email or not pw:
            flash('Fill all fields','danger'); return redirect(url_for('register'))
        if User.query.filter_by(email=email).first():
            flash('Email already registered','danger'); return redirect(url_for('register'))
        u = User(name=name, email=email, role=role); u.set_password(pw); db.session.add(u); db.session.commit()
        sub = Subscription(user_id=u.user_id, plan='free-trial', start_date=datetime.utcnow(), end_date=datetime.utcnow()+timedelta(days=7), status=SubscriptionStatus.ACTIVE)
        db.session.add(sub); db.session.commit()
        login_user(u); flash('Registered. Free 7-day trial activated.','success'); return redirect(url_for('dashboard'))
    return render_template('register.html')

@app.route('/login', methods=['GET','POST'])
def login():
    if request.method=='POST':
        email = request.form.get('email','').strip().lower(); pw = request.form.get('password','')
        user = User.query.filter_by(email=email).first()
        if user and user.check_password(pw):
            login_user(user); flash('Logged in','success'); return redirect(url_for('dashboard'))
        flash('Invalid credentials','danger')
    return render_template('login.html')

@app.route('/logout')
@login_required
def logout():
    logout_user(); flash('Logged out','info'); return redirect(url_for('login'))

# Products CRUD
@app.route('/products')
@login_required
def products():
    products = Product.query.order_by(Product.name).all()
    return render_template('products.html', products=products)

@app.route('/products/add', methods=['GET','POST'])
@login_required
def add_product():
    if request.method == 'POST':
        name = request.form.get('name').strip(); price = float(request.form.get('price') or 0.0)
        pp = request.form.get('purchase_price'); purchase_price = float(pp) if pp else None
        qty = int(request.form.get('quantity_in_stock') or 0); category = request.form.get('category')
        p = Product(name=name, price=price, purchase_price=purchase_price, quantity_in_stock=qty, category=category)
        db.session.add(p); db.session.commit(); flash('Product added','success'); return redirect(url_for('products'))
    return render_template('product_form.html', action='Add', product=None)

@app.route('/products/edit/<product_id>', methods=['GET','POST'])
@login_required
def edit_product(product_id):
    p = Product.query.get_or_404(product_id)
    if request.method=='POST':
        p.name = request.form.get('name').strip(); p.price = float(request.form.get('price') or 0.0)
        pp = request.form.get('purchase_price'); p.purchase_price = float(pp) if pp else None
        p.quantity_in_stock = int(request.form.get('quantity_in_stock') or 0); p.category = request.form.get('category')
        db.session.commit(); flash('Product updated','success'); return redirect(url_for('products'))
    return render_template('product_form.html', action='Edit', product=p)

@app.route('/products/delete/<product_id>', methods=['POST'])
@login_required
def delete_product(product_id):
    p = Product.query.get_or_404(product_id); db.session.delete(p); db.session.commit(); flash('Product deleted','info'); return redirect(url_for('products'))

@app.route('/product_lookup')
@login_required
def product_lookup():
    return render_template('product_lookup.html')

# Sales & billing (customer required)
def clean_phone(p):
    if not p: return None
    s = re.sub(r'\D','',p)
    return s if s else None

def valid_customer_name(n):
    return bool(re.match(r'^[A-Za-z\s]{2,}$', n or ''))

def valid_phone_num(p):
    return bool(re.match(r'^\d{10}$', p or ''))

@app.route('/sales')
@login_required
@subscription_required
def sales():
    sales = Sale.query.order_by(Sale.sale_datetime.desc()).limit(200).all()
    return render_template('sales.html', sales=sales)

@app.route('/sales/new', methods=['GET','POST'])
@login_required
@subscription_required
def new_sale():
    if request.method=='POST':
        cart_json = request.form.get('cart_json','')
        if not cart_json:
            flash('Cart empty', 'warning'); return redirect(url_for('new_sale'))
        try:
            items = json.loads(cart_json)
        except Exception:
            flash('Invalid cart data', 'danger'); return redirect(url_for('new_sale'))
        if not items:
            flash('Cart empty', 'warning'); return redirect(url_for('new_sale'))

        # customer inputs required now
        customer_name = (request.form.get('customer_name') or '').strip()
        customer_phone_raw = (request.form.get('customer_phone') or '').strip()
        customer_phone = clean_phone(customer_phone_raw)
        comments = (request.form.get('comments') or '').strip()

        # validations: required
        if not customer_name:
            flash('Customer name is required', 'danger'); return redirect(url_for('new_sale'))
        if not customer_phone:
            flash('Customer phone is required', 'danger'); return redirect(url_for('new_sale'))
        if not valid_customer_name(customer_name):
            flash('Invalid customer name (letters and spaces only, min 2 chars)', 'danger'); return redirect(url_for('new_sale'))
        if not valid_phone_num(customer_phone):
            flash('Invalid phone number (must be 10 digits)', 'danger'); return redirect(url_for('new_sale'))

        # find or create customer
        customer = Customer.query.filter_by(phone=customer_phone).first()
        if not customer:
            customer = Customer(name=customer_name, phone=customer_phone)
            db.session.add(customer)
            db.session.flush()

        # create sale (no payment created here)
        sale = Sale(total_price=0.0, total_cost=0.0, cashier_id=current_user.user_id,
                    customer_id=customer.customer_id, comments=comments or None)
        db.session.add(sale)
        total_price = 0.0; total_cost = 0.0
        for it in items:
            pid = it.get('product_id'); qty = int(it.get('qty') or 0)
            if qty <= 0:
                db.session.rollback(); flash('Quantity must be > 0','danger'); return redirect(url_for('new_sale'))
            prod = Product.query.get(pid)
            if not prod:
                db.session.rollback(); flash(f'Product not found: {pid}','danger'); return redirect(url_for('new_sale'))
            if prod.quantity_in_stock < qty:
                db.session.rollback(); flash(f'Insufficient stock for {prod.name} (have {prod.quantity_in_stock})','danger'); return redirect(url_for('new_sale'))
            line_total = prod.price * qty; line_cost = (prod.purchase_price or 0.0) * qty
            si = SaleItem(sale_id=sale.sale_id, product_id=prod.product_id, product_name=prod.name,
                          quantity_sold=qty, unit_price=prod.price, unit_cost=prod.purchase_price, line_total=line_total)
            db.session.add(si)
            prod.quantity_in_stock -= qty
            total_price += line_total; total_cost += line_cost
        sale.total_price = round(total_price, 2); sale.total_cost = round(total_cost, 2)
        db.session.commit()
        flash(f'Sale created: {sale.sale_id} (Total: ₹{sale.total_price:.2f})','success')
        return redirect(url_for('sales'))
    return render_template('sale_form.html')

@app.route('/invoice/<sale_id>')
@login_required
@subscription_required
def invoice(sale_id):
    sale = Sale.query.get_or_404(sale_id)
    items = SaleItem.query.filter_by(sale_id=sale_id).all()
    return render_template('invoice.html', sale=sale, items=items)

# record payment for a sale (supports JSON/AJAX and form submit)
@app.route('/invoice/<sale_id>/record_payment', methods=['POST'])
@login_required
@subscription_required
def record_payment(sale_id):
    sale = Sale.query.get_or_404(sale_id)
    if request.is_json:
        body = request.get_json()
        amount_raw = body.get('amount')
        method = body.get('method') or None
        note = body.get('note') or None
    else:
        amount_raw = request.form.get('amount','').strip()
        method = request.form.get('method') or None
        note = request.form.get('note') or None
    try:
        amount = float(amount_raw)
        if amount <= 0:
            if request.is_json:
                return jsonify({'success': False, 'error': 'Amount must be positive'}), 400
            flash('Payment amount must be positive','danger'); return redirect(url_for('invoice', sale_id=sale_id))
    except Exception:
        if request.is_json:
            return jsonify({'success': False, 'error': 'Invalid amount'}), 400
        flash('Invalid amount','danger'); return redirect(url_for('invoice', sale_id=sale_id))
    pay = Payment(customer_id=sale.customer_id, sale_id=sale.sale_id, amount=round(amount,2), method=method, note=note)
    db.session.add(pay); db.session.commit()
    if request.is_json:
        return jsonify({'success': True, 'payment_id': pay.payment_id, 'amount': pay.amount})
    flash(f'Payment recorded: ₹{amount:.2f}','success')
    return redirect(url_for('invoice', sale_id=sale_id))

# PDF receipt (small)
@app.route('/invoice/<sale_id>/pdf')
@login_required
@subscription_required
def invoice_pdf(sale_id):
    sale = Sale.query.get_or_404(sale_id)
    items = SaleItem.query.filter_by(sale_id=sale_id).all()
    buf = BytesIO()
    width, height = landscape(A6)
    c = canvas.Canvas(buf, pagesize=(width, height))
    c.setFont("Helvetica-Bold", 10)
    margin = 6 * mm
    x = margin; y = height - margin
    c.drawString(x, y, "ShopManager - Receipt")
    c.setFont("Helvetica", 7)
    y -= 8
    c.drawString(x, y, f"Sale ID: {sale.sale_id}")
    y -= 8
    c.drawString(x, y, f"Date: {sale.sale_datetime.strftime('%Y-%m-%d %H:%M')}")
    y -= 8
    if sale.customer:
        c.drawString(x, y, f"Customer: {sale.customer.name} {sale.customer.phone or ''}")
        y -= 8
    if sale.comments:
        c.drawString(x, y, f"Note: {sale.comments[:60]}")
        y -= 8
    c.line(x, y, width - margin, y); y -= 8
    c.setFont("Helvetica-Bold", 8); c.drawString(x, y, "Item"); c.drawString(x+70, y,"QTY"); c.drawString(x+100, y, "Price"); c.drawString(x+135, y, "Total")
    y -= 8; c.setFont("Helvetica", 8)
    for it in items:
        name = (it.product_name[:18] + '...') if len(it.product_name) > 18 else it.product_name
        c.drawString(x, y, name)
        c.drawRightString(x+95, y, str(it.quantity_sold))
        c.drawRightString(x+130, y, f"₹{it.unit_price:.2f}")
        c.drawRightString(width - margin, y, f"₹{it.line_total:.2f}")
        y -= 9
        if y < margin + 20:
            c.showPage(); y = height - margin
    y -= 4; c.line(x, y, width - margin, y); y -= 8
    c.setFont("Helvetica-Bold", 9); c.drawRightString(width - margin, y, f"Total: ₹{sale.total_price:.2f}")
    y -= 12
    c.setFont("Helvetica", 8); c.drawRightString(width - margin, y, f"Paid: ₹{sale.amount_paid():.2f}  Due: ₹{sale.due_amount():.2f}")
    c.showPage(); c.save(); buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f"receipt_{sale.sale_id}.pdf", mimetype='application/pdf')

# Export CSV
@app.route('/export/products')
@login_required
def export_products():
    products = Product.query.all()
    df = pd.DataFrame([{ 'product_id':p.product_id, 'name':p.name, 'price':p.price, 'purchase_price':p.purchase_price, 'quantity_in_stock':p.quantity_in_stock, 'category':p.category } for p in products])
    buf = BytesIO(); df.to_csv(buf, index=False); buf.seek(0)
    return send_file(buf, as_attachment=True, download_name='products.csv', mimetype='text/csv')

@app.route('/export/sales')
@login_required
@subscription_required
def export_sales():
    rows=[]; sales=Sale.query.all()
    for s in sales:
        for it in s.items:
            rows.append({'sale_id':s.sale_id,'date':s.sale_datetime.isoformat(),'customer': (s.customer.name if s.customer else ''), 'phone': (s.customer.phone if s.customer else ''), 'product':it.product_name,'qty':it.quantity_sold,'line_total':it.line_total})
    df=pd.DataFrame(rows); buf=BytesIO(); df.to_csv(buf,index=False); buf.seek(0)
    return send_file(buf, as_attachment=True, download_name='sales.csv', mimetype='text/csv')

# Customers listing & history
@app.route('/customers')
@login_required
def customers():
    customers = Customer.query.order_by(Customer.name).all()
    return render_template('customers.html', customers=customers)

@app.route('/customers/<customer_id>')
@login_required
def view_customer(customer_id):
    customer = Customer.query.get_or_404(customer_id)
    sales = Sale.query.filter_by(customer_id=customer.customer_id).order_by(Sale.sale_datetime.desc()).all()
    payments = Payment.query.filter_by(customer_id=customer.customer_id).order_by(Payment.created_at.desc()).all()
    return render_template('customer_view.html', customer=customer, sales=sales, payments=payments)

@app.route('/search_customers', methods=['GET'])
@login_required
def search_customers():
    q = request.args.get('q','').strip()
    if not q:
        return render_template('search_customers.html', q=q, results=[])
    pattern = f"%{q}%"
    results = Customer.query.filter((Customer.name.ilike(pattern)) | (Customer.phone.ilike(pattern))).order_by(Customer.name).all()
    return render_template('search_customers.html', q=q, results=results)

# Customers with due / advance
@app.route('/customers/due')
@login_required
def customers_due():
    customers = Customer.query.order_by(Customer.name).all()
    return render_template('customers_due.html', customers=customers)

@app.route('/customers/advance')
@login_required
def customers_advance():
    customers = Customer.query.order_by(Customer.name).all()
    return render_template('customers_advance.html', customers=customers)

# Subscription page + admin extend
@app.route('/subscription')
@login_required
def subscription():
    sub = current_user.subscription
    return render_template('subscription.html', subscription=sub)

@app.route('/admin/extend_subscription/<user_id>', methods=['POST'])
@login_required
def admin_extend_subscription(user_id):
    if current_user.role != RoleEnum.ADMIN:
        flash('Only admin can extend subscriptions','danger'); return redirect(url_for('dashboard'))
    user = User.query.get_or_404(user_id); sub = user.subscription
    if not sub:
        sub = Subscription(user_id=user.user_id, plan='manual', start_date=datetime.utcnow(), end_date=datetime.utcnow()+timedelta(days=30), status=SubscriptionStatus.ACTIVE); db.session.add(sub)
    else:
        sub.end_date = sub.end_date + timedelta(days=30); sub.status = SubscriptionStatus.ACTIVE
    db.session.commit(); flash('Subscription extended by 30 days','success'); return redirect(url_for('dashboard'))

# record a standalone payment (optional route)
@app.route('/payments/new', methods=['POST'])
@login_required
def new_payment():
    customer_id = request.form.get('customer_id')
    sale_id = request.form.get('sale_id') or None
    amt_raw = request.form.get('amount','').strip(); method = request.form.get('method') or None; note = request.form.get('note') or None
    try:
        amt = float(amt_raw)
        if amt <= 0:
            flash('Invalid amount','danger'); return redirect(request.referrer or url_for('dashboard'))
    except:
        flash('Invalid amount','danger'); return redirect(request.referrer or url_for('dashboard'))
    pay = Payment(customer_id=customer_id, sale_id=sale_id, amount=round(amt,2), method=method, note=note)
    db.session.add(pay); db.session.commit()
    flash('Payment recorded','success'); return redirect(request.referrer or url_for('dashboard'))

# ---------- Create default admin on first run ----------
if __name__ == '__main__':
    ensure_files()
    with app.app_context():
        if User.query.filter_by(email='admin@local').first() is None:
            admin = User(name='Admin', email='admin@local', role=RoleEnum.ADMIN)
            admin.set_password('adminpass')
            db.session.add(admin); db.session.commit()
            sub = Subscription(user_id=admin.user_id, plan='admin', start_date=datetime.utcnow(), end_date=datetime.utcnow()+timedelta(days=3650), status=SubscriptionStatus.ACTIVE)
            db.session.add(sub); db.session.commit()
            print("Created default admin: admin@local / adminpass")
    app.run(debug=True, host='0.0.0.0', port=5000)
