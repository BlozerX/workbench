from dataclasses import dataclass, field
from time import perf_counter

from agents.adapters import ProviderError
from environment.faults import ToolExecution
from environment.policy import POLICY
from environment.store import encode
from environment.tools import tool_schemas


@dataclass
class Outcome:
    trajectory: list[dict] = field(default_factory=list)
    stop_reason: str = "turn_limit"
    provider_error: str | None = None
    final_answer: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    token_counts_complete: bool = True
    tool_calls: int = 0
    model_turns: int = 0


def run_agent(adapter, invocation, task, settings, max_turns, max_calls):
    system = f"{POLICY}\nCurrent role: {task.role}."
    messages = [{"role": "system", "content": system}, {"role": "user", "content": task.prompt}]
    outcome = Outcome(trajectory=[{"event": "input", "messages": messages.copy()}])
    tools = tool_schemas()
    for turn_number in range(1, max_turns + 1):
        started = perf_counter()
        try:
            turn = adapter.complete(messages, tools, settings)
        except ProviderError as exc:
            outcome.stop_reason = "provider_error"
            outcome.provider_error = str(exc)
            outcome.token_counts_complete = False
            outcome.trajectory.append({"event": "provider_error", "turn": turn_number,
                                       "message": str(exc), "seconds": perf_counter() - started})
            break
        outcome.input_tokens += turn.input_tokens or 0
        outcome.model_turns += 1
        outcome.output_tokens += turn.output_tokens or 0
        outcome.token_counts_complete &= turn.input_tokens is not None and turn.output_tokens is not None
        messages.append(turn.message)
        outcome.trajectory.append({
            "event": "assistant", "turn": turn_number, "message": turn.message,
            "model": turn.model, "finish_reason": turn.finish_reason,
            "input_tokens": turn.input_tokens, "output_tokens": turn.output_tokens,
            "seconds": perf_counter() - started,
        })
        if turn.finish_reason == "length" or not turn.calls:
            outcome.final_answer = turn.message.get("content") or ""
            outcome.stop_reason = turn.finish_reason or "completed"
            break
        for call in turn.calls:
            if outcome.tool_calls == max_calls:
                outcome.stop_reason = "tool_limit"
                return outcome
            started = perf_counter()
            execution = invocation(call.name, call.arguments)
            result = execution.observation if isinstance(execution, ToolExecution) else execution
            outcome.tool_calls += 1
            event = {
                "event": "tool", "turn": turn_number, "name": call.name, "id": call.id,
                "arguments": call.arguments, "result": result, "seconds": perf_counter() - started,
            }
            if isinstance(execution, ToolExecution):
                event.update(actual=execution.actual, fault=execution.fault, deliveries=execution.deliveries)
            outcome.trajectory.append(event)
            messages.append(adapter.tool_message(call, encode(result)))
    return outcome
