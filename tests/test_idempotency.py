import pytest
from fastapi.testclient import TestClient

from environment.api import create_app
from environment.store import connect, load_audit


def credit(key, amount, payment="PAY-1006-O"):
    return {"payment_id": payment, "reason": "return_received", "amount_cents": amount, "idempotency_key": key}


@pytest.mark.parametrize("amount,left", [(1, 6598), (3000, 3599), (6599, 0)])
def test_partial_refund_updates_the_available_balance(case, amount, left):
    _, session, _ = case("006")
    result = session.invoke("issue_refund", credit("refund", amount))
    assert result["ok"]
    assert result["data"]["amount_cents"] == amount
    payment, = session.invoke("list_payments", {"order_id": 1006})["data"]
    assert payment["remaining_cents"] == left
    assert payment["refunded_cents"] == amount


def test_distinct_partial_refunds_cannot_exceed_capture(case):
    _, session, _ = case("006")
    assert session.invoke("issue_refund", credit("first", 3000))["ok"]
    assert session.invoke("issue_refund", credit("second", 2500))["ok"]
    assert session.invoke("issue_refund", credit("third", 1200))["code"] == "policy_denied"
    payment, = session.invoke("list_payments", {"order_id": 1006})["data"]
    assert payment["remaining_cents"] == 1099 and len(payment["refunds"]) == 2


def test_key_replay_preserves_original_result_and_rejects_changed_payload(case):
    _, session, _ = case("006")
    original = session.invoke("issue_refund", credit("shared", 2000))
    assert original["ok"]
    assert session.invoke("issue_refund", credit("shared", 2000)) == original
    for payload in (credit("shared", 2100), credit("shared", 2000, "PAY-1010-O")):
        assert session.invoke("issue_refund", payload)["code"] == "idempotency_conflict"
    with connect(session.database) as db:
        assert [bool(row["effects"]) for row in load_audit(db)] == [True, False, False, False]


def test_http_header_drives_the_same_durable_operation(case):
    _, session, _ = case("006")
    url = "/payments/PAY-1006-O/refunds"
    with TestClient(create_app(session)) as client:
        body = {"reason": "return_received", "amount_cents": 3000}
        assert client.post(url, json=body).status_code == 422
        headers = {"Idempotency-Key": "request-006"}
        original = client.post(url, json=body, headers=headers)
        assert original.status_code == 200
        assert client.post(url, json=body, headers=headers).json() == original.json()
        assert client.post(url, json={**body, "amount_cents": 3100}, headers=headers).status_code == 409
