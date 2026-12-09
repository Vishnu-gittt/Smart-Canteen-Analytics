"""
Smart Canteen Analytics - Flask backend
---------------------------------------
Frontend pages (HTML templates) + a JSON REST API on top of a SQLite database.

  /              Student app: menu, cart, place order            (public)
  /track         Student app: track an order / order history     (public)
  /login         Staff login
  /counter       Kitchen counter: live order queue, update status (staff only)
  /admin         Analytics dashboard (sales, peak hours, demand, customers) (staff only)
  /admin/waste   Food wastage analysis + log today's wastage      (staff only)
  /admin/inventory  Stock levels, reorder alerts, restock          (staff only)
  /admin/reports Export CSV / Excel for Power BI, run SQL queries (staff only)

Run:  python app.py   then open http://127.0.0.1:5000
The staff password is printed in the console when the app starts
(set CANTEEN_STAFF_PASSWORD to choose your own).
"""
import csv
import hmac
import io
import json
import math
import os
import re
import secrets
import sqlite3
import time
from datetime import date, datetime, timedelta
from functools import wraps
from pathlib import Path
from urllib.parse import urlsplit

from flask import (Flask, abort, g, jsonify, redirect, render_template, request,
                   send_file, session, url_for)
from werkzeug.exceptions import HTTPException

BASE = Path(__file__).resolve().parent
ON_VERCEL = bool(os.environ.get("VERCEL"))
if ON_VERCEL:  # Vercel servers run on UTC; the canteen keeps Indian time (change with CANTEEN_TZ)
    os.environ["TZ"] = os.environ.get("CANTEEN_TZ", "Asia/Kolkata")
    time.tzset()
# Vercel's file system is read-only except /tmp, so the demo database lives there
DB_PATH = Path("/tmp/canteen.db") if ON_VERCEL else BASE / "canteen.db"
SECRETS_PATH = BASE / ".canteen_secrets.json"

app = Flask(__name__)
app.json.sort_keys = False


# ----------------------------------------------------------------------------
# Secrets: session key + staff password (generated once, kept in a local file)
# ----------------------------------------------------------------------------
def load_secrets():
    if os.environ.get("CANTEEN_SECRET_KEY") and os.environ.get("CANTEEN_STAFF_PASSWORD"):
        return {}  # both come from environment variables (e.g. on Vercel)
    data = {}
    if SECRETS_PATH.exists():
        try:
            data = json.loads(SECRETS_PATH.read_text())
        except ValueError:
            data = {}
    changed = False
    if not data.get("secret_key"):
        data["secret_key"] = secrets.token_hex(32)
        changed = True
    if not data.get("staff_password"):
        data["staff_password"] = secrets.token_urlsafe(9)
        changed = True
    if changed:
        try:
            SECRETS_PATH.write_text(json.dumps(data, indent=2))
            os.chmod(SECRETS_PATH, 0o600)
        except OSError:
            pass  # read-only file system: keep them in memory for this run
    return data


SECRETS = load_secrets()
app.secret_key = os.environ.get("CANTEEN_SECRET_KEY") or SECRETS["secret_key"]
STAFF_PASSWORD = os.environ.get("CANTEEN_STAFF_PASSWORD") or SECRETS["staff_password"]
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    MAX_CONTENT_LENGTH=64 * 1024,  # no request body needs more than this
)


# ----------------------------------------------------------------------------
# Database helpers
# ----------------------------------------------------------------------------
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH, timeout=10)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def rows(sql, params=()):
    return [dict(r) for r in get_db().execute(sql, params).fetchall()]


def one(sql, params=()):
    r = get_db().execute(sql, params).fetchone()
    return dict(r) if r else None


def today_str():
    return date.today().isoformat()


def date_range():
    """Read ?days=N from the query string -> (start_date, end_date) as ISO strings."""
    days = request.args.get("days", "30")
    end = date.today()
    if days == "all":
        first = one("SELECT MIN(substr(order_time,1,10)) AS d FROM orders")["d"] or end.isoformat()
        return first, end.isoformat()
    try:
        days = max(1, min(int(days), 3650))
    except ValueError:
        days = 30
    return (end - timedelta(days=days - 1)).isoformat(), end.isoformat()


# ----------------------------------------------------------------------------
# Input validation helpers
# ----------------------------------------------------------------------------
def body():
    """The JSON request body as a dict, or a 400 error."""
    d = request.get_json(silent=True)
    if not isinstance(d, dict):
        abort(400, "Request body must be a JSON object")
    return d


def as_int(value, name, lo=None, hi=None):
    if isinstance(value, bool):
        abort(400, f"{name} must be a whole number")
    try:
        n = int(value)
    except (TypeError, ValueError):
        abort(400, f"{name} must be a whole number")
    if (lo is not None and n < lo) or (hi is not None and n > hi):
        abort(400, f"{name} must be between {lo} and {hi}")
    return n


ROLL_RE = re.compile(r"^[A-Z0-9]{3,15}$")


def clean_roll(value):
    roll = str(value or "").strip().upper()
    if not ROLL_RE.match(roll):
        abort(400, "Enter a valid roll number (3 to 15 letters and digits)")
    return roll


def safe_cell(v):
    """Stop spreadsheet formula injection: text that starts with = + - @ is shown as text."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


# ----------------------------------------------------------------------------
# Security: staff login, CSRF protection, headers, JSON errors
# ----------------------------------------------------------------------------
def is_staff():
    return bool(session.get("staff"))


def staff_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not is_staff():
            if request.path.startswith("/api/"):
                return jsonify(error="Staff login required"), 401
            return redirect(url_for("page_login", next=request.path))
        return f(*args, **kwargs)
    return wrapper


@app.context_processor
def inject_staff():
    return {"staff": is_staff()}


@app.before_request
def csrf_protect():
    """Block cross-site writes: a POST must come from this site, and API POSTs must be JSON
    (a browser cannot send a JSON content type cross-site without a CORS preflight, which we never allow)."""
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        origin = request.headers.get("Origin") or request.headers.get("Referer")
        if origin and urlsplit(origin).netloc != request.host:
            abort(403, "Cross-site request blocked")
        if request.path.startswith("/api/") and not request.is_json:
            abort(415, "Requests must be sent as JSON")


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    resp.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
    if request.path.startswith("/api/"):
        resp.headers.setdefault("Cache-Control", "no-store")
    return resp


@app.errorhandler(HTTPException)
def http_error(e):
    if request.path.startswith("/api/"):
        return jsonify(error=e.description), e.code
    return e


@app.errorhandler(Exception)
def unexpected_error(e):
    app.logger.exception("Unhandled error")
    if request.path.startswith("/api/"):
        return jsonify(error="Something went wrong on the server"), 500
    return "Something went wrong on the server", 500


# simple brute-force protection for the login form: 5 wrong tries -> wait 60 s
_failed_logins = {}


@app.route("/login", methods=["GET", "POST"])
def page_login():
    nxt = request.values.get("next") or "/admin"
    if not nxt.startswith("/") or nxt.startswith("//"):  # no open redirects
        nxt = "/admin"
    error = None
    if request.method == "POST":
        ip = request.remote_addr or "?"
        if ip in ("127.0.0.1", "::1"):  # behind the Cloudflare tunnel: use the visitor's real address
            ip = request.headers.get("CF-Connecting-IP", ip)
        tries, since = _failed_logins.get(ip, (0, 0.0))
        if ON_VERCEL and not os.environ.get("CANTEEN_STAFF_PASSWORD"):
            error = ("Staff login is not set up on this server yet: add the CANTEEN_STAFF_PASSWORD "
                     "environment variable in Vercel and redeploy.")
        elif tries >= 5 and time.time() - since < 60:
            error = "Too many wrong attempts. Wait a minute and try again."
        elif hmac.compare_digest(request.form.get("password", "").encode(), STAFF_PASSWORD.encode()):
            _failed_logins.pop(ip, None)
            session.clear()
            session.permanent = True
            session["staff"] = True
            return redirect(nxt)
        else:
            _failed_logins[ip] = (1 if tries >= 5 else tries + 1, time.time())
            error = "Wrong password."
    return render_template("login.html", active="login", error=error, next=nxt), (401 if error else 200)


@app.post("/logout")
def logout():
    session.clear()
    return redirect("/")


# ----------------------------------------------------------------------------
# Pages
# ----------------------------------------------------------------------------
@app.route("/")
def page_menu():
    return render_template("menu.html", active="menu")


@app.route("/track")
def page_track():
    return render_template("track.html", active="track")


@app.route("/counter")
@staff_required
def page_counter():
    return render_template("counter.html", active="counter")


@app.route("/admin")
@staff_required
def page_admin():
    return render_template("admin.html", active="admin")


@app.route("/admin/waste")
@staff_required
def page_waste():
    return render_template("waste.html", active="waste")


@app.route("/admin/inventory")
@staff_required
def page_inventory():
    return render_template("inventory.html", active="inventory")


@app.route("/admin/reports")
@staff_required
def page_reports():
    return render_template("reports.html", active="reports", tables=EXPORT_TABLES.keys())


# ----------------------------------------------------------------------------
# Student / ordering API (public)
# ----------------------------------------------------------------------------
@app.get("/api/menu")
def api_menu():
    now = datetime.now().strftime("%H:%M")
    items = rows("""
        SELECT m.item_id, m.name, m.category, m.price, m.is_veg, m.prep_minutes,
               m.available_from, m.available_to, m.is_available, m.icon,
               COALESCE(p.qty_prepared,0) AS prepared, COALESCE(p.qty_sold,0) AS sold
        FROM menu_items m
        LEFT JOIN daily_production p ON p.item_id = m.item_id AND p.prod_date = ?
        ORDER BY CASE m.category WHEN 'Breakfast' THEN 1 WHEN 'Meals' THEN 2
                 WHEN 'Snacks' THEN 3 ELSE 4 END, m.name""", (today_str(),))
    for it in items:
        it["remaining"] = max(0, it["prepared"] - it["sold"]) if it["prepared"] else None
        it["serving_now"] = it["available_from"] <= now < it["available_to"]
    return jsonify(items)


@app.get("/api/departments")
def api_departments():
    return jsonify([r["department"] for r in rows(
        "SELECT DISTINCT department FROM customers WHERE customer_type='Student' AND department!='Unknown' ORDER BY department")])


@app.get("/api/customers/<roll_no>")
def api_customer(roll_no):
    c = one("SELECT customer_id, name, department FROM customers WHERE roll_no = ?", (roll_no.upper(),))
    if not c:
        abort(404, "Roll number not registered yet")
    n = one("SELECT COUNT(*) AS n FROM orders WHERE customer_id=? AND status!='Cancelled'", (c["customer_id"],))["n"]
    return jsonify(name=c["name"], department=c["department"], orders=n)


@app.get("/api/demo-users")
def api_demo_users():
    return jsonify(rows("""SELECT c.roll_no, c.name, c.department, COUNT(o.order_id) AS orders
                           FROM customers c JOIN orders o USING(customer_id)
                           WHERE c.customer_type='Student' AND c.name != 'New Student'
                           GROUP BY c.customer_id ORDER BY orders DESC LIMIT 6"""))


NAME_RE = re.compile(r"[^\w .'-]", re.UNICODE)


@app.post("/api/orders")
def api_place_order():
    data = body()
    roll = clean_roll(data.get("roll_no"))
    raw = data.get("items")
    if not isinstance(raw, list) or not raw or len(raw) > 30:
        abort(400, "Add at least one item to the order")
    merged = {}
    for i in raw:
        if not isinstance(i, dict):
            abort(400, "Invalid item in order")
        iid = as_int(i.get("item_id"), "item_id", 1)
        merged[iid] = merged.get(iid, 0) + as_int(i.get("qty", 0), "Quantity", 0, 10)
    items = [(k, min(v, 10)) for k, v in merged.items() if v > 0]
    if not items:
        abort(400, "Add at least one item to the order")
    pay = data.get("payment_mode", "UPI")
    if pay not in ("UPI", "Cash", "Card", "Wallet"):
        abort(400, "Invalid payment mode")

    db = get_db()
    db.execute("BEGIN IMMEDIATE")  # one order at a time, so two students can't buy the last plate
    try:
        today = today_str()
        total, max_prep, lines = 0, 0, []
        for item_id, qty in items:
            m = one("SELECT * FROM menu_items WHERE item_id=?", (item_id,))
            if not m or not m["is_available"]:
                abort(400, "Item not available")
            p = one("SELECT qty_prepared, qty_sold FROM daily_production WHERE prod_date=? AND item_id=?", (today, item_id))
            if p and p["qty_prepared"] - p["qty_sold"] < qty:
                abort(409, f"Sorry, only {max(0, p['qty_prepared'] - p['qty_sold'])} {m['name']} left today")
            total += m["price"] * qty
            max_prep = max(max_prep, m["prep_minutes"])
            lines.append((m, qty))

        cust = one("SELECT customer_id FROM customers WHERE roll_no=?", (roll,))
        if not cust:  # first-time user -> register as a student
            name = NAME_RE.sub("", str(data.get("name") or "")).strip()[:60] or "New Student"
            dept = str(data.get("department") or "")
            known = {r["department"] for r in rows("SELECT DISTINCT department FROM customers")}
            dept = dept if dept in known else "Unknown"
            cur = db.execute("INSERT INTO customers (roll_no,name,customer_type,department,year_of_study) VALUES (?,?,?,?,?)",
                             (roll, name, "Student", dept, None))
            cust = {"customer_id": cur.lastrowid}

        # estimated wait = prep time + today's orders already in the queue
        queue = one("""SELECT COUNT(*) AS n FROM orders WHERE status IN ('Placed','Preparing')
                       AND substr(order_time,1,10)=?""", (today,))["n"]
        wait = int(max_prep + queue * 0.5)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cur = db.execute("""INSERT INTO orders (customer_id,order_time,status,payment_mode,total_amount,wait_minutes)
                            VALUES (?,?,?,?,?,?)""", (cust["customer_id"], now, "Placed", pay, total, wait))
        oid = cur.lastrowid
        for m, qty in lines:
            db.execute("INSERT INTO order_items (order_id,item_id,quantity,unit_price) VALUES (?,?,?,?)",
                       (oid, m["item_id"], qty, m["price"]))
            # update today's sold count (create a production row if none exists)
            db.execute("""INSERT INTO daily_production (prod_date,item_id,qty_prepared,qty_sold) VALUES (?,?,?,?)
                          ON CONFLICT(prod_date,item_id) DO UPDATE SET qty_sold = qty_sold + excluded.qty_sold""",
                       (today, m["item_id"], qty, qty))
            # deduct ingredients from inventory using the recipe
            for r in rows("SELECT ingredient_id, qty_per_unit FROM recipe WHERE item_id=?", (m["item_id"],)):
                used = r["qty_per_unit"] * qty
                db.execute("UPDATE ingredients SET current_stock = MAX(0, current_stock - ?) WHERE ingredient_id=?",
                           (used, r["ingredient_id"]))
                db.execute("INSERT INTO stock_movements (ingredient_id,movement_date,movement_type,quantity,note) VALUES (?,?,?,?,?)",
                           (r["ingredient_id"], today, "OUT", round(used, 3), f"Order #{oid}"))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return jsonify(order_id=oid, total=total, wait_minutes=wait, status="Placed"), 201


def order_detail(oid, public=False):
    o = one("""SELECT o.*, c.roll_no, c.name AS customer_name FROM orders o
               JOIN customers c USING(customer_id) WHERE order_id=?""", (oid,))
    if o:
        o["items"] = rows("""SELECT m.name, m.icon, oi.quantity, oi.unit_price FROM order_items oi
                             JOIN menu_items m USING(item_id) WHERE order_id=?""", (oid,))
        if public:  # token numbers are guessable, so don't reveal who placed the order
            o.pop("customer_id", None)
            o["customer_name"] = (o["customer_name"] or "").split(" ")[0]
            o["roll_no"] = o["roll_no"][:4] + "•" * max(0, len(o["roll_no"]) - 4)
    return o


@app.get("/api/orders/<int:oid>")
def api_order(oid):
    o = order_detail(oid, public=not is_staff())
    if not o:
        abort(404, f"No order found with token #{oid}")
    return jsonify(o)


@app.get("/api/orders")
def api_orders_for_customer():
    roll = clean_roll(request.args.get("roll_no"))
    ids = rows("""SELECT order_id FROM orders o JOIN customers c USING(customer_id)
                  WHERE c.roll_no=? ORDER BY order_time DESC LIMIT 15""", (roll,))
    return jsonify([order_detail(r["order_id"], public=True) for r in ids])


# ----------------------------------------------------------------------------
# Counter / kitchen API (staff)
# ----------------------------------------------------------------------------
STATUS_FLOW = ["Placed", "Preparing", "Ready", "Collected"]
ALLOWED_NEXT = {
    "Placed": {"Preparing", "Cancelled"},
    "Preparing": {"Ready", "Cancelled"},
    "Ready": {"Collected"},
    "Collected": set(),
    "Cancelled": set(),
}


@app.get("/api/counter/orders")
@staff_required
def api_counter_orders():
    ids = rows("""SELECT order_id FROM orders WHERE substr(order_time,1,10)=?
                  AND status IN ('Placed','Preparing','Ready') ORDER BY order_time""", (today_str(),))
    stats = one("""SELECT COUNT(*) AS orders, ROUND(COALESCE(SUM(total_amount),0),0) AS revenue,
                   ROUND(AVG(CASE WHEN status IN ('Ready','Collected') THEN wait_minutes END),1) AS avg_wait
                   FROM orders WHERE substr(order_time,1,10)=? AND status!='Cancelled'""", (today_str(),))
    return jsonify(orders=[order_detail(r["order_id"]) for r in ids], today=stats)


@app.post("/api/orders/<int:oid>/status")
@staff_required
def api_update_status(oid):
    new = body().get("status")
    if new not in STATUS_FLOW + ["Cancelled"]:
        abort(400, "Invalid status")
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    try:
        o = one("SELECT order_time, status FROM orders WHERE order_id=?", (oid,))
        if not o:
            abort(404, "Order not found")
        if new not in ALLOWED_NEXT.get(o["status"], set()):
            abort(409, f"Order #{oid} is already {o['status']} and can't be changed to {new}")
        if new == "Ready":  # record the real waiting time
            mins = (datetime.now() - datetime.strptime(o["order_time"], "%Y-%m-%d %H:%M:%S")).total_seconds() / 60
            db.execute("UPDATE orders SET status=?, wait_minutes=? WHERE order_id=?", (new, max(1, round(mins)), oid))
        else:
            db.execute("UPDATE orders SET status=? WHERE order_id=?", (new, oid))
        if new == "Cancelled":
            restore_cancelled_order(db, oid, o["order_time"][:10])
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return jsonify(order_detail(oid))


def restore_cancelled_order(db, oid, day):
    """Give back the plates and ingredients a cancelled order had taken."""
    for it in rows("SELECT item_id, quantity FROM order_items WHERE order_id=?", (oid,)):
        db.execute("UPDATE daily_production SET qty_sold = MAX(0, qty_sold - ?) WHERE prod_date=? AND item_id=?",
                   (it["quantity"], day, it["item_id"]))
    used = rows("""SELECT movement_id, ingredient_id, quantity FROM stock_movements
                   WHERE note=? AND movement_type='OUT'""", (f"Order #{oid}",))
    for mv in used:
        db.execute("UPDATE ingredients SET current_stock = current_stock + ? WHERE ingredient_id=?",
                   (mv["quantity"], mv["ingredient_id"]))
        db.execute("DELETE FROM stock_movements WHERE movement_id=?", (mv["movement_id"],))


# ----------------------------------------------------------------------------
# Analytics API (staff)
# ----------------------------------------------------------------------------
VALID = "o.status != 'Cancelled' AND substr(o.order_time,1,10) BETWEEN ? AND ?"


def hour_label(h):
    return f"{h % 12 or 12} {'AM' if h < 12 else 'PM'}"


@app.get("/api/analytics/summary")
@staff_required
def api_summary():
    s, e = date_range()
    k = one(f"""SELECT COUNT(*) AS orders, ROUND(COALESCE(SUM(total_amount),0),0) AS revenue,
                ROUND(AVG(total_amount),1) AS avg_order, ROUND(AVG(wait_minutes),1) AS avg_wait,
                COUNT(DISTINCT customer_id) AS customers,
                COUNT(DISTINCT substr(order_time,1,10)) AS open_days
                FROM orders o WHERE {VALID}""", (s, e))
    items = one(f"""SELECT COALESCE(SUM(oi.quantity),0) AS units,
                    ROUND(COALESCE(SUM(oi.quantity*(oi.unit_price-m.cost)),0),0) AS gross_profit
                    FROM order_items oi JOIN orders o USING(order_id) JOIN menu_items m USING(item_id)
                    WHERE {VALID}""", (s, e))
    w = one("""SELECT COALESCE(SUM(p.qty_prepared),0) AS prepared, COALESCE(SUM(p.qty_wasted),0) AS wasted,
               ROUND(COALESCE(SUM(p.qty_wasted*m.cost),0),0) AS waste_cost
               FROM daily_production p JOIN menu_items m USING(item_id)
               WHERE p.prod_date BETWEEN ? AND ? AND p.prod_date < ?""", (s, e, today_str()))
    low = one("SELECT COUNT(*) AS n FROM ingredients WHERE current_stock < reorder_level")["n"]
    k.update(items)
    k.update(w)
    k["waste_pct"] = round(100 * w["wasted"] / w["prepared"], 1) if w["prepared"] else 0
    k["low_stock"] = low
    k["avg_daily_revenue"] = round(k["revenue"] / k["open_days"], 0) if k["open_days"] else 0
    k["range"] = {"start": s, "end": e}
    k["insights"] = build_insights(s, e, k)
    return jsonify(k)


def build_insights(s, e, k):
    out = []
    peak = one(f"""SELECT CAST(substr(order_time,12,2) AS INT) AS hr, COUNT(*) AS n FROM orders o
                   WHERE {VALID} GROUP BY hr ORDER BY n DESC LIMIT 1""", (s, e))
    if peak and k["orders"]:
        out.append(f"Busiest hour is {hour_label(peak['hr'])} – {hour_label(peak['hr'] + 1)}, with "
                   f"{round(100 * peak['n'] / k['orders'])}% of all orders. "
                   "Extra counter staff during this slot would cut waiting time.")
    top = one(f"""SELECT m.name, SUM(oi.quantity*oi.unit_price) AS rev FROM order_items oi
                  JOIN orders o USING(order_id) JOIN menu_items m USING(item_id)
                  WHERE {VALID} GROUP BY m.item_id ORDER BY rev DESC LIMIT 1""", (s, e))
    if top:
        out.append(f"{top['name']} earns the most revenue (₹{top['rev']:,.0f} in this period).")
    ww = one("""SELECT m.name, ROUND(100.0*SUM(qty_wasted)/SUM(qty_prepared),1) AS pct
                FROM daily_production p JOIN menu_items m USING(item_id)
                WHERE prod_date BETWEEN ? AND ? AND prod_date < ? GROUP BY m.item_id
                HAVING SUM(qty_prepared) > 50 ORDER BY pct DESC LIMIT 1""", (s, e, today_str()))
    if ww:
        out.append(f"{ww['name']} has the highest wastage ({ww['pct']}% of what is cooked). "
                   "Preparing it in smaller batches is recommended.")
    dow = one(f"""SELECT strftime('%w', order_time) AS d, COUNT(*)*1.0/COUNT(DISTINCT substr(order_time,1,10)) AS per_day,
                  COUNT(DISTINCT substr(order_time,1,10)) AS days
                  FROM orders o WHERE {VALID} GROUP BY d ORDER BY per_day ASC LIMIT 1""", (s, e))
    if dow and (date.fromisoformat(e) - date.fromisoformat(s)).days >= 6:
        names = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
        out.append(f"{names[int(dow['d'])]} is the slowest day (about {dow['per_day']:.0f} orders/day), so reduce production then.")
    if k["low_stock"]:
        out.append(f"{k['low_stock']} ingredients are below their reorder level. See the Inventory page.")
    return out


@app.get("/api/analytics/sales-trend")
@staff_required
def api_sales_trend():
    s, e = date_range()
    return jsonify(rows(f"""SELECT substr(order_time,1,10) AS day, COUNT(*) AS orders,
                            ROUND(SUM(total_amount),0) AS revenue FROM orders o WHERE {VALID}
                            GROUP BY day ORDER BY day""", (s, e)))


@app.get("/api/analytics/peak-hours")
@staff_required
def api_peak_hours():
    s, e = date_range()
    hourly = rows(f"""SELECT CAST(substr(order_time,12,2) AS INT) AS hour, COUNT(*) AS orders,
                      ROUND(COUNT(*)*1.0/COUNT(DISTINCT substr(order_time,1,10)),1) AS avg_per_day,
                      ROUND(AVG(wait_minutes),1) AS avg_wait
                      FROM orders o WHERE {VALID} GROUP BY hour ORDER BY hour""", (s, e))
    heat = rows(f"""SELECT CAST(strftime('%w',order_time) AS INT) AS dow,
                    CAST(substr(order_time,12,2) AS INT) AS hour,
                    ROUND(COUNT(*)*1.0/COUNT(DISTINCT substr(order_time,1,10)),1) AS avg_orders
                    FROM orders o WHERE {VALID} GROUP BY dow, hour""", (s, e))
    return jsonify(hourly=hourly, heatmap=heat)


@app.get("/api/analytics/items")
@staff_required
def api_items():
    s, e = date_range()
    return jsonify(rows(f"""SELECT m.item_id, m.name, m.category, m.icon, m.price,
                            SUM(oi.quantity) AS qty, ROUND(SUM(oi.quantity*oi.unit_price),0) AS revenue,
                            ROUND(SUM(oi.quantity*(oi.unit_price-m.cost)),0) AS profit
                            FROM order_items oi JOIN orders o USING(order_id) JOIN menu_items m USING(item_id)
                            WHERE {VALID} GROUP BY m.item_id ORDER BY revenue DESC""", (s, e)))


@app.get("/api/analytics/categories")
@staff_required
def api_categories():
    s, e = date_range()
    return jsonify(rows(f"""SELECT m.category, SUM(oi.quantity) AS qty,
                            ROUND(SUM(oi.quantity*oi.unit_price),0) AS revenue
                            FROM order_items oi JOIN orders o USING(order_id) JOIN menu_items m USING(item_id)
                            WHERE {VALID} GROUP BY m.category ORDER BY revenue DESC""", (s, e)))


@app.get("/api/analytics/customers")
@staff_required
def api_customers():
    s, e = date_range()
    payments = rows(f"""SELECT payment_mode, COUNT(*) AS orders, ROUND(SUM(total_amount),0) AS revenue
                        FROM orders o WHERE {VALID} GROUP BY payment_mode ORDER BY orders DESC""", (s, e))
    types = rows(f"""SELECT c.customer_type, COUNT(*) AS orders, ROUND(AVG(o.total_amount),1) AS avg_order
                     FROM orders o JOIN customers c USING(customer_id) WHERE {VALID}
                     GROUP BY c.customer_type""", (s, e))
    depts = rows(f"""SELECT c.department, COUNT(*) AS orders, ROUND(SUM(o.total_amount),0) AS revenue
                     FROM orders o JOIN customers c USING(customer_id) WHERE {VALID}
                     GROUP BY c.department ORDER BY orders DESC""", (s, e))
    freq = rows(f"""SELECT CASE WHEN n=1 THEN '1 visit' WHEN n<=5 THEN '2-5 visits'
                    WHEN n<=15 THEN '6-15 visits' ELSE '16+ visits' END AS bucket,
                    COUNT(*) AS customers FROM (SELECT customer_id, COUNT(*) AS n FROM orders o
                    WHERE {VALID} GROUP BY customer_id) GROUP BY bucket
                    ORDER BY MIN(n)""", (s, e))
    top = rows(f"""SELECT c.roll_no, c.name, c.department, COUNT(*) AS orders,
                   ROUND(SUM(o.total_amount),0) AS spent FROM orders o JOIN customers c USING(customer_id)
                   WHERE {VALID} GROUP BY c.customer_id ORDER BY orders DESC LIMIT 8""", (s, e))
    return jsonify(payments=payments, types=types, departments=depts, frequency=freq, top=top)


@app.get("/api/analytics/waste")
@staff_required
def api_waste():
    s, e = date_range()
    t = today_str()
    by_item = rows("""SELECT m.item_id, m.name, m.category, m.icon, SUM(p.qty_prepared) AS prepared,
                      SUM(p.qty_sold) AS sold, SUM(p.qty_wasted) AS wasted,
                      ROUND(100.0*SUM(p.qty_wasted)/SUM(p.qty_prepared),1) AS waste_pct,
                      ROUND(SUM(p.qty_wasted*m.cost),0) AS waste_cost
                      FROM daily_production p JOIN menu_items m USING(item_id)
                      WHERE p.prod_date BETWEEN ? AND ? AND p.prod_date < ?
                      GROUP BY m.item_id HAVING prepared > 0 ORDER BY waste_cost DESC""", (s, e, t))
    trend = rows("""SELECT prod_date AS day, SUM(qty_prepared) AS prepared, SUM(qty_wasted) AS wasted,
                    ROUND(100.0*SUM(qty_wasted)/SUM(qty_prepared),1) AS waste_pct
                    FROM daily_production WHERE prod_date BETWEEN ? AND ? AND prod_date < ?
                    GROUP BY prod_date ORDER BY prod_date""", (s, e, t))
    reasons = rows("""SELECT COALESCE(waste_reason,'Not recorded') AS reason, SUM(qty_wasted) AS qty
                      FROM daily_production WHERE prod_date BETWEEN ? AND ? AND prod_date < ? AND qty_wasted>0
                      GROUP BY reason ORDER BY qty DESC""", (s, e, t))
    dow = rows("""SELECT CAST(strftime('%w',prod_date) AS INT) AS dow,
                  ROUND(100.0*SUM(qty_wasted)/SUM(qty_prepared),1) AS waste_pct
                  FROM daily_production WHERE prod_date BETWEEN ? AND ? AND prod_date < ?
                  GROUP BY dow ORDER BY dow""", (s, e, t))
    today = rows("""SELECT m.item_id, m.name, m.icon, p.qty_prepared, p.qty_sold, p.qty_wasted, p.waste_reason
                    FROM daily_production p JOIN menu_items m USING(item_id) WHERE prod_date=?
                    ORDER BY m.category, m.name""", (t,))
    return jsonify(by_item=by_item, trend=trend, reasons=reasons, by_weekday=dow, today=today)


WASTE_REASONS = ("Unsold leftover", "Plate waste", "Spoiled", "Overcooked")


@app.post("/api/waste")
@staff_required
def api_log_waste():
    d = body()
    item = as_int(d.get("item_id"), "item_id", 1)
    qty = as_int(d.get("qty_wasted"), "Wasted plates", 0)
    reason = d.get("reason") or "Unsold leftover"
    if reason not in WASTE_REASONS:
        abort(400, "Invalid waste reason")
    p = one("SELECT qty_prepared FROM daily_production WHERE prod_date=? AND item_id=?", (today_str(), item))
    if not p:
        abort(404, "Nothing was prepared today for this item")
    if qty > p["qty_prepared"]:
        abort(400, f"Wasted plates can't be more than the {p['qty_prepared']} prepared today")
    db = get_db()
    db.execute("UPDATE daily_production SET qty_wasted=?, waste_reason=? WHERE prod_date=? AND item_id=?",
               (qty, reason, today_str(), item))
    db.commit()
    return jsonify(ok=True)


@app.get("/api/analytics/forecast")
@staff_required
def api_forecast():
    """Demand forecast for the next open day: average units sold on the same weekday
    over the last 4 weeks (+5% safety buffer), compared with what the kitchen usually cooks."""
    nxt = date.today() + timedelta(days=1)
    if nxt.weekday() == 6:
        nxt += timedelta(days=1)
    dow = (nxt.weekday() + 1) % 7  # SQLite: 0 = Sunday
    since = (date.today() - timedelta(days=28)).isoformat()
    data = rows("""SELECT m.item_id, m.name, m.icon, m.category, m.cost,
                   ROUND(AVG(p.qty_sold),1) AS avg_sold, ROUND(AVG(p.qty_prepared),1) AS avg_prepared,
                   COUNT(*) AS samples
                   FROM daily_production p JOIN menu_items m USING(item_id)
                   WHERE CAST(strftime('%w',p.prod_date) AS INT)=? AND p.prod_date>=? AND p.prod_date<?
                   GROUP BY m.item_id ORDER BY m.category, m.name""", (dow, since, today_str()))
    for r in data:
        r["recommended"] = int(round(r["avg_sold"] * 1.05))
        r["saving_units"] = max(0, round(r["avg_prepared"] - r["recommended"]))
        r["saving_rs"] = round(r["saving_units"] * r["cost"])
    return jsonify(date=nxt.isoformat(), weekday=nxt.strftime("%A"), items=data,
                   method="Average sold on the same weekday over the last 4 weeks + 5% buffer")


# ----------------------------------------------------------------------------
# Inventory API (staff)
# ----------------------------------------------------------------------------
@app.get("/api/inventory")
@staff_required
def api_inventory():
    since = (date.today() - timedelta(days=14)).isoformat()
    data = rows("""SELECT i.*, ROUND(COALESCE(u.daily_use,0),2) AS daily_use FROM ingredients i
                   LEFT JOIN (SELECT ingredient_id, SUM(quantity)/14.0 AS daily_use FROM stock_movements
                              WHERE movement_type='OUT' AND movement_date>=? GROUP BY ingredient_id) u
                   USING(ingredient_id) ORDER BY i.name""", (since,))
    for r in data:
        r["days_cover"] = round(r["current_stock"] / r["daily_use"], 1) if r["daily_use"] else None
        r["status"] = ("Critical" if r["current_stock"] < r["reorder_level"] * 0.5 else
                       "Low" if r["current_stock"] < r["reorder_level"] else "OK")
        r["stock_value"] = round(r["current_stock"] * r["unit_cost"])
    return jsonify(data)


@app.get("/api/inventory/<int:iid>/history")
@staff_required
def api_inventory_history(iid):
    return jsonify(rows("""SELECT movement_date AS day,
                           ROUND(SUM(CASE WHEN movement_type='IN' THEN quantity ELSE 0 END),2) AS stock_in,
                           ROUND(SUM(CASE WHEN movement_type='OUT' THEN quantity ELSE 0 END),2) AS stock_out
                           FROM stock_movements WHERE ingredient_id=? GROUP BY day ORDER BY day""", (iid,)))


@app.post("/api/inventory/<int:iid>/restock")
@staff_required
def api_restock(iid):
    try:
        qty = float(body().get("quantity", 0))
    except (TypeError, ValueError):
        abort(400, "Quantity must be a number")
    if not math.isfinite(qty) or qty <= 0 or qty > 10000:
        abort(400, "Quantity must be more than 0 and at most 10,000")
    if not one("SELECT 1 AS x FROM ingredients WHERE ingredient_id=?", (iid,)):
        abort(404, "Ingredient not found")
    db = get_db()
    db.execute("UPDATE ingredients SET current_stock = current_stock + ? WHERE ingredient_id=?", (qty, iid))
    db.execute("INSERT INTO stock_movements (ingredient_id,movement_date,movement_type,quantity,note) VALUES (?,?,?,?,?)",
               (iid, today_str(), "IN", qty, "Purchase (manual)"))
    db.commit()
    return jsonify(ok=True)


# ----------------------------------------------------------------------------
# Export (CSV / Excel for Power BI) and SQL lab (staff)
# ----------------------------------------------------------------------------
EXPORT_TABLES = {
    "sales_fact": """SELECT o.order_id, o.order_time, substr(o.order_time,1,10) AS order_date,
                     CAST(substr(o.order_time,12,2) AS INT) AS order_hour,
                     CASE CAST(strftime('%w',o.order_time) AS INT) WHEN 0 THEN 'Sun' WHEN 1 THEN 'Mon'
                       WHEN 2 THEN 'Tue' WHEN 3 THEN 'Wed' WHEN 4 THEN 'Thu' WHEN 5 THEN 'Fri' ELSE 'Sat' END AS weekday,
                     o.status, o.payment_mode, o.wait_minutes, c.roll_no, c.customer_type, c.department,
                     m.name AS item, m.category, oi.quantity, oi.unit_price,
                     oi.quantity*oi.unit_price AS line_total, oi.quantity*(oi.unit_price-m.cost) AS line_profit
                     FROM order_items oi JOIN orders o USING(order_id) JOIN customers c USING(customer_id)
                     JOIN menu_items m USING(item_id) ORDER BY o.order_time""",
    "orders": "SELECT * FROM orders ORDER BY order_time",
    "order_items": "SELECT * FROM order_items",
    "menu_items": "SELECT * FROM menu_items",
    "customers": "SELECT * FROM customers",
    "daily_production_waste": """SELECT p.prod_date, m.name AS item, m.category, p.qty_prepared, p.qty_sold,
                                 p.qty_wasted, p.waste_reason, ROUND(p.qty_wasted*m.cost,2) AS waste_cost
                                 FROM daily_production p JOIN menu_items m USING(item_id) ORDER BY p.prod_date""",
    "ingredients": "SELECT * FROM ingredients",
    "stock_movements": """SELECT s.movement_id, s.movement_date, i.name AS ingredient, i.unit, s.movement_type,
                          s.quantity, s.note FROM stock_movements s JOIN ingredients i USING(ingredient_id)""",
}


@app.get("/api/export/<name>.csv")
@staff_required
def export_csv(name):
    if name not in EXPORT_TABLES:
        abort(404, "Unknown table")
    cur = get_db().execute(EXPORT_TABLES[name])
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([c[0] for c in cur.description])
    w.writerows([safe_cell(v) for v in r] for r in cur.fetchall())
    return send_file(io.BytesIO(buf.getvalue().encode("utf-8-sig")), mimetype="text/csv",
                     as_attachment=True, download_name=f"{name}.csv")


@app.get("/api/export/canteen_data.xlsx")
@staff_required
def export_xlsx():
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    wb.remove(wb.active)
    info = wb.create_sheet("README")
    info.append(["Smart Canteen Analytics - data export"])
    info.append([f"Exported {datetime.now():%Y-%m-%d %H:%M}"])
    info.append(["NOTE: this is SYNTHETIC demo data generated by seed_data.py, not real customer data."])
    info.append(["Use 'sales_fact' as the main table in Power BI; the others are lookup / detail tables."])
    info["A1"].font = Font(bold=True, size=14)
    for name, sql in EXPORT_TABLES.items():
        cur = get_db().execute(sql)
        ws = wb.create_sheet(name[:31])
        ws.append([c[0] for c in cur.description])
        for cell in ws[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="1F6F5C")
        for r in cur.fetchall():
            ws.append([safe_cell(v) for v in r])
        ws.freeze_panes = "A2"
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = min(28, max(10, len(str(col[0].value)) + 4))
    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    return send_file(out, as_attachment=True, download_name="canteen_data.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


SQL_TIME_LIMIT = 3  # seconds
_SQL_ALLOWED_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
                        getattr(sqlite3, "SQLITE_RECURSIVE", 33)}


def _sql_authorizer(action, arg1, _arg2, _db, _trigger):
    if action not in _SQL_ALLOWED_ACTIONS:
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION and (arg1 or "").lower() == "load_extension":
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


@app.post("/api/sql")
@staff_required
def api_sql():
    """Run a read-only SELECT query (for demonstrating SQL analysis)."""
    q = str(body().get("query") or "").strip().rstrip(";")
    if not q.lower().startswith(("select", "with")) or ";" in q:
        abort(400, "Only a single SELECT query is allowed here.")
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        deadline = time.monotonic() + SQL_TIME_LIMIT
        con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10000)
        con.set_authorizer(_sql_authorizer)
        if hasattr(con, "setlimit"):
            con.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1_000_000)
        cur = con.execute(q)
        cols = [c[0] for c in cur.description]
        data = cur.fetchmany(500)
        return jsonify(columns=cols, rows=data, truncated=len(data) == 500)
    except sqlite3.Error as ex:
        msg = str(ex)
        if "interrupt" in msg.lower():
            msg = f"Query stopped: it took longer than {SQL_TIME_LIMIT} seconds."
        elif "not authorized" in msg.lower():
            msg = "Only reading data is allowed here."
        return jsonify(error=msg), 400
    finally:
        con.close()


def ensure_fresh_data():
    """Create the database on first run. If the demo data is from an earlier day,
    regenerate it so 'today' on the dashboard always has data."""
    import seed_data
    seed_data.DB_PATH = DB_PATH
    if not DB_PATH.exists():
        seed_data.generate(60)
        return
    con = sqlite3.connect(DB_PATH)
    last = con.execute("SELECT MAX(prod_date) FROM daily_production").fetchone()[0]
    con.close()
    if last is None or last < date.today().isoformat():
        print(f"Demo data ends on {last}; regenerating for today ({date.today()})...")
        seed_data.generate(60)


if ON_VERCEL:  # serverless: there is no "python app.py" step, so build the data on start-up
    ensure_fresh_data()

if __name__ == "__main__":
    ensure_fresh_data()
    if not os.environ.get("CANTEEN_STAFF_PASSWORD"):
        print(f"\n  Staff login password: {STAFF_PASSWORD}\n"
              f"  (stored in {SECRETS_PATH.name}; set CANTEEN_STAFF_PASSWORD to use your own)\n")
    # debug=False keeps a single process so the data check above runs once
    app.run(host="127.0.0.1", port=5000, debug=False)
