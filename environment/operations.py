import hashlib

from environment.idempotency import IdempotencyConflict, execute
from environment.ledger import payment_view, post_journal


class ToolError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def fetch(db, table, key, value, *, lock=False):
    suffix = " FOR NO KEY UPDATE" if lock else ""
    row = db.execute(f"SELECT * FROM {table} WHERE {key} = %s{suffix}", (value,)).fetchone()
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
        "SELECT * FROM orders WHERE customer_id = %s ORDER BY id", (customer_id,)
    )]


def get_ticket(db, ticket_id):
    return fetch(db, "tickets", "id", ticket_id)


def list_payments(db, order_id):
    get_order(db, order_id)
    return list(db.execute(
        """SELECT p.*, p.amount_cents - p.refunded_cents AS remaining_cents,
                  COALESCE((SELECT jsonb_agg(jsonb_build_object(
                      'id', r.id, 'amount_cents', r.amount_cents, 'reason', r.reason, 'status', r.status
                  ) ORDER BY r.id) FROM refunds r WHERE r.payment_id = p.id), '[]') AS refunds
           FROM payments p WHERE p.order_id = %s ORDER BY p.role, p.id""", (order_id,)
    ))


def reconcile_payment(db, payment_id):
    payment = db.execute("SELECT * FROM payments WHERE id = %s FOR SHARE", (payment_id,)).fetchone()
    if payment is None:
        raise ToolError("not_found", f"No payments record for {payment_id}.")
    refunds = list(db.execute("SELECT * FROM refunds WHERE payment_id = %s ORDER BY id", (payment_id,)))
    journals = list(db.execute(
        "SELECT * FROM journal_transactions WHERE payment_id = %s ORDER BY id", (payment_id,)
    ))
    entries = list(db.execute(
        """SELECT e.* FROM ledger_entries e JOIN journal_transactions j ON j.id = e.journal_id
           WHERE j.payment_id = %s ORDER BY e.id""", (payment_id,)
    ))
    return payment_view(payment, refunds, journals, entries)


def get_inventory(db, sku, *, lock=False):
    row = fetch(db, "inventory", "sku", sku, lock=lock)
    row["available"] = row["on_hand"] - row["reserved"]
    row["allocatable"] = row["count_status"] == "verified" and row["on_hand"] == row["counted"]
    return row


def update_ticket(db, ticket_id, status, code, reference=""):
    get_ticket(db, ticket_id)
    db.execute(
        "UPDATE tickets SET status = %s, code = %s, reference = %s WHERE id = %s",
        (status, code, reference, ticket_id),
    )
    return get_ticket(db, ticket_id)


def record_finding(db, field, value):
    db.execute(
        """INSERT INTO findings (field, value) VALUES (%s, %s)
           ON CONFLICT(field) DO UPDATE SET value = excluded.value""", (field, value)
    )
    return {"field": field, "value": value}


def issue_refund(db, payment_id, reason, amount_cents=None, idempotency_key=None, *, checkpoint=None):
    request = {"payment_id": payment_id, "reason": reason, "amount_cents": amount_cents}
    if idempotency_key is None:
        if amount_cents is not None:
            raise ToolError("invalid_arguments", "An explicit idempotency key is required for partial refunds.")
        idempotency_key = f"full:{payment_id}:{reason}"
    try:
        return execute(db, "issue_refund", idempotency_key, request, lambda: post_refund(
            db, payment_id, reason, amount_cents, idempotency_key, checkpoint
        ))
    except IdempotencyConflict as exc:
        raise ToolError("idempotency_conflict", str(exc)) from exc


def post_refund(db, payment_id, reason, amount_cents, idempotency_key, checkpoint):
    if reason == "duplicate_charge":
        target = fetch(db, "payments", "id", payment_id)
        rows = {row["id"]: row for row in db.execute(
            """SELECT * FROM payments WHERE id = %s OR (order_id = %s AND role = 'original')
               ORDER BY id FOR NO KEY UPDATE""", (payment_id, target["order_id"])
        )}
        payment = rows[payment_id]
        originals = [row for row in rows.values() if row["role"] == "original"
                     and row["status"] == "captured" and row["refunded_cents"] == 0
                     and row["amount_cents"] == payment["amount_cents"] and row["charge_key"] == payment["charge_key"]]
        if payment["role"] != "retry" or len(originals) != 1:
            raise ToolError("policy_denied", "A duplicate must match one unrefunded captured original.")
    else:
        payment = fetch(db, "payments", "id", payment_id, lock=True)
        order = get_order(db, payment["order_id"])
        if not (payment["role"] == "original" and order["status"] == "return_received"
                and order["return_window_open"]):
            raise ToolError("policy_denied", "This payment has no eligible received return.")
    if payment["status"] != "captured":
        raise ToolError("policy_denied", "Only captured payments can be refunded.")
    if db.execute("SELECT 1 FROM refunds WHERE payment_id = %s AND reason <> %s",
                  (payment_id, reason)).fetchone():
        raise ToolError("policy_denied", "This payment already has a refund for another reason.")
    remaining = payment["amount_cents"] - payment["refunded_cents"]
    amount = remaining if amount_cents is None else amount_cents
    if not 0 < amount <= remaining:
        raise ToolError("policy_denied", f"Requested refund exceeds the remaining refundable balance of {remaining} cents.")
    refund_id = "RF-" + hashlib.sha256(idempotency_key.encode()).hexdigest()[:32]
    refund = db.execute(
        """INSERT INTO refunds (id, payment_id, amount_cents, reason) VALUES (%s, %s, %s, %s)
           RETURNING id, payment_id, amount_cents, reason, status""", (refund_id, payment_id, amount, reason)
    ).fetchone()
    db.execute("UPDATE payments SET refunded_cents = refunded_cents + %s WHERE id = %s", (amount, payment_id))
    if checkpoint:
        checkpoint()
    post_journal(db, payment_id, amount, refund_id)
    return refund


def reserve(db, sku, quantity):
    stock = get_inventory(db, sku, lock=True)
    if not stock["allocatable"]:
        raise ToolError("inventory_conflict", "Stock cannot be allocated until the count is reconciled.")
    if stock["available"] < quantity:
        raise ToolError("out_of_stock", "Available stock is below the requested quantity.")
    db.execute("UPDATE inventory SET reserved = reserved + %s WHERE sku = %s", (quantity, sku))


def swap_order_sku(db, order_id, target_sku):
    order = fetch(db, "orders", "id", order_id, lock=True)
    if order["status"] != "processing":
        raise ToolError("policy_denied", "Only processing orders can be modified.")
    if order["sku"] == target_sku:
        return order
    locked = list(db.execute(
        "SELECT sku FROM inventory WHERE sku = ANY(%s) ORDER BY sku FOR NO KEY UPDATE",
        ([order["sku"], target_sku],),
    ))
    if len(locked) != 2:
        raise ToolError("not_found", f"No inventory record for {target_sku}.")
    release = db.execute(
        "UPDATE inventory SET reserved = reserved - %s WHERE sku = %s AND reserved >= %s",
        (order["quantity"], order["sku"], order["quantity"]),
    )
    if release.rowcount != 1:
        raise ToolError("inventory_conflict", "The original reservation is missing.")
    reserve(db, target_sku, order["quantity"])
    db.execute("UPDATE orders SET sku = %s WHERE id = %s", (target_sku, order_id))
    return get_order(db, order_id)


def reconcile_inventory(db, sku):
    stock = get_inventory(db, sku, lock=True)
    if stock["count_status"] != "verified" or stock["counted"] is None:
        raise ToolError("policy_denied", "A verified physical count is required.")
    if stock["counted"] < stock["reserved"]:
        raise ToolError("inventory_conflict", "The verified count is below existing reservations.")
    db.execute("UPDATE inventory SET on_hand = counted WHERE sku = %s", (sku,))
    return get_inventory(db, sku)


def release_backorder(db, order_id):
    order = fetch(db, "orders", "id", order_id, lock=True)
    if order["status"] != "backordered":
        raise ToolError("policy_denied", "This order is not backordered.")
    reserve(db, order["sku"], order["quantity"])
    db.execute("UPDATE orders SET status = 'processing' WHERE id = %s", (order_id,))
    return get_order(db, order_id)


def reship_order(db, order_id):
    order = fetch(db, "orders", "id", order_id, lock=True)
    if order["status"] != "delivery_failed" or not (order["address"] and order["address_verified"]):
        raise ToolError("policy_denied", "Reship requires a failed delivery and a verified address.")
    db.execute(
        "UPDATE orders SET status = 'shipped', tracking = %s WHERE id = %s",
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
               WHERE (p.id = %s OR r.id = %s) AND p.order_id = %s""", (reference, reference, order["id"])
        ).fetchone()
        if recorded is None:
            raise ToolError("policy_denied", "No matching refund is recorded for this ticket's order.")
    elif (order["status"], order["tracking"], reference) != ("shipped", f"RE-{order['id']}", f"RE-{order['id']}"):
        raise ToolError("policy_denied", "Use the recorded tracking number for the new shipment.")
    message_id = f"{ticket_id}:{template}"
    db.execute(
        """INSERT INTO notifications VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT(id) DO NOTHING""", (message_id, ticket_id, template, customer["email"], reference)
    )
    existing = fetch(db, "notifications", "id", message_id)
    if existing["reference"] != reference:
        raise ToolError("policy_denied", "This ticket already sent that template for a different reference.")
    return existing
