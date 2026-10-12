from concurrent.futures import ThreadPoolExecutor, TimeoutError
from threading import Barrier, Event

import pytest

from environment.store import connect


def refund(session, key, amount, payment="PAY-1006-O"):
    return session.invoke("issue_refund", {"payment_id": payment, "reason": "return_received",
                                         "amount_cents": amount, "idempotency_key": key})


def simultaneous(*calls):
    barrier = Barrier(len(calls))

    def invoke(call):
        barrier.wait(5)
        return call()

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        futures = [pool.submit(invoke, call) for call in calls]
        return [future.result(timeout=10) for future in futures]


def test_conflicting_concurrent_partial_refunds_never_overdraw(case):
    _, session, _ = case("006")
    first, second = simultaneous(lambda: refund(session, "one", 4000), lambda: refund(session, "two", 4000))
    assert sorted(result["ok"] for result in (first, second)) == [False, True]
    with connect(session.database) as db:
        totals = db.execute("SELECT refunded_cents FROM payments WHERE id = 'PAY-1006-O'").fetchone()
    assert totals["refunded_cents"] == 4000


def test_a_locked_payment_does_not_block_an_unrelated_refund(case):
    _, session, _ = case("006")
    ready = Event()

    def waiting_request():
        ready.set()
        return refund(session, "blocked", 1000)

    with ThreadPoolExecutor(max_workers=2) as pool, connect(session.database) as db:
        with db.transaction():
            db.execute("SELECT id FROM payments WHERE id = 'PAY-1006-O' FOR NO KEY UPDATE")
            blocked = pool.submit(waiting_request)
            assert ready.wait(3)
            unrelated = pool.submit(refund, session, "independent", 1000, "PAY-1010-O")
            assert unrelated.result(timeout=5)["ok"]
            with pytest.raises(TimeoutError):
                blocked.result(timeout=0.15)
        assert blocked.result(timeout=5)["ok"]


def test_competing_reservations_cannot_overallocate(case):
    def prepare(fixture):
        stock = next(row for row in fixture["inventory"] if row["sku"] == "MUG-GREEN")
        stock.update(on_hand=4, counted=4)

    _, session, _ = case("007", prepare)
    results = simultaneous(
        lambda: session.invoke("swap_order_sku", {"order_id": 1007, "target_sku": "MUG-GREEN"}),
        lambda: session.invoke("swap_order_sku", {"order_id": 1009, "target_sku": "MUG-GREEN"}),
    )
    assert sorted(result["ok"] for result in results) == [False, True]
    moved = 2 if results[0]["ok"] else 1
    blue = session.invoke("get_inventory", {"sku": "MUG-BLUE"})["data"]
    green = session.invoke("get_inventory", {"sku": "MUG-GREEN"})["data"]
    assert (blue["reserved"], green["reserved"]) == (3 - moved, 2 + moved)


def test_opposite_concurrent_sku_swaps_use_a_consistent_lock_order(case):
    def prepare(fixture):
        order = next(row for row in fixture["orders"] if row["id"] == 1009)
        order["sku"] = "MUG-GREEN"

    _, session, _ = case("007", prepare)
    results = simultaneous(
        lambda: session.invoke("swap_order_sku", {"order_id": 1007, "target_sku": "MUG-GREEN"}),
        lambda: session.invoke("swap_order_sku", {"order_id": 1009, "target_sku": "MUG-BLUE"}),
    )
    assert all(result["ok"] for result in results)
    for sku, expected in (("MUG-BLUE", 2), ("MUG-GREEN", 3)):
        assert session.invoke("get_inventory", {"sku": sku})["data"]["reserved"] == expected
