# Smart Canteen Analytics: Food Demand, Customer Behaviour & Waste Analysis

A working demo of a college canteen web app with a **frontend** (student ordering, counter screen, analytics dashboards) and a **backend** (Python Flask REST API + SQLite database). Every order placed in the app is stored in SQL and shows up in the analytics right away. All data can be exported to Excel/CSV for Power BI.

> ⚠️ **All data is synthetic.** `seed_data.py` generates 60 days of realistic but made-up orders, customers, production, wastage and stock. No real person or real canteen data is included.

---

## 1. How to run it

You need **Python 3.10 or newer** ([python.org](https://www.python.org/downloads/)).

**Windows:** double-click `run_windows.bat`.

**macOS / Linux:** run `./run_mac_linux.sh`.

**Or manually:**
```bash
python -m venv venv
venv\Scripts\activate          # Windows   (macOS/Linux: source venv/bin/activate)
pip install -r requirements.txt
python app.py
```
Then open **http://127.0.0.1:5000** in your browser.

**Staff login:** the Counter, Dashboard, Wastage, Inventory and Reports pages need the staff password. It is printed in the terminal when the app starts (and kept in `.canteen_secrets.json`). To choose your own, start the app with `CANTEEN_STAFF_PASSWORD=yourpassword python app.py` (Windows: `set CANTEEN_STAFF_PASSWORD=yourpassword` first). Student pages (Order Food, Track Order) need no login.

Everything works offline once the two packages are installed (the chart library is bundled in `static/vendor`).

The database is rebuilt automatically when the app starts on a new day, so "today" always has data. To rebuild it by hand: `python seed_data.py` (or `python seed_data.py --days 120` for more history). Rebuilding removes orders you placed during testing.

---

### Deploying on Vercel
The app runs on Vercel as a Python (Flask) project with no extra config. Set two environment variables in the Vercel project: `CANTEEN_STAFF_PASSWORD` (the staff login) and `CANTEEN_SECRET_KEY` (any long random string, keeps staff logged in). On Vercel the demo database is rebuilt in `/tmp` each time a server instance starts, so orders placed on the live site are **temporary** and can disappear. For lasting data, switch to a hosted database (for example Postgres).

---

## 2. What to show (suggested demo flow, ~5 minutes)

| Step | Page | What it shows |
|---|---|---|
| 1 | **Order Food** (`/`) | Student picks items, enters roll number (click a demo account), pays by UPI/Cash, and gets a token. "Only N left" badges come from today's kitchen production. |
| 2 | **Track Order** (`/track`) | Live status: Placed → Preparing → Ready → Collected. |
| 3 | **Counter** (`/counter`) | Kitchen staff move the order along. The tracking page updates on its own. |
| 4 | **Dashboard** (`/admin`) | KPIs, daily revenue, **peak hours**, **day × hour heatmap**, item demand, category split, payment modes, departments, visit frequency, top customers, auto-generated insights, and a **demand forecast** for the next day. |
| 5 | **Wastage** (`/admin/waste`) | Waste % trend, reasons, waste by item and weekday, money lost, and a closing-time form to log today's waste. |
| 6 | **Inventory** (`/admin/inventory`) | Ingredient stock, which is reduced automatically from each order through the recipe table. Shows reorder alerts, days of stock left, purchase/usage history, and restocking. |
| 7 | **Reports & SQL** (`/admin/reports`) | Download Excel/CSV for Power BI, plus a read-only **SQL lab** with example analysis queries. |

---

## 3. Architecture

```
Browser (HTML/CSS/JavaScript + Chart.js)
        │  fetch() JSON
        ▼
Flask backend (app.py)  ── REST API: /api/menu, /api/orders, /api/analytics/*, /api/inventory, /api/export/*
        │  SQL
        ▼
SQLite database (canteen.db)  ◀── seed_data.py (synthetic data generator)
        │
        └── Excel / CSV export ──▶ Excel, Power BI
```

### Project files
```
app.py            Flask backend: pages + JSON API + analytics SQL + exports
seed_data.py      Synthetic data generator (rules for peak hours, weekdays, wastage, stock)
schema.sql        Database tables
templates/        HTML pages (Jinja templates)
static/css, js    Styling and shared JavaScript
static/vendor     Chart.js 4.4.1 (bundled for offline use)
```

### Database tables
| Table | Purpose |
|---|---|
| `menu_items` | Items, category, selling price, cost price, serving hours |
| `customers` | Students and staff (roll no, department, year) |
| `orders` | One row per bill: time, status, payment mode, total, waiting time |
| `order_items` | Items in each order |
| `daily_production` | Per item per day: prepared, sold, wasted, waste reason |
| `ingredients` | Stock, reorder level, unit cost, supplier, shelf life |
| `recipe` | Ingredient quantity used per item (links sales to stock) |
| `stock_movements` | Purchases (IN) and kitchen usage (OUT) |

### How the synthetic data is generated
- Opening hours 8 AM to 6 PM. Monday to Friday is busy, Saturday is a half day, Sunday is closed, and there are 2 holidays.
- Rushes at breakfast (8:00 to 9:30), the short break (10:30 to 11:15), lunch (12:30 to 2:00) and evening snacks (3:30 to 4:30).
- One college-fest day has a spike in orders. The last 2 weeks are an exam period with about 15% fewer orders.
- The kitchen cooks based on the average of the last 4 same weekdays plus a buffer. When demand drops (for example during exams), wastage rises, which is the pattern the forecast is meant to fix.
- About 80 "regular" students order far more often than the rest, which shows up in the customer behaviour charts.
- The random seed is fixed, so the history is reproducible. Today's orders depend on the time you run it.

### Demand forecast method
Expected sales for the next day = average units sold on the same weekday over the last 4 weeks. The recommended quantity to cook = expected sales + 5%. "Saving" = (usually cooked − recommended) × cost price. This is a simple moving-average baseline, chosen to be easy to explain. A natural next step for the project is to compare it with a regression or time-series model in Python.

---

## 4. Power BI

1. Open **Reports & SQL** and download `canteen_data.xlsx`.
2. In Power BI Desktop, go to **Get data → Excel workbook** and load `sales_fact` and `daily_production_waste` (plus the other sheets if you need them).
3. Suggested visuals: revenue by date (line), a matrix of `weekday` × `order_hour` with conditional formatting (peak-hour heatmap), waste by item (bar), and slicers for category and department.
4. Example DAX: `Waste % = DIVIDE(SUM(daily_production_waste[qty_wasted]), SUM(daily_production_waste[qty_prepared]))`

Power BI menus change between versions, so check Microsoft's documentation if a step looks different.

---

## 5. Limitations (good to mention to faculty)
- Security: staff pages are protected by one shared staff password; students have no login, so anyone who knows a roll number can order under it or see its order history. The app uses Flask's development server and listens only on this computer (127.0.0.1). It is not meant for real deployment as is.
- Built-in protections: staff-only API, brute-force delay on login, cross-site request (CSRF) blocking, security headers, input validation, a 3-second limit and read-only access in the SQL lab, and spreadsheet formula-injection protection in exports.
- The data is simulated. Real-world findings would need data collected from an actual canteen (for example from POS exports or manual waste logs).
- Prices are in Indian Rupees (₹) and the menu is a typical South Indian college canteen. You can change both in `seed_data.py`.
