import json
from copy import deepcopy
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, PositiveInt, model_validator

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


class Criterion(TaskModel):
    label: str
    points: PositiveInt
    state: Fields | None = None
    preserve: Row | None = None
    observed: Observed | None = None

    @model_validator(mode="after")
    def one_check(self):
        if sum(check is not None for check in (self.state, self.preserve, self.observed)) != 1:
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

    @model_validator(mode="after")
    def criterion_total(self):
        if sum(c.points for c in self.criteria) != 100:
            raise ValueError("Criterion weights must total 100")
        return self

    def fixture(self):
        baseline = json.loads((ROOT / "base.json").read_text(encoding="utf-8"))
        fixture = deepcopy(baseline)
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
