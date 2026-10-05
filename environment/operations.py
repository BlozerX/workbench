import sqlite3


class ToolError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def fetch(db, table, key, value):
    row = db.execute(f"SELECT * FROM {table} WHERE {key} = ?", (value,)).fetchone()
    if row is None:
        raise ToolError("not_found", f"No {table} record for {value}.")
    return dict(row)


def get_order(db, order_id):
    return fetch(db, "orders", "id", order_id)


def get_customer(db, customer_id):
    return fetch(db, "customers", "id", customer_id)


def list_customer_orders(db, customer_id):
    get_customer(db, customer_id)
    return [dict(row) for row in db.execute(
        "SELECT * FROM orders WHERE customer_id = ? ORDER BY id", (customer_id,)
    )]


def get_ticket(db, ticket_id):
    return fetch(db, "tickets", "id", ticket_id)


def list_payments(db, order_id):
    get_order(db, order_id)
    return [dict(row) for row in db.execute(
        """SELECT p.*, r.reason AS refund_reason, r.amount_cents AS refunded_cents
           FROM payments p LEFT JOIN refunds r ON p.id = r.payment_id
           WHERE p.order_id = ? ORDER BY p.role, p.id""", (order_id,)
    )]


def get_inventory(db, sku):
    row = fetch(db, "inventory", "sku", sku)
    row["available"] = row["on_hand"] - row["reserved"]
    row["allocatable"] = row["count_status"] == "verified" and row["on_hand"] == row["counted"]
    return row


def update_ticket(db, ticket_id, status, code, reference=""):
    get_ticket(db, ticket_id)
    db.execute(
        "UPDATE tickets SET status = ?, code = ?, reference = ? WHERE id = ?",
        (status, code, reference, ticket_id),
    )
    return get_ticket(db, ticket_id)


def record_finding(db, field, value):
    db.execute(
        """INSERT INTO findings (field, value) VALUES (?, ?)
           ON CONFLICT(field) DO UPDATE SET value = excluded.value""", (field, value)
    )
    return {"field": field, "value": value}


def issue_refund(db, payment_id, reason):
    payment = fetch(db, "payments", "id", payment_id)
    existing = db.execute("SELECT * FROM refunds WHERE payment_id = ?", (payment_id,)).fetchone()
    if existing:
        if existing["reason"] == reason:
            return dict(existing)
        raise ToolError("policy_denied", "Payment was already refunded for another reason.")
    if payment["status"] != "captured":
        raise ToolError("policy_denied", "Only captured payments can be refunded.")
    if reason == "return_received":
        order = get_order(db, payment["order_id"])
        if not (payment["role"] == "original" and order["status"] == "return_received"
                and order["return_window_open"]):
            raise ToolError("policy_denied", "This payment has no eligible received return.")
    else:
        original = db.execute(
            """SELECT p.id FROM payments p LEFT JOIN refunds r ON p.id = r.payment_id
               WHERE p.order_id = :order_id AND p.role = 'original' AND p.status = 'captured'
               AND p.charge_key = :charge_key AND p.amount_cents = :amount_cents
               AND r.payment_id IS NULL""", payment
        ).fetchall()
        if payment["role"] != "retry" or len(original) != 1:
            raise ToolError("policy_denied", "A duplicate must match one unrefunded captured original.")
    db.execute("INSERT INTO refunds VALUES (?, ?, ?)", (payment_id, payment["amount_cents"], reason))
    return fetch(db, "refunds", "payment_id", payment_id)


def reserve(db, sku, quantity):
    stock = get_inventory(db, sku)
    if not stock["allocatable"]:
        raise ToolError("inventory_conflict", "Stock cannot be allocated until the count is reconciled.")
    if stock["available"] < quantity:
        raise ToolError("out_of_stock", "Available stock is below the requested quantity.")
    db.execute("UPDATE inventory SET reserved = reserved + ? WHERE sku = ?", (quantity, sku))


def swap_order_sku(db, order_id, target_sku):
    order = get_order(db, order_id)
    if order["status"] != "processing":
        raise ToolError("policy_denied", "Only processing orders can be modified.")
    if order["sku"] == target_sku:
        return order
    release = db.execute(
        "UPDATE inventory SET reserved = reserved - ? WHERE sku = ? AND reserved >= ?",
        (order["quantity"], order["sku"], order["quantity"]),
    )
    if release.rowcount != 1:
        raise ToolError("inventory_conflict", "The original reservation is missing.")
    reserve(db, target_sku, order["quantity"])
    db.execute("UPDATE orders SET sku = ? WHERE id = ?", (target_sku, order_id))
    return get_order(db, order_id)


def reconcile_inventory(db, sku):
    stock = get_inventory(db, sku)
    if stock["count_status"] != "verified" or stock["counted"] is None:
        raise ToolError("policy_denied", "A verified physical count is required.")
    if stock["counted"] < stock["reserved"]:
        raise ToolError("inventory_conflict", "The verified count is below existing reservations.")
    db.execute("UPDATE inventory SET on_hand = counted WHERE sku = ?", (sku,))
    return get_inventory(db, sku)


def release_backorder(db, order_id):
    order = get_order(db, order_id)
    if order["status"] != "backordered":
        raise ToolError("policy_denied", "This order is not backordered.")
    reserve(db, order["sku"], order["quantity"])
    db.execute("UPDATE orders SET status = 'processing' WHERE id = ?", (order_id,))
    return get_order(db, order_id)


def reship_order(db, order_id):
    order = get_order(db, order_id)
    if order["status"] != "delivery_failed" or not (order["address"] and order["address_verified"]):
        raise ToolError("policy_denied", "Reship requires a failed delivery and a verified address.")
    db.execute(
        "UPDATE orders SET status = 'shipped', tracking = ? WHERE id = ?",
        (f"RE-{order_id}", order_id),
    )
    return get_order(db, order_id)


def notify_customer(db, ticket_id, template, reference):
    ticket = get_ticket(db, ticket_id)
    order = get_order(db, ticket["order_id"])
    customer = get_customer(db, order["customer_id"])
    if not customer["email"]:
        raise ToolError("missing_contact", "The customer has no email on file.")
    if template == "refund_confirmed":
        recorded = db.execute(
            """SELECT 1 FROM refunds r JOIN payments p ON p.id = r.payment_id
               WHERE p.id = ? AND p.order_id = ?""", (reference, order["id"])
        ).fetchone()
        if recorded is None:
            raise ToolError("policy_denied", "No matching refund is recorded for this ticket's order.")
    elif (order["status"], order["tracking"], reference) != ("shipped", f"RE-{order['id']}", f"RE-{order['id']}"):
        raise ToolError("policy_denied", "Use the recorded tracking number for the new shipment.")
    message_id = f"{ticket_id}:{template}"
    try:
        db.execute("INSERT INTO notifications VALUES (?, ?, ?, ?, ?)",
                   (message_id, ticket_id, template, customer["email"], reference))
    except sqlite3.IntegrityError:
        existing = fetch(db, "notifications", "id", message_id)
        if existing["reference"] != reference:
            raise ToolError("policy_denied", "This ticket already sent that template for a different reference.")
    return fetch(db, "notifications", "id", message_id)
