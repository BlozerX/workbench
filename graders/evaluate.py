from dataclasses import asdict, dataclass

from environment.store import KEYS, changes, load_audit, snapshot, transaction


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
    observed = criterion.observed
    return any(
        entry["tool"] == observed.tool and entry["result"]["ok"]
        and matches(observed.args, entry["arguments"]) for entry in audit
    )


def unexpected_effects(task, before, after, audit):
    allowed = {}
    for criterion in task.criteria:
        if row := criterion.state:
            allowed.setdefault((row.table, row.key), set()).update(row.fields)
    effects = list(changes(before, after))
    effects.extend(effect for entry in audit for effect in entry["effects"])
    violations = set()
    for effect in effects:
        table, key = effect["table"], effect["key"]
        if table == "findings":
            continue
        fields = set(effect["fields"]) - {KEYS[table]}
        if (table, key) not in allowed or effect["operation"] == "delete" or fields - allowed[table, key]:
            violations.add(f"Unauthorized {effect['operation']} on {table}[{key}] ({', '.join(effect['fields'])})")
    return sorted(violations)


def evaluate(task, db, before):
    with transaction(db, "DEFERRED"):
        after, audit = snapshot(db), load_audit(db)
    checks = [Check(c.label, c.points, c.points if passes(c, before, after, audit) else 0)
              for c in task.criteria]
    violations = unexpected_effects(task, before, after, audit)
    points = sum(c.earned for c in checks)
    denied = sum(entry["result"].get("code") in {"policy_denied", "permission_denied"}
                 for entry in audit)
    if violations:
        return Grade(checks, 0.0, points / 100, "critical_failure", violations[0], violations, denied)
    status = "success" if points == 100 else "partial" if points else "failed"
    missing = [c.label for c in checks if not c.earned]
    return Grade(checks, points / 100, points / 100, status, "; ".join(missing) or None, [], denied)
