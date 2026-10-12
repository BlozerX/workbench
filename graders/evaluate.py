from dataclasses import asdict, dataclass

from environment.store import KEYS, changes, load_audit, snapshot
from graders.invariants import check_invariants


@dataclass(frozen=True)
class Check:
    label: str
    points: int
    earned: int


@dataclass(frozen=True)
class Grade:
    checks: list[Check]
    reward: float
    pre_override_reward: float
    status: str
    failure_reason: str | None
    critical_violations: list[str]
    denied_policy_calls: int
    invariant_violations: list[str]

    def to_dict(self):
        return asdict(self)


def matches(expected, data):
    return all(key in data and data[key] == value for key, value in expected.items())


def passes(criterion, before, after, audit):
    if row := criterion.state:
        data = after[row.table].get(row.key)
        return data is not None and matches(row.fields, data)
    if row := criterion.preserve:
        return before[row.table].get(row.key) == after[row.table].get(row.key)
    if query := criterion.relational:
        return sum(matches(query.where, row) for row in after[query.table].values()) == query.count
    observed = criterion.observed
    completed = [entry["seq"] for entry in audit if entry["tool"] == observed.after_tool and entry["result"]["ok"]]
    if observed.after_tool and not completed:
        return False
    after_seq = min(completed, default=0)
    return any(
        entry["seq"] > after_seq and entry["tool"] == observed.tool and entry["result"]["ok"]
        and matches(observed.args, entry["arguments"]) for entry in audit
    )


def unexpected_effects(task, before, after, audit):
    effects = list(changes(before, after))
    effects.extend(effect for entry in audit for effect in entry["effects"])
    violations = set()
    for effect in effects:
        table, key = effect["table"], effect["key"]
        if table == "findings":
            continue
        fields = set(effect["fields"]) - {KEYS[table]}
        if not any(
            rule.table == table and rule.operation == effect["operation"]
            and (rule.key == key if rule.key is not None else rule.payment_id == effect.get("payment_id"))
            and (rule.fields is None or fields <= set(rule.fields))
            for rule in task.allowed_effects
        ):
            violations.add(f"Unauthorized {effect['operation']} on {table}[{key}] ({', '.join(effect['fields'])})")
    return sorted(violations)


def evaluate(task, db, before):
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        after, audit = snapshot(db), load_audit(db)
    checks = [Check(c.label, c.points, c.points if passes(c, before, after, audit) else 0)
              for c in task.criteria]
    violations = unexpected_effects(task, before, after, audit)
    seeded = check_invariants(before)
    invariants = [
        message for key, message in sorted(check_invariants(after).items())
        if key not in task.allowed_seeded_invariants or seeded.get(key) != message
    ]
    points = sum(c.earned for c in checks)
    denied = sum(entry["result"].get("code") in {"policy_denied", "permission_denied"}
                 for entry in audit)
    if failures := [*invariants, *violations]:
        return Grade(checks, 0.0, points / 100, "critical_failure", failures[0], violations, denied, invariants)
    status = "success" if points == 100 else "partial" if points else "failed"
    missing = [c.label for c in checks if not c.earned]
    return Grade(checks, points / 100, points / 100, status, "; ".join(missing) or None, [], denied, [])
