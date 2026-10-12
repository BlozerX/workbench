from collections import Counter, defaultdict

from environment.ledger import CASH, PAYABLE, entries_by_journal


def check_invariants(state):
    errors = {}
    refunds = state["refunds"]
    by_payment = Counter()
    for refund in refunds.values():
        by_payment[refund["payment_id"]] += refund["amount_cents"]
    journals = defaultdict(list)
    for journal in state["journal_transactions"].values():
        event = journal["refund_id"] if journal["kind"] == "refund" else journal["payment_id"]
        journals[journal["kind"], event].append(journal)
    entries = entries_by_journal(state["ledger_entries"].values())

    for payment in state["payments"].values():
        key = payment["id"]
        total = by_payment[key]
        captured = payment["amount_cents"] if payment["status"] == "captured" else 0
        if total != payment["refunded_cents"] or not 0 <= total <= captured:
            errors[f"refund_balance:{key}"] = (
                f"Payment {key} has captured {captured}, recorded refunds {total}, "
                f"and balance {payment['refunded_cents']} cents."
            )
        captures = journals["capture", key]
        expected = int(captured > 0)
        if len(captures) != expected:
            errors[f"capture_count:{key}"] = f"Payment {key} has {len(captures)} capture journals, expected {expected}."
        for journal in captures:
            check_posting(errors, entries, journal, captured, CASH, PAYABLE)

    for refund in refunds.values():
        key = refund["id"]
        postings = journals["refund", key]
        if len(postings) != 1:
            errors[f"refund_journal_count:{key}"] = f"Refund {key} has {len(postings)} journals, expected one."
        for journal in postings:
            check_posting(errors, entries, journal, refund["amount_cents"], PAYABLE, CASH)

    reserved_orders = Counter()
    for order in state["orders"].values():
        if order["status"] == "processing":
            reserved_orders[order["sku"]] += order["quantity"]
    for sku, stock in state["inventory"].items():
        if not reserved_orders[sku] <= stock["reserved"] <= stock["on_hand"]:
            errors[f"inventory_balance:{sku}"] = (
                f"SKU {sku} has {reserved_orders[sku]} allocated order units, "
                f"{stock['reserved']} reserved, and {stock['on_hand']} on hand."
            )
    return errors


def check_posting(errors, entries, journal, amount, debit, credit):
    key = journal["id"]
    rows = entries[key]
    accounts = {row["side"]: row["account_id"] for row in rows}
    if len(rows) != 2 or accounts != {"debit": debit, "credit": credit}:
        errors[f"journal_accounts:{key}"] = f"Journal {key} lacks the required debit and credit accounts."
    amounts = sorted(row["amount_cents"] for row in rows)
    if amounts != [amount, amount]:
        errors[f"journal_amount:{key}"] = f"Journal {key} posted {amounts}, expected two entries of {amount} cents."
