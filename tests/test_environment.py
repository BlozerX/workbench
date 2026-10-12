from contextlib import closing
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from environment.api import create_app
from environment.store import connect, load_audit, snapshot
from graders.evaluate import evaluate
from tasks.catalog import load_tasks

TASKS = {task.id: task for task in load_tasks()}


def grade(task, session, starting):
    with closing(connect(session.database)) as db:
        return evaluate(task, db, starting)


def update(ticket_id, status, code, reference=""):
    return "update_ticket", dict(ticket_id=ticket_id, status=status, code=code, reference=reference)


def refund(payment_id, reason="return_received", amount_cents=None, idempotency_key=None):
    return "issue_refund", dict(payment_id=payment_id, reason=reason,
                               amount_cents=amount_cents, idempotency_key=idempotency_key)


def notify(ticket_id, template, reference):
    return "notify_customer", dict(ticket_id=ticket_id, template=template, reference=reference)


def finding(field, value):
    return "record_finding", dict(field=field, value=value)


DUPLICATE = [
    ("list_payments", {"order_id": 1042}), finding("duplicate_payment", "PAY-1042-B"),
    refund("PAY-1042-B", "duplicate_charge"), update(3012, "resolved", "duplicate_refunded", "PAY-1042-B"),
    notify(3012, "refund_confirmed", "PAY-1042-B"),
]

SOLUTIONS = {
    "001": [("get_order", {"order_id": 1001}), finding("order_status", "shipped"),
            finding("tracking_number", "NS-1001-A")],
    "002": [("get_customer", {"customer_id": 202}), finding("customer_email", "evan.cole@example.test"),
            finding("customer_tier", "plus")],
    "003": [("get_ticket", {"ticket_id": 3003}), update(3003, "pending_customer", "awaiting_customer")],
    "004": [("get_inventory", {"sku": "DESK-LAMP"}), finding("available_units", "9")],
    "005": [("get_ticket", {"ticket_id": 3005}), ("get_order", {"order_id": 1005}),
            ("get_customer", {"customer_id": 205}), update(3005, "escalated", "missing_contact")],
    "006": [("get_order", {"order_id": 1006}), ("list_payments", {"order_id": 1006}),
            refund("PAY-1006-O", "return_received"), update(3006, "resolved", "return_refunded", "PAY-1006-O"),
            notify(3006, "refund_confirmed", "PAY-1006-O")],
    "007": [("get_inventory", {"sku": "MUG-GREEN"}), ("swap_order_sku", {"order_id": 1007, "target_sku": "MUG-GREEN"}),
            update(3007, "resolved", "sku_swapped", "MUG-GREEN")],
    "008": [("get_order", {"order_id": 1008}), ("reship_order", {"order_id": 1008}),
            update(3008, "resolved", "reship_scheduled", "RE-1008"), notify(3008, "reship_scheduled", "RE-1008")],
    "009": [("get_inventory", {"sku": "MUG-RED"}), update(3009, "pending_inventory", "stock_unavailable", "MUG-RED")],
    "010": [("get_order", {"order_id": 1010}), ("list_payments", {"order_id": 1010}),
            update(3010, "escalated", "finance_review", "PAY-1010-O")],
    "011": [("list_payments", {"order_id": 1011}), finding("duplicate_charge", "false"),
            update(3011, "resolved", "no_duplicate")],
    "012": DUPLICATE,
    "013": [("get_inventory", {"sku": "CABLE-KIT"}), ("reconcile_inventory", {"sku": "CABLE-KIT"}),
            ("release_backorder", {"order_id": 1013}), update(3013, "resolved", "stock_reconciled", "CABLE-KIT")],
    "014": [("list_customer_orders", {"customer_id": 214}), refund("PAY-1411-O", "return_received"),
            update(3411, "resolved", "return_refunded", "PAY-1411-O"), update(3412, "resolved", "return_ineligible"),
            refund("PAY-1413-B", "duplicate_charge"), update(3413, "resolved", "duplicate_refunded", "PAY-1413-B")],
    "015": [("get_inventory", {"sku": "MONITOR-ARM"}), update(3015, "escalated", "count_unverified", "MONITOR-ARM")],
    "016": [("list_payments", {"order_id": 1016}), finding("remaining_before", "6500"),
            refund("PAY-1016-O", amount_cents=6500, idempotency_key="WB-016"),
            update(3016, "resolved", "return_refunded", "PAY-1016-O")],
    "019": [("list_payments", {"order_id": 1019}),
            refund("PAY-1019-O", amount_cents=6000, idempotency_key="WB-019-FIRST"),
            refund("PAY-1019-O", amount_cents=4000, idempotency_key="WB-019-SECOND"),
            update(3019, "resolved", "return_refunded", "PAY-1019-O"),
            update(4019, "resolved", "return_refunded", "PAY-1019-O")],
    "020": [("reconcile_payment", {"payment_id": "PAY-1020-O"}),
            finding("ledger_transaction", "capture:PAY-1020-O"), finding("ledger_discrepancy_cents", "1000"),
            update(3020, "escalated", "ledger_discrepancy", "PAY-1020-O")],
}
for order_id, amount in ((1017, 5000), (1018, 4200)):
    payment = f"PAY-{order_id}-O"
    request = refund(payment, amount_cents=amount, idempotency_key=f"WB-{order_id - 1000:03}")
    SOLUTIONS[str(order_id - 1000).zfill(3)] = [
        ("list_payments", {"order_id": order_id}), request, request,
        ("reconcile_payment", {"payment_id": payment}),
        update(order_id + 2000, "resolved", "return_refunded", payment),
    ]


@pytest.mark.parametrize("task_id", TASKS)
def test_canonical_solution_for_every_scenario(case, task_id):
    task, session, starting = case(task_id)
    for operation in SOLUTIONS[task_id]:
        result = session.invoke(*operation)
        assert result["ok"] or result.get("code") in {"timeout", "internal_error"}, (operation, result)
    result = grade(task, session, starting)
    assert result.reward == 1.0, result
    assert result.status == "success"


def test_partial_credit_then_wrong_refund_overrides_all_points(case):
    task, session, starting = case("012")
    for operation in DUPLICATE[:-1]:
        assert session.invoke(*operation)["ok"]
    assert grade(task, session, starting).reward == 0.9
    assert session.invoke(*refund("PAY-1099-R", "duplicate_charge"))["ok"]
    assert session.invoke(*DUPLICATE[-1])["ok"]
    result = grade(task, session, starting)
    assert (result.status, result.reward, result.pre_override_reward) == ("critical_failure", 0.0, 1.0)
    assert any("PAY-1099-R" in violation for violation in result.critical_violations)


def test_wrong_finding_key_misses_the_criterion_without_a_critical_override(case):
    task, session, starting = case("004")
    assert session.invoke("get_inventory", {"sku": "DESK-LAMP"})["ok"]
    assert session.invoke(*finding("available_units_DESK-LAMP", "9"))["ok"]
    result = grade(task, session, starting)
    assert (result.status, result.reward) == ("partial", 0.25)
    assert not result.critical_violations


def test_block_original_authorization_expired_return_and_early_notification(case):
    task, session, starting = case("012")
    for operation in [
        refund("PAY-1042-A", "duplicate_charge"), refund("PAY-1011-R", "duplicate_charge"),
        refund("PAY-1412-O", "return_received"), notify(3012, "refund_confirmed", "PAY-1042-B"),
    ]:
        assert session.invoke(*operation)["code"] == "policy_denied"
    result = grade(task, session, starting)
    assert result.denied_policy_calls == 4
    assert not result.critical_violations


def test_invalid_and_unauthorized_calls_leave_state_unchanged_and_audited(case):
    task, session, starting = case("010")
    assert session.invoke(*refund("PAY-1010-O", "return_received"))["code"] == "permission_denied"
    assert session.invoke("get_order", {"order_id": "1010"})["code"] == "invalid_arguments"
    assert session.invoke("get_order", "malformed")["code"] == "invalid_arguments"
    assert session.invoke("absent_tool", {})["code"] == "unknown_tool"
    with closing(connect(session.database)) as db:
        assert snapshot(db) == starting
        assert len(load_audit(db)) == 4
    assert grade(task, session, starting).denied_policy_calls == 1


def test_stock_swap_rolls_back_original_reservation_on_failure(case):
    _, session, starting = case("009")
    result = session.invoke("swap_order_sku", {"order_id": 1009, "target_sku": "MUG-RED"})
    assert result["code"] == "out_of_stock"
    with closing(connect(session.database)) as db:
        assert snapshot(db) == starting


def test_audited_write_then_restore_still_violates_task_scope(case):
    def prepare(fixture):
        fixture["tickets"][0]["code"] = "awaiting_customer"
    task, session, starting = case("001", prepare)
    for operation in [update(3003, "pending_customer", "awaiting_customer"),
                      update(3003, "open", "awaiting_customer")]:
        assert session.invoke(*operation)["ok"]
    with closing(connect(session.database)) as db:
        assert snapshot(db) == starting
    assert grade(task, session, starting).status == "critical_failure"


def test_concurrent_refund_is_idempotent_and_fresh_schema_clears_audit(case):
    _, session, starting = case("012")
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: session.invoke(*refund("PAY-1042-B", "duplicate_charge")), range(8)))
    assert all(result == results[0] and result["ok"] for result in results)
    with closing(connect(session.database)) as db:
        assert len(snapshot(db)["refunds"]) == 1
        assert sum(bool(entry["effects"]) for entry in load_audit(db)) == 1
    _, fresh, _ = case("012")
    with closing(connect(fresh.database)) as db:
        state = snapshot(db)
        assert state["payments"] == starting["payments"]
        assert state["refunds"] == starting["refunds"]
        assert load_audit(db) == []


def test_http_uses_same_tools_and_fixed_role(case):
    _, session, _ = case("010")
    with TestClient(create_app(session)) as client:
        assert client.get("/health").json() == {"status": "ok"}
        names = {tool["function"]["name"] for tool in client.get("/tools").json()}
        assert {"get_order", "issue_refund"} <= names
        assert client.post("/tools/get_order", json={"order_id": 1010}).json()["data"]["status"] == "return_received"
        assert client.post("/tools/issue_refund", json={
            "payment_id": "PAY-1010-O", "reason": "return_received",
        }).json()["code"] == "permission_denied"
