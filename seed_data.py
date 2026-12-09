"""
seed_data.py - builds canteen.db and fills it with SYNTHETIC (made-up) data.

The data is generated with fixed rules so it looks like a real college canteen:
  * Breakfast rush 8:00-9:30, short-break rush 10:30-11:15,
    lunch rush 12:30-14:00, evening snacks 15:30-17:00
  * Monday-Friday busy, Saturday half day, Sunday closed
  * Kitchen prepares food from "usual" demand, so slow days create wastage
  * Ingredients are consumed by recipes and re-ordered when stock runs low

Run:  python seed_data.py            (60 days of history, the default)
      python seed_data.py --days 120
Nothing here is real customer data.
"""
import argparse
import random
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent
DB_PATH = BASE / "canteen.db"

# name, category, price, cost, veg, prep_minutes, from, to, icon, overproduction_buffer
MENU = [
    ("Idli (2 pcs)",        "Breakfast", 30, 12, 1, 2, "08:00", "11:00", "🍚", 0.12),
    ("Plain Dosa",          "Breakfast", 35, 13, 1, 5, "08:00", "11:00", "🥞", 0.06),
    ("Masala Dosa",         "Breakfast", 50, 20, 1, 6, "08:00", "11:00", "🥞", 0.08),
    ("Pongal",              "Breakfast", 40, 15, 1, 2, "08:00", "11:00", "🍲", 0.20),
    ("Poori Masala",        "Breakfast", 45, 18, 1, 4, "08:00", "11:00", "🫓", 0.18),
    ("Veg Meals",           "Meals",     70, 32, 1, 3, "12:00", "15:00", "🍛", 0.15),
    ("Chicken Biryani",     "Meals",    110, 55, 0, 3, "12:00", "15:00", "🍗", 0.14),
    ("Veg Biryani",         "Meals",     80, 35, 1, 3, "12:00", "15:00", "🍛", 0.22),
    ("Egg Fried Rice",      "Meals",     75, 30, 0, 7, "12:00", "15:00", "🍳", 0.05),
    ("Veg Fried Rice",      "Meals",     65, 26, 1, 7, "12:00", "15:00", "🍚", 0.05),
    ("Chapati Kurma (2)",   "Meals",     45, 18, 1, 4, "12:00", "15:00", "🫓", 0.16),
    ("Parotta (2) & Salna", "Meals",     50, 20, 1, 5, "12:00", "15:00", "🫓", 0.12),
    ("Veg Noodles",         "Snacks",    60, 24, 1, 7, "10:30", "18:00", "🍜", 0.05),
    ("Samosa",              "Snacks",    15,  6, 1, 1, "10:30", "18:00", "🥟", 0.20),
    ("Veg Puff",            "Snacks",    20,  8, 1, 1, "10:30", "18:00", "🥐", 0.18),
    ("Egg Puff",            "Snacks",    25, 10, 0, 1, "10:30", "18:00", "🥐", 0.15),
    ("Onion Bajji",         "Snacks",    20,  7, 1, 3, "15:00", "18:00", "🧅", 0.25),
    ("Tea",                 "Beverages", 12,  4, 1, 1, "08:00", "18:00", "🍵", 0.03),
    ("Coffee",              "Beverages", 15,  5, 1, 1, "08:00", "18:00", "☕", 0.03),
    ("Fresh Lime Juice",    "Beverages", 25,  8, 1, 2, "10:30", "18:00", "🍋", 0.02),
    ("Sweet Lassi",         "Beverages", 30, 12, 1, 2, "10:30", "18:00", "🥛", 0.08),
]

# relative popularity inside each category
POPULARITY = {
    "Idli (2 pcs)": 9, "Plain Dosa": 6, "Masala Dosa": 8, "Pongal": 5, "Poori Masala": 6,
    "Veg Meals": 10, "Chicken Biryani": 9, "Veg Biryani": 4, "Egg Fried Rice": 6,
    "Veg Fried Rice": 5, "Chapati Kurma (2)": 4, "Parotta (2) & Salna": 7,
    "Veg Noodles": 6, "Samosa": 10, "Veg Puff": 7, "Egg Puff": 6, "Onion Bajji": 5,
    "Tea": 12, "Coffee": 9, "Fresh Lime Juice": 5, "Sweet Lassi": 3,
}

# name, unit, reorder_level, unit_cost, supplier, shelf_life_days, target_stock
INGREDIENTS = [
    ("Rice",               "kg",     40, 52,  "Sri Murugan Traders",   180, 150),
    ("Idli/Dosa Batter",   "kg",     15, 45,  "In-house / Annapoorna",   2,  40),
    ("Wheat Flour (Atta)", "kg",     20, 42,  "Sri Murugan Traders",    90,  70),
    ("Maida",              "kg",     15, 40,  "Sri Murugan Traders",    90,  50),
    ("Chicken",            "kg",     10, 240, "Fresh Meat Centre",       2,  30),
    ("Eggs",               "pcs",   120, 6,   "Poultry Farm Direct",    14, 400),
    ("Potato",             "kg",     20, 35,  "Uzhavar Market",         20,  70),
    ("Onion",              "kg",     25, 40,  "Uzhavar Market",         25,  80),
    ("Tomato",             "kg",     15, 30,  "Uzhavar Market",          7,  45),
    ("Mixed Vegetables",   "kg",     20, 45,  "Uzhavar Market",          4,  55),
    ("Cooking Oil",        "litre",  20, 140, "Gold Winner Agency",    180,  60),
    ("Milk",               "litre",  25, 54,  "Aavin Booth",             2,  70),
    ("Tea Powder",         "kg",      2, 480, "Sri Murugan Traders",   365,   6),
    ("Coffee Powder",      "kg",      2, 620, "Sri Murugan Traders",   180,   6),
    ("Sugar",              "kg",     10, 45,  "Sri Murugan Traders",   365,  35),
    ("Lemon",              "pcs",    60, 4,   "Uzhavar Market",         10, 200),
    ("Curd",               "kg",     10, 60,  "Aavin Booth",             3,  30),
    ("Toor Dal",           "kg",     10, 140, "Sri Murugan Traders",   180,  35),
    ("Besan (Gram Flour)", "kg",      5, 90,  "Sri Murugan Traders",    90,  15),
    ("Noodles",            "kg",      5, 120, "Wholesale Mart",        180,  15),
]

# item -> {ingredient: quantity used per 1 unit sold}
RECIPES = {
    "Idli (2 pcs)":        {"Idli/Dosa Batter": 0.12, "Toor Dal": 0.01},
    "Plain Dosa":          {"Idli/Dosa Batter": 0.10, "Cooking Oil": 0.01},
    "Masala Dosa":         {"Idli/Dosa Batter": 0.10, "Potato": 0.08, "Onion": 0.03, "Cooking Oil": 0.015},
    "Pongal":              {"Rice": 0.08, "Toor Dal": 0.03, "Cooking Oil": 0.01},
    "Poori Masala":        {"Wheat Flour (Atta)": 0.08, "Potato": 0.07, "Cooking Oil": 0.03},
    "Veg Meals":           {"Rice": 0.20, "Toor Dal": 0.04, "Mixed Vegetables": 0.10, "Curd": 0.05, "Tomato": 0.03},
    "Chicken Biryani":     {"Rice": 0.18, "Chicken": 0.15, "Onion": 0.05, "Curd": 0.02, "Cooking Oil": 0.02},
    "Veg Biryani":         {"Rice": 0.18, "Mixed Vegetables": 0.10, "Onion": 0.04, "Cooking Oil": 0.02},
    "Egg Fried Rice":      {"Rice": 0.16, "Eggs": 2, "Onion": 0.03, "Cooking Oil": 0.02},
    "Veg Fried Rice":      {"Rice": 0.16, "Mixed Vegetables": 0.08, "Cooking Oil": 0.02},
    "Chapati Kurma (2)":   {"Wheat Flour (Atta)": 0.09, "Mixed Vegetables": 0.06, "Cooking Oil": 0.01},
    "Parotta (2) & Salna": {"Maida": 0.12, "Onion": 0.03, "Tomato": 0.03, "Cooking Oil": 0.03},
    "Veg Noodles":         {"Noodles": 0.10, "Mixed Vegetables": 0.06, "Cooking Oil": 0.015},
    "Samosa":              {"Maida": 0.03, "Potato": 0.04, "Cooking Oil": 0.02},
    "Veg Puff":            {"Maida": 0.04, "Mixed Vegetables": 0.03, "Cooking Oil": 0.01},
    "Egg Puff":            {"Maida": 0.04, "Eggs": 0.5, "Onion": 0.02, "Cooking Oil": 0.01},
    "Onion Bajji":         {"Besan (Gram Flour)": 0.04, "Onion": 0.05, "Cooking Oil": 0.025},
    "Tea":                 {"Milk": 0.08, "Tea Powder": 0.004, "Sugar": 0.012},
    "Coffee":              {"Milk": 0.10, "Coffee Powder": 0.005, "Sugar": 0.012},
    "Fresh Lime Juice":    {"Lemon": 1, "Sugar": 0.025},
    "Sweet Lassi":         {"Curd": 0.15, "Sugar": 0.02},
}

DEPARTMENTS = ["CSE", "IT", "ECE", "EEE", "MECH", "CIVIL", "AI&DS", "MBA"]
FIRST_NAMES = ["Arun", "Priya", "Karthik", "Divya", "Vignesh", "Keerthana", "Surya", "Nivetha",
               "Rahul", "Swetha", "Ajith", "Harini", "Gokul", "Meena", "Praveen", "Sandhya",
               "Dinesh", "Kavya", "Manoj", "Lakshmi", "Hari", "Anitha", "Sanjay", "Pooja",
               "Naveen", "Deepika", "Vishal", "Abinaya", "Ashwin", "Janani", "Ravi", "Shalini",
               "Bala", "Yamini", "Siva", "Monisha", "Tharun", "Ramya", "Kishore", "Gayathri"]
INITIALS = list("ABCDEGJKLMNPRSTV")

# (start minute, end minute, weight) - minutes from midnight; weight = relative traffic
TRAFFIC = [
    (8*60, 8*60+30, 4), (8*60+30, 9*60, 8), (9*60, 9*60+30, 6), (9*60+30, 10*60+30, 2),
    (10*60+30, 11*60+15, 11), (11*60+15, 12*60+30, 2), (12*60+30, 13*60, 15),
    (13*60, 13*60+30, 17), (13*60+30, 14*60, 10), (14*60, 15*60, 3), (15*60, 15*60+30, 4),
    (15*60+30, 16*60+30, 9), (16*60+30, 17*60+30, 5), (17*60+30, 18*60, 2),
]
WEEKDAY_BASE = {0: 360, 1: 380, 2: 390, 3: 375, 4: 330, 5: 170}   # Sunday (6) closed
PAYMENT_STUDENT = (["UPI", "Cash", "Wallet", "Card"], [62, 28, 7, 3])
PAYMENT_STAFF = (["UPI", "Cash", "Card", "Wallet"], [55, 20, 20, 5])
WASTE_REASONS = (["Unsold leftover", "Plate waste", "Spoiled", "Overcooked"], [70, 15, 10, 5])


def to_min(hhmm):
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def build_customers(cur):
    rows, used = [], set()
    for i in range(650):
        dept = random.choice(DEPARTMENTS)
        year = random.choice([1, 2, 3, 4]) if dept != "MBA" else random.choice([1, 2])
        batch = 26 - year  # e.g. 4th years joined in 2022 -> "22"
        roll = f"{batch}{dept.replace('&', '')}{random.randint(1, 180):03d}"
        if roll in used:
            continue
        used.add(roll)
        rows.append((roll, f"{random.choice(FIRST_NAMES)} {random.choice(INITIALS)}", "Student", dept, year))
    for i in range(70):
        rows.append((f"STF{i+1:03d}", f"{random.choice(['Dr. ', 'Prof. ', 'Mr. ', 'Ms. '])}{random.choice(FIRST_NAMES)} {random.choice(INITIALS)}",
                     "Staff", random.choice(DEPARTMENTS + ["Admin", "Library"]), None))
    cur.executemany("INSERT INTO customers (roll_no,name,customer_type,department,year_of_study) VALUES (?,?,?,?,?)", rows)
    cur.execute("SELECT customer_id, customer_type FROM customers")
    data = cur.fetchall()
    return [c for c, t in data if t == "Student"], [c for c, t in data if t == "Staff"]


def pick_time(rng_slots, weights):
    s, e, _ = random.choices(rng_slots, weights=weights)[0]
    return random.randint(s, e - 1)


def generate(days):
    random.seed(42)
    if DB_PATH.exists():
        DB_PATH.unlink()
    con = sqlite3.connect(DB_PATH)
    cur = con.cursor()
    cur.executescript((BASE / "schema.sql").read_text(encoding="utf-8"))

    # --- menu, ingredients, recipes ----------------------------------------
    for m in MENU:
        cur.execute("""INSERT INTO menu_items (name,category,price,cost,is_veg,prep_minutes,
                       available_from,available_to,icon) VALUES (?,?,?,?,?,?,?,?,?)""", m[:9])
    cur.execute("SELECT item_id, name FROM menu_items")
    item_id = {n: i for i, n in cur.fetchall()}
    menu = {m[0]: m for m in MENU}

    for ing in INGREDIENTS:
        cur.execute("""INSERT INTO ingredients (name,unit,current_stock,reorder_level,unit_cost,supplier,shelf_life_days)
                       VALUES (?,?,?,?,?,?,?)""", (ing[0], ing[1], ing[6], ing[2], ing[3], ing[4], ing[5]))
    cur.execute("SELECT ingredient_id, name FROM ingredients")
    ing_id = {n: i for i, n in cur.fetchall()}
    for item, parts in RECIPES.items():
        for ing, q in parts.items():
            cur.execute("INSERT INTO recipe VALUES (?,?,?)", (item_id[item], ing_id[ing], q))

    students, staff = build_customers(cur)
    # a few "regulars" order far more often - realistic customer behaviour
    regulars = random.sample(students, 80)
    student_pool = students + regulars * 6

    now = datetime.now().replace(microsecond=0)
    today = now.date()
    start = today - timedelta(days=days)
    holidays = {start + timedelta(days=d) for d in (17, 38)}         # two college holidays
    fest_day = start + timedelta(days=days - 12)                      # college fest -> spike

    low_at_end = {"Chicken", "Milk", "Tomato", "Tea Powder"}           # to show alerts in the demo
    history = defaultdict(list)                                       # (weekday,item) -> sold list

    order_rows, item_rows = [], []
    order_id = 0
    d = start
    while d <= today:
        wd = d.weekday()
        if wd == 6 or d in holidays:
            d += timedelta(days=1)
            continue
        n_orders = WEEKDAY_BASE[wd] * random.uniform(0.88, 1.12)
        if d == fest_day:
            n_orders *= 1.55
        if (today - d).days < 14:            # end-semester exams: fewer students on campus
            n_orders *= 0.85
        n_orders = int(n_orders)
        slots = TRAFFIC if wd != 5 else [t for t in TRAFFIC if t[1] <= 14 * 60]
        sw = [w for _, _, w in slots]

        sold = defaultdict(int)
        slot_load = defaultdict(int)
        day_orders = []
        for _ in range(n_orders):
            minute = pick_time(slots, sw)
            if d == today and minute > now.hour * 60 + now.minute:
                continue
            avail = [m for m in MENU if to_min(m[6]) <= minute < to_min(m[7])]
            n_lines = random.choices([1, 2, 3], weights=[55, 35, 10])[0]
            chosen = set()
            for _ in range(n_lines):
                it = random.choices(avail, weights=[POPULARITY[a[0]] for a in avail])[0]
                chosen.add(it[0])
            is_staff = random.random() < 0.12
            cust = random.choice(staff) if is_staff else random.choice(student_pool)
            pay = random.choices(*(PAYMENT_STAFF if is_staff else PAYMENT_STUDENT))[0]
            lines = [(name, random.choices([1, 2], weights=[85, 15])[0]) for name in chosen]
            slot_load[minute // 15] += 1
            day_orders.append((minute, cust, pay, lines))

        day_orders.sort()
        for minute, cust, pay, lines in day_orders:
            order_id += 1
            ts = datetime.combine(d, datetime.min.time()) + timedelta(minutes=minute, seconds=random.randint(0, 59))
            total = sum(menu[n][2] * q for n, q in lines)
            prep = max(menu[n][5] for n, _ in lines)
            wait = int(prep + slot_load[minute // 15] * 0.35 + random.randint(0, 3))
            age_min = (now - ts).total_seconds() / 60
            if d < today or age_min > wait + 10:
                status = "Collected" if random.random() > 0.01 else "Cancelled"
            elif age_min > wait:
                status = "Ready"
            elif age_min > 1:
                status = "Preparing"
            else:
                status = "Placed"
            order_rows.append((order_id, cust, ts.strftime("%Y-%m-%d %H:%M:%S"), status, pay, total, wait))
            for n, q in lines:
                item_rows.append((order_id, item_id[n], q, menu[n][2]))
                if status != "Cancelled":
                    sold[n] += q

        # --- kitchen production & wastage ----------------------------------
        for m in MENU:
            n = m[0]
            past = history[(wd, n)][-4:]
            usual = (sum(past) / len(past)) if past else sold[n] * random.uniform(0.95, 1.2)
            if d == today:
                # today's batch: planned from usual demand, wastage logged at closing time
                planned = max(int(usual * (1 + m[9])), sold[n] + random.randint(5, 25))
                prepared, wasted, reason = planned, 0, None
            else:
                prepared = max(sold[n], int(round(usual * (1 + m[9] * 0.6) * random.uniform(0.94, 1.05))))
                leftover = prepared - sold[n]
                plate = int(sold[n] * random.uniform(0.0, 0.03)) if m[1] in ("Meals", "Breakfast") else 0
                wasted = leftover + plate
                reason = random.choices(*WASTE_REASONS)[0] if wasted else None
                if wasted and leftover == 0:
                    reason = "Plate waste"
            history[(wd, n)].append(sold[n])
            cur.execute("""INSERT INTO daily_production (prod_date,item_id,qty_prepared,qty_sold,qty_wasted,waste_reason)
                           VALUES (?,?,?,?,?,?)""", (d.isoformat(), item_id[n], prepared, sold[n], wasted, reason))
        d += timedelta(days=1)

    cur.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?,?)", order_rows)
    cur.executemany("INSERT INTO order_items (order_id,item_id,quantity,unit_price) VALUES (?,?,?,?)", item_rows)
    con.commit()
    build_stock_movements(cur, ing_id, today, low_at_end)
    con.commit()
    con.close()
    print(f"Created {DB_PATH.name}: {len(order_rows):,} orders, {len(item_rows):,} order lines, "
          f"{days} days ({start} to {today}). All data is SYNTHETIC.")


def build_stock_movements(cur, ing_id, today, low_at_end):
    """Replay daily ingredient usage from daily_production and add purchases when stock is low."""
    cur.execute("""SELECT p.prod_date, r.ingredient_id, SUM(r.qty_per_unit * p.qty_prepared)
                   FROM daily_production p JOIN recipe r ON r.item_id = p.item_id
                   GROUP BY p.prod_date, r.ingredient_id ORDER BY p.prod_date""")
    usage = defaultdict(dict)
    for d, iid, q in cur.fetchall():
        usage[d][iid] = q
    cur.execute("SELECT ingredient_id, name, reorder_level, current_stock FROM ingredients")
    info = {iid: (name, rl, tgt) for iid, name, rl, tgt in cur.fetchall()}
    stock = {iid: tgt for iid, (_, _, tgt) in info.items()}
    moves = []
    for d in sorted(usage):
        days_left = (today - date.fromisoformat(d)).days
        for iid, (name, rl, tgt) in info.items():
            q = usage[d].get(iid, 0)
            if q:
                stock[iid] -= q
                moves.append((iid, d, "OUT", round(q, 3), "Kitchen usage"))
            # purchase at the start of the next day when below reorder level
            hold_back = name in low_at_end and days_left <= 3
            if stock[iid] < rl * 1.3 and not hold_back:
                buy = round(tgt - stock[iid] + random.uniform(0, tgt * 0.1), 1)
                stock[iid] += buy
                moves.append((iid, d, "IN", buy, "Purchase"))
    # make the "held back" items sit below reorder level today
    for iid, (name, rl, tgt) in info.items():
        if name in low_at_end and stock[iid] >= rl:
            stock[iid] = round(rl * random.uniform(0.4, 0.85), 2)
        stock[iid] = max(0, round(stock[iid], 2))
        cur.execute("UPDATE ingredients SET current_stock=? WHERE ingredient_id=?", (stock[iid], iid))
    cur.executemany("INSERT INTO stock_movements (ingredient_id,movement_date,movement_type,quantity,note) VALUES (?,?,?,?,?)", moves)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=60)
    generate(ap.parse_args().days)
