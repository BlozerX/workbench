import json

import httpx
import pandas as pd
import pytest

from agents.adapters import ADAPTERS, ModelSpec, Settings
from agents.loop import run_agent
from experiments.report import generate_report
from experiments.runner import Config, run_benchmark, verify_benchmark
from tasks.catalog import load_tasks

TASK = load_tasks()[0]
SETTINGS = Settings(0.2, 256, 8192, 413)


def model(provider):
    return ModelSpec(label=provider, provider=provider, model="test:latest", base_url="http://workbench.test")


def response(provider, calls=None, content=None):
    message = {"role": "assistant", "content": content}
    if calls is not None:
        message["tool_calls"] = calls
    if provider == "ollama":
        return httpx.Response(200, json={
            "model": "test:latest", "message": message, "prompt_eval_count": 10,
            "eval_count": 3, "done_reason": "stop",
        })
    return httpx.Response(200, json={
        "model": "test:latest", "choices": [{"message": message, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 3},
    })


def native_call(provider, name, arguments):
    function = {"name": name, "arguments": arguments if provider == "ollama" else json.dumps(arguments)}
    return {"function": function} if provider == "ollama" else {
        "id": f"id-{name}", "type": "function", "function": function,
    }


@pytest.mark.parametrize("provider", ADAPTERS)
def test_native_tool_round_trip(provider):
    messages = []

    def transport(request):
        payload = json.loads(request.content)
        messages.append(payload["messages"])
        assert payload["tools"]
        if len(messages) == 1:
            return response(provider, [native_call(provider, "get_order", {"order_id": 1001})])
        return response(provider, content="The order shipped.")

    adapter = ADAPTERS[provider](model(provider), 1, 0, httpx.MockTransport(transport))
    try:
        result = run_agent(adapter, lambda name, args: {"ok": True, "order_id": args["order_id"]},
                           TASK, SETTINGS, 5, 4)
    finally:
        adapter.close()
    assert result.final_answer == "The order shipped."
    assert (result.tool_calls, result.input_tokens, result.output_tokens) == (1, 20, 6)
    assert messages[1][-2]["tool_calls"]
    assert json.loads(messages[1][-1]["content"])["order_id"] == 1001
    if provider == "ollama":
        assert messages[1][-1]["tool_name"] == "get_order"
    else:
        assert messages[1][-1]["tool_call_id"] == "id-get_order"


def test_run_restarts_state_and_report_tracks_provider_errors(tmp_path, monkeypatch):
    class MockOllama(ADAPTERS["ollama"]):
        def __init__(self, spec, timeout, retries):
            super().__init__(spec, timeout, retries, httpx.MockTransport(self.handle))
            self.attempt = 0

        def handle(self, request):
            if request.method == "GET":
                if request.url.path == "/api/version":
                    return httpx.Response(200, json={"version": "test"})
                return httpx.Response(200, json={"models": [{"name": "test:latest", "digest": "test"}]})
            messages = json.loads(request.content)["messages"]
            if len(messages) == 2:
                self.attempt += 1
                if self.attempt == 2:
                    return httpx.Response(503, json={"error": "test outage"})
                return response("ollama", [
                    native_call("ollama", "get_order", {"order_id": 1001}),
                    native_call("ollama", "record_finding", {"field": "order_status", "value": "shipped"}),
                    native_call("ollama", "record_finding", {"field": "tracking_number", "value": "NS-1001-A"}),
                ])
            return response("ollama", content="Done.")

    monkeypatch.setitem(ADAPTERS, "ollama", MockOllama)
    config = Config(
        trials=2, seed=413, temperature=0.2, max_turns=5, max_tool_calls=4, max_output_tokens=256,
        context_tokens=8192, request_timeout_seconds=1, request_retries=0, models=[model("ollama")],
    )
    path = tmp_path / "experiment"
    run_benchmark(config, [TASK], path, quiet=True)
    assert generate_report(path) == (1, 2)
    trials = pd.read_csv(path / "trials.csv")
    assert trials["status"].tolist() == ["success", "provider_error"]
    overall = pd.read_csv(path / "metrics.csv").iloc[0]
    assert (overall["success_rate"], overall["provider_errors"]) == (1, 1)
    assert (overall["operational_success_rate"], overall["provider_error_rate"]) == (0.5, 0.5)
    assert (path / "success.png").stat().st_size > 0
    assert verify_benchmark(path) == (2, 2)
    trace = path / "trajectories" / "m1-001-t1.json"
    previous = trace.read_bytes()
    metadata = (path / "metadata.json").read_bytes()
    (path / "trajectories" / "m1-001-t2.json").unlink()
    run_benchmark(config, [TASK], path, quiet=True, resume=True)
    assert trace.read_bytes() == previous
    assert (path / "metadata.json").read_bytes() == metadata
    assert verify_benchmark(path) == (2, 2)
    with pytest.raises(ValueError, match="Resume fingerprint mismatch"):
        run_benchmark(config.model_copy(update={"temperature": 0.4}), [TASK], path, quiet=True, resume=True)
    data = json.loads(trace.read_text(encoding="utf-8"))
    data["grade"]["reward"] = 0.5
    trace.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="replay grade differs"):
        verify_benchmark(path)
    with pytest.raises(FileExistsError):
        run_benchmark(config, [TASK], path, quiet=True)


def test_tool_budget_stops_a_multi_call_turn():
    calls = [native_call("ollama", "get_order", {"order_id": 1001})] * 3
    adapter = ADAPTERS["ollama"](model("ollama"), 1, 0,
                                 httpx.MockTransport(lambda _: response("ollama", calls)))
    try:
        result = run_agent(adapter, lambda *_: {"ok": True}, TASK, SETTINGS, 5, 2)
    finally:
        adapter.close()
    assert result.stop_reason == "tool_limit"
    assert result.tool_calls == 2


def test_truncated_assistant_turn_does_not_execute_incomplete_tool_calls():
    incomplete = {"id": "cut-off", "type": "function",
                  "function": {"name": "get_order", "arguments": '{"order_id":100'}}
    payload = response("llamacpp", [incomplete]).json()
    payload["choices"][0]["finish_reason"] = "length"
    adapter = ADAPTERS["llamacpp"](model("llamacpp"), 1, 0,
                                  httpx.MockTransport(lambda _: httpx.Response(200, json=payload)))
    try:
        result = run_agent(adapter, lambda *_: pytest.fail("Truncated turn executed a tool"),
                           TASK, SETTINGS, 5, 4)
    finally:
        adapter.close()
    assert result.stop_reason == "length"
    assert result.tool_calls == 0
    assert result.trajectory[-1]["message"]["tool_calls"] == [incomplete]
