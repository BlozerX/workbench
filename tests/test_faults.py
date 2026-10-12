import pytest

from environment.faults import Fault
from environment.store import connect, load_audit, snapshot
from experiments.runner import replay_grade
from graders.evaluate import evaluate


@pytest.mark.parametrize("fault,code", [
    ("timeout_before_commit", "timeout"),
    ("temporary_unavailable", "temporary_unavailable"),
    ("internal_error", "internal_error"),
])
def test_precommit_failures_roll_back_every_financial_write(case, fault, code):
    _, session, starting = case("006", faults=[Fault(tool="issue_refund", occurrence=1, type=fault)])
    args = {"payment_id": "PAY-1006-O", "reason": "return_received", "amount_cents": 3000, "idempotency_key": "retry"}
    error = session.invoke_detailed("issue_refund", args)
    assert error.observation["code"] == code and not error.actual["ok"]
    with connect(session.database) as db:
        assert snapshot(db) == starting
        assert load_audit(db)[0]["effects"] == []
    assert session.invoke("issue_refund", args)["ok"]


@pytest.mark.parametrize("task_id,amount,key,code", [
    ("017", 5000, "WB-017", "timeout"),
    ("018", 4200, "WB-018", "internal_error"),
    ("019", 6000, "WB-019-FIRST", None),
])
def test_fault_schedule_replays_backend_results_agent_observations_and_effects(case, task_id, amount, key, code):
    task, session, starting = case(task_id)
    args = {"payment_id": f"PAY-10{task_id[1:]}-O", "reason": "return_received",
            "amount_cents": amount, "idempotency_key": key}
    trajectory = []
    for _ in range(2):
        result = session.invoke_detailed("issue_refund", args)
        trajectory.append({"event": "tool", "name": "issue_refund", "arguments": args, "result": result.observation,
                           "actual": result.actual, "fault": result.fault, "deliveries": result.deliveries})
    assert trajectory[0]["result"].get("code") == code
    assert trajectory[1]["actual"]["ok"]
    with connect(session.database) as db:
        assert len(snapshot(db)["refunds"]) == 1
        assert len(load_audit(db)) == (3 if task_id == "019" else 2)
        recorded = {"trajectory": trajectory, "grade": evaluate(task, db, starting).to_dict()}
    assert replay_grade(task, recorded, "fault-run") == recorded["grade"]
    trajectory[0]["actual"] = {"ok": False, "code": "tampered"}
    with pytest.raises(ValueError, match="replay did not match"):
        replay_grade(task, recorded, "fault-run")
