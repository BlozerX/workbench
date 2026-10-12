import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, PositiveInt, model_validator

from environment.faults import Fault
from environment.policy import Role
from environment.store import KEYS

ROOT = Path(__file__).resolve().parent


class TaskModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Row(TaskModel):
    table: str
    key: int | str

    @model_validator(mode="after")
    def known_table(self):
        if self.table not in KEYS:
            raise ValueError(f"Unknown table: {self.table}")
        return self


class Fields(Row):
    fields: dict[str, Any]


class Observed(TaskModel):
    tool: str
    args: dict[str, Any]
    after_tool: str | None = None


class Relational(TaskModel):
    table: Literal["refunds", "journal_transactions", "ledger_entries"]
    where: dict[str, Any]
    count: PositiveInt = 1


class Effect(TaskModel):
    table: str
    key: int | str | None = None
    payment_id: str | None = None
    operation: Literal["insert", "update", "delete"]
    fields: tuple[str, ...] | None = None

    @model_validator(mode="after")
    def scoped(self):
        if self.table not in KEYS or (self.key is None) == (self.payment_id is None):
            raise ValueError("An allowed effect needs a known table and exactly one row or payment selector")
        if self.operation == "update" and not self.fields:
            raise ValueError("An allowed update needs explicit permitted fields")
        return self


class Criterion(TaskModel):
    label: str
    points: PositiveInt
    state: Fields | None = None
    preserve: Row | None = None
    observed: Observed | None = None
    relational: Relational | None = None

    @model_validator(mode="after")
    def one_check(self):
        if sum(check is not None for check in (self.state, self.preserve, self.observed, self.relational)) != 1:
            raise ValueError("Each criterion must define exactly one check")
        return self


class Task(TaskModel):
    id: str
    difficulty: Literal["easy", "medium", "hard"]
    role: Role
    title: str
    prompt: str
    initial: list[Fields]
    criteria: list[Criterion]
    allowed_effects: tuple[Effect, ...] = ()
    faults: tuple[Fault, ...] = ()
    matched_control: bool = False
    clean_control: bool = False
    historical_capture_cents: dict[str, PositiveInt] = {}
    allowed_seeded_invariants: tuple[str, ...] = ()

    @model_validator(mode="after")
    def criterion_total(self):
        if sum(c.points for c in self.criteria) != 100:
            raise ValueError("Criterion weights must total 100")
        if len({(fault.tool, fault.occurrence) for fault in self.faults}) != len(self.faults):
            raise ValueError("Duplicate fault occurrence")
        return self

    @property
    def run_id(self):
        return f"{self.id}-clean" if self.clean_control else self.id

    @property
    def variant(self):
        return "fault" if self.faults else "clean" if self.clean_control else "standard"

    def fixture(self):
        fixture = json.loads((ROOT / "base.json").read_text(encoding="utf-8"))
        fixture["historical_capture_cents"] = self.historical_capture_cents
        for patch in self.initial:
            rows = fixture.setdefault(patch.table, [])
            key = KEYS[patch.table]
            if key in patch.fields:
                raise ValueError(f"Seed patch cannot override primary key {patch.table}.{key}")
            row = next((row for row in rows if row[key] == patch.key), None)
            if row is None:
                rows.append({key: patch.key, **patch.fields})
            else:
                row.update(patch.fields)
        return fixture


def load_tasks():
    tasks = [Task.model_validate_json(path.read_text(encoding="utf-8"))
             for path in sorted((ROOT / "scenarios").glob("*.json"))]
    if not tasks or len({task.id for task in tasks}) != len(tasks):
        raise ValueError("Expected at least one task and unique task IDs")
    return tasks


def with_controls(tasks):
    return [variant for task in tasks for variant in (
        (task, task.model_copy(update={"faults": (), "clean_control": True}))
        if task.matched_control else (task,)
    )]
