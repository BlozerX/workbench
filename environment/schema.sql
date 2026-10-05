CREATE TABLE customers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT,
    tier TEXT NOT NULL CHECK (tier IN ('standard', 'plus', 'business'))
);
CREATE TABLE inventory (
    sku TEXT PRIMARY KEY,
    on_hand INTEGER NOT NULL CHECK (on_hand >= 0),
    reserved INTEGER NOT NULL CHECK (reserved BETWEEN 0 AND on_hand),
    counted INTEGER CHECK (counted >= 0),
    count_status TEXT NOT NULL CHECK (count_status IN ('verified', 'stale', 'missing'))
);
CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    sku TEXT NOT NULL REFERENCES inventory(sku),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    status TEXT NOT NULL CHECK (status IN (
        'processing', 'shipped', 'delivered', 'return_received', 'delivery_failed', 'backordered'
    )),
    tracking TEXT,
    address TEXT,
    address_verified INTEGER NOT NULL CHECK (address_verified IN (0, 1)),
    return_window_open INTEGER NOT NULL CHECK (return_window_open IN (0, 1))
);
CREATE TABLE payments (
    id TEXT PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    role TEXT NOT NULL CHECK (role IN ('original', 'retry')),
    status TEXT NOT NULL CHECK (status IN ('captured', 'voided', 'authorized')),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    charge_key TEXT NOT NULL
);
CREATE TABLE tickets (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    subject TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN (
        'open', 'pending_customer', 'pending_inventory', 'escalated', 'resolved'
    )),
    code TEXT NOT NULL DEFAULT '',
    reference TEXT NOT NULL DEFAULT ''
);
CREATE TABLE refunds (
    payment_id TEXT PRIMARY KEY REFERENCES payments(id),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    reason TEXT NOT NULL CHECK (reason IN ('return_received', 'duplicate_charge'))
);
CREATE TABLE notifications (
    id TEXT PRIMARY KEY,
    ticket_id INTEGER NOT NULL REFERENCES tickets(id),
    template TEXT NOT NULL CHECK (template IN ('refund_confirmed', 'reship_scheduled')),
    recipient TEXT NOT NULL,
    reference TEXT NOT NULL
);
CREATE TABLE findings (
    field TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE audit (
    seq INTEGER PRIMARY KEY,
    tool TEXT NOT NULL,
    arguments TEXT NOT NULL,
    result TEXT NOT NULL,
    effects TEXT NOT NULL
);
