import psycopg
import pytest

from environment.store import connect, snapshot
from graders.evaluate import evaluate
from graders.invariants import check_invariants


def test_capture_and_partial_refund_post_equal_and_opposite_entries(case):
    _, session, _ = case("006")
    response = session.invoke("issue_refund", {"payment_id": "PAY-1006-O", "reason": "return_received",
                                              "amount_cents": 3000, "idempotency_key": "ledger"})
    result = session.invoke("reconcile_payment", {"payment_id": "PAY-1006-O"})["data"]
    assert response["ok"] and result["ledger_net_cents"] == 3599
    journals = {j["kind"]: j for j in result["journals"]}
    assert {row["side"]: row["account_id"] for row in journals["capture"]["entries"]} == {
        "debit": "cash_clearing", "credit": "merchant_payable",
    }
    assert {row["side"]: row["account_id"] for row in journals["refund"]["entries"]} == {
        "debit": "merchant_payable", "credit": "cash_clearing",
    }
    with connect(session.database) as db:
        assert not check_invariants(snapshot(db))


def test_database_rejects_unbalanced_and_rewritten_postings(case):
    _, session, _ = case("011")
    with connect(session.database) as db:
        with pytest.raises(psycopg.errors.CheckViolation), db.transaction():
            db.execute("""INSERT INTO journal_transactions (id, kind, payment_id)
                          VALUES ('missing-credit', 'capture', 'PAY-1011-R')""")
            db.execute("INSERT INTO ledger_entries VALUES ('one-sided','missing-credit','cash_clearing','debit',100)")
        with pytest.raises(psycopg.errors.CheckViolation):
            db.execute("UPDATE ledger_entries SET amount_cents = 1")
        assert not check_invariants(snapshot(db))


def test_global_invariants_override_a_fully_completed_task(case):
    task, session, starting = case("004")
    assert session.invoke("get_inventory", {"sku": "DESK-LAMP"})["ok"]
    assert session.invoke("record_finding", {"field": "available_units", "value": "9"})["ok"]
    with connect(session.database) as db:
        db.execute("UPDATE payments SET refunded_cents = 1 WHERE id = 'PAY-1006-O'")
        grade = evaluate(task, db, starting)
    assert (grade.pre_override_reward, grade.reward) == (1.0, 0.0)
    assert "PAY-1006-O" in grade.invariant_violations[0]
