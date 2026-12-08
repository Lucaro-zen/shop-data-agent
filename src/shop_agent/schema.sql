PRAGMA foreign_keys = ON;

CREATE TABLE customers (
    customer_id INTEGER PRIMARY KEY,
    region TEXT NOT NULL CHECK(region IN ('North', 'South', 'East', 'West')),
    segment TEXT NOT NULL CHECK(segment IN ('retail', 'business')),
    created_at TEXT NOT NULL
);

CREATE TABLE products (
    product_id INTEGER PRIMARY KEY,
    product_name TEXT NOT NULL,
    category TEXT NOT NULL CHECK(category IN ('Electronics', 'Home', 'Beauty', 'Sports')),
    unit_price REAL NOT NULL CHECK(unit_price > 0),
    unit_cost REAL NOT NULL CHECK(unit_cost >= 0)
);

CREATE TABLE orders (
    order_id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
    order_date TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('completed', 'cancelled', 'pending')),
    channel TEXT NOT NULL CHECK(channel IN ('web', 'mobile', 'offline'))
);

CREATE TABLE order_items (
    order_item_id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(order_id),
    product_id INTEGER NOT NULL REFERENCES products(product_id),
    quantity INTEGER NOT NULL CHECK(quantity > 0),
    unit_price REAL NOT NULL CHECK(unit_price > 0),
    discount REAL NOT NULL CHECK(discount >= 0 AND discount < 1),
    unit_cost REAL NOT NULL CHECK(unit_cost >= 0)
);

CREATE TABLE payments (
    payment_id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL UNIQUE REFERENCES orders(order_id),
    amount REAL NOT NULL CHECK(amount >= 0),
    payment_status TEXT NOT NULL CHECK(payment_status IN ('paid', 'pending', 'cancelled')),
    paid_at TEXT
);

CREATE TABLE returns (
    return_id INTEGER PRIMARY KEY,
    order_item_id INTEGER NOT NULL REFERENCES order_items(order_item_id),
    return_date TEXT NOT NULL,
    reason TEXT NOT NULL,
    refund_amount REAL NOT NULL CHECK(refund_amount >= 0)
);

CREATE INDEX idx_orders_date_status ON orders(order_date, status);
CREATE INDEX idx_orders_customer ON orders(customer_id);
CREATE INDEX idx_items_order ON order_items(order_id);
CREATE INDEX idx_items_product ON order_items(product_id);
CREATE INDEX idx_returns_item ON returns(order_item_id);
