-- Smart Canteen Analytics - database schema (SQLite)
-- All tables are created fresh by seed_data.py

DROP TABLE IF EXISTS order_items;
DROP TABLE IF EXISTS orders;
DROP TABLE IF EXISTS customers;
DROP TABLE IF EXISTS daily_production;
DROP TABLE IF EXISTS stock_movements;
DROP TABLE IF EXISTS recipe;
DROP TABLE IF EXISTS ingredients;
DROP TABLE IF EXISTS menu_items;

-- Food items sold at the counter
CREATE TABLE menu_items (
    item_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    name           TEXT    NOT NULL UNIQUE,
    category       TEXT    NOT NULL,          -- Breakfast, Meals, Snacks, Beverages
    price          REAL    NOT NULL,          -- selling price (Rs)
    cost           REAL    NOT NULL,          -- approx. cost to make (Rs)
    is_veg         INTEGER NOT NULL DEFAULT 1,
    prep_minutes   INTEGER NOT NULL DEFAULT 5,
    available_from TEXT    NOT NULL DEFAULT '08:00',
    available_to   TEXT    NOT NULL DEFAULT '18:00',
    is_available   INTEGER NOT NULL DEFAULT 1,
    icon           TEXT
);

-- Students and staff who order
CREATE TABLE customers (
    customer_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    roll_no       TEXT NOT NULL UNIQUE,
    name          TEXT NOT NULL,
    customer_type TEXT NOT NULL,              -- Student / Staff
    department    TEXT NOT NULL,
    year_of_study INTEGER                     -- NULL for staff
);

-- One row per order (bill)
CREATE TABLE orders (
    order_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id   INTEGER NOT NULL REFERENCES customers(customer_id),
    order_time    TEXT    NOT NULL,           -- 'YYYY-MM-DD HH:MM:SS'
    status        TEXT    NOT NULL,           -- Placed, Preparing, Ready, Collected, Cancelled
    payment_mode  TEXT    NOT NULL,           -- UPI, Cash, Card, Wallet
    total_amount  REAL    NOT NULL,
    wait_minutes  INTEGER                     -- time from order to ready
);

-- Line items of each order
CREATE TABLE order_items (
    order_item_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id      INTEGER NOT NULL REFERENCES orders(order_id),
    item_id       INTEGER NOT NULL REFERENCES menu_items(item_id),
    quantity      INTEGER NOT NULL,
    unit_price    REAL    NOT NULL
);

-- Kitchen production and wastage per item per day
CREATE TABLE daily_production (
    prod_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    prod_date     TEXT    NOT NULL,           -- 'YYYY-MM-DD'
    item_id       INTEGER NOT NULL REFERENCES menu_items(item_id),
    qty_prepared  INTEGER NOT NULL,
    qty_sold      INTEGER NOT NULL DEFAULT 0,
    qty_wasted    INTEGER NOT NULL DEFAULT 0,
    waste_reason  TEXT,                       -- Unsold leftover, Spoiled, Overcooked, Plate waste
    UNIQUE(prod_date, item_id)
);

-- Raw materials in the store room
CREATE TABLE ingredients (
    ingredient_id INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL UNIQUE,
    unit          TEXT NOT NULL,              -- kg, litre, pcs
    current_stock REAL NOT NULL,
    reorder_level REAL NOT NULL,
    unit_cost     REAL NOT NULL,
    supplier      TEXT NOT NULL,
    shelf_life_days INTEGER NOT NULL
);

-- How much of each ingredient one unit of a menu item uses
CREATE TABLE recipe (
    item_id       INTEGER NOT NULL REFERENCES menu_items(item_id),
    ingredient_id INTEGER NOT NULL REFERENCES ingredients(ingredient_id),
    qty_per_unit  REAL    NOT NULL,
    PRIMARY KEY (item_id, ingredient_id)
);

-- Purchases (IN) and kitchen usage (OUT) of ingredients
CREATE TABLE stock_movements (
    movement_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    ingredient_id INTEGER NOT NULL REFERENCES ingredients(ingredient_id),
    movement_date TEXT    NOT NULL,
    movement_type TEXT    NOT NULL,           -- IN / OUT
    quantity      REAL    NOT NULL,
    note          TEXT
);

CREATE INDEX idx_orders_time   ON orders(order_time);
CREATE INDEX idx_oi_order      ON order_items(order_id);
CREATE INDEX idx_oi_item       ON order_items(item_id);
CREATE INDEX idx_prod_date     ON daily_production(prod_date);
CREATE INDEX idx_stock_ing     ON stock_movements(ingredient_id, movement_date);
