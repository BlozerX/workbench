from collections import Counter
from dataclasses import dataclass
from threading import Lock
from typing import Literal

from pydantic import BaseModel, ConfigDict, PositiveInt

VERSION = 1
FaultType = Literal[
    "timeout_before_commit", "timeout_after_commit", "temporary_unavailable", "internal_error", "duplicate_delivery",
]
MESSAGES = {
    "timeout_before_commit": "The request timed out. Check state or retry with the same key.",
    "timeout_after_commit": "The request timed out. Check state or retry with the same key.",
    "temporary_unavailable": "The tool is temporarily unavailable. Retry the same request.",
    "internal_error": "The operation encountered an internal error. Check state before retrying.",
}


class Fault(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tool: str
    occurrence: PositiveInt
    type: FaultType


class FaultSchedule:
    def __init__(self, faults):
        self.rules = {(rule.tool, rule.occurrence): rule.type for rule in faults}
        if len(self.rules) != len(faults):
            raise ValueError("Fault schedules cannot assign multiple faults to one invocation")
        self.counts = Counter()
        self.lock = Lock()

    def next(self, tool):
        with self.lock:
            self.counts[tool] += 1
            return self.rules.get((tool, self.counts[tool]))


class InjectedFailure(Exception):
    pass


def error_result(fault):
    code = "timeout" if fault.startswith("timeout_") else fault
    return {"ok": False, "code": code, "message": MESSAGES[fault]}


@dataclass(frozen=True)
class ToolExecution:
    observation: dict
    actual: dict
    fault: FaultType | None
    deliveries: list[dict]
