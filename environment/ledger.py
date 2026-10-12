from collections import defaultdict

CASH = "cash_clearing"
PAYABLE = "merchant_payable"


def post_journal(db, payment_id, amount, refund_id=None):
    kind = "refund" if refund_id else "capture"
    journal_id = f"{kind}:{refund_id or payment_id}"
    debit, credit = (PAYABLE, CASH) if refund_id else (CASH, PAYABLE)
    db.execute("INSERT INTO journal_transactions (id, kind, payment_id, refund_id) VALUES (%s, %s, %s, %s)",
               (journal_id, kind, payment_id, refund_id))
    db.execute(
        """INSERT INTO ledger_entries (id, journal_id, account_id, side, amount_cents)
           VALUES (%s, %s, %s, 'debit', %s), (%s, %s, %s, 'credit', %s)""",
        (f"{journal_id}:debit", journal_id, debit, amount,
         f"{journal_id}:credit", journal_id, credit, amount),
    )


def entries_by_journal(entries):
    groups = defaultdict(list)
    for entry in entries:
        groups[entry["journal_id"]].append(entry)
    return groups


def payment_view(payment, refunds, journals, entries):
    grouped = entries_by_journal(entries)
    capture_amount = refund_amount = 0
    details = []
    for journal in journals:
        rows = sorted(grouped[journal["id"]], key=lambda r: r["side"], reverse=True)
        amount = sum(row["amount_cents"] for row in rows if row["side"] == "debit")
        if journal["kind"] == "capture":
            capture_amount += amount
        else:
            refund_amount += amount
        details.append({"journal_id": journal["id"], "kind": journal["kind"],
                        "refund_id": journal["refund_id"], "posted_cents": amount,
                        "entries": [{k: row[k] for k in ("account_id", "side", "amount_cents")} for row in rows]})
    captured = payment["amount_cents"] if payment["status"] == "captured" else 0
    return {
        "payment_id": payment["id"], "captured_cents": captured,
        "refunded_cents": payment["refunded_cents"], "recorded_refunds_cents": sum(r["amount_cents"] for r in refunds),
        "ledger_capture_cents": capture_amount, "ledger_refund_cents": refund_amount,
        "ledger_net_cents": capture_amount - refund_amount, "journals": details,
    }
