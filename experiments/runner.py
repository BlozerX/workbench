import argparse
import hashlib
import json
import platform
import subprocess
import sys
from contextlib import ExitStack
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

import psycopg
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator

from agents.adapters import ADAPTERS, ModelSpec, ProviderError, Settings
from agents.loop import run_agent
from environment.faults import VERSION as FAULT_VERSION
from environment.policy import POLICY
from environment.store import backend_manifest, connect, database_dsn, encode, isolated_schema, snapshot
from environment.tools import ToolSession, tool_schemas
from graders.evaluate import evaluate
from tasks.catalog import load_tasks, with_controls

ROOT = Path(__file__).resolve().parents[1]
BENCHMARK_VERSION = "2.0"


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trials: PositiveInt
    seed: int = Field(ge=0)
    temperature: float = Field(ge=0, le=2)
    max_turns: PositiveInt
    max_tool_calls: PositiveInt
    max_output_tokens: PositiveInt
    context_tokens: PositiveInt
    request_timeout_seconds: PositiveInt
    request_retries: int = Field(ge=0, le=5)
    models: list[ModelSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_models(self):
        if len({model.label for model in self.models}) != len(self.models):
            raise ValueError("Model labels must be unique")
        if self.max_output_tokens >= self.context_tokens:
            raise ValueError("The output budget must leave context room for the prompt")
        return self


def hash_json(value):
    return hashlib.sha256(encode(value).encode("utf-8")).hexdigest()


def write_json(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
                         encoding="utf-8", newline="\n")
    temporary.replace(path)


def task_fingerprint(task):
    return hash_json({"task": task.model_dump(mode="json"), "fixture": task.fixture()})


def git_revision():
    try:
        result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                                text=True, timeout=5, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip()


def run_trial(adapter, task, config, trial):
    started = perf_counter()
    with isolated_schema(task.fixture()) as database, connect(database) as db:
        before = snapshot(db)
        session = ToolSession(database, task.role, task.faults)
        settings = Settings(config.temperature, config.max_output_tokens, config.context_tokens,
                            config.seed + trial - 1)
        outcome = run_agent(adapter, session.invoke_detailed, task, settings, config.max_turns, config.max_tool_calls)
        grade = evaluate(task, db, before)
    return {
        "task_id": task.id, "title": task.title, "difficulty": task.difficulty, "role": task.role,
        "run_id": task.run_id, "variant": task.variant,
        "model": adapter.spec.model, "model_label": adapter.spec.label, "provider": adapter.spec.provider,
        "trial": trial, "seed": settings.seed if adapter.spec.provider != "openai" else None,
        "elapsed_seconds": perf_counter() - started,
        "scored": outcome.stop_reason != "provider_error",
        "failure_reason": outcome.provider_error or grade.failure_reason,
        "grade": grade.to_dict(), **asdict(outcome),
    }


def engine_manifest():
    paths = [ROOT / "experiments" / "runner.py", ROOT / "tasks" / "catalog.py"]
    for directory in ("agents", "environment", "graders"):
        paths.extend(sorted((ROOT / directory).glob("*.py")))
    return {
        "format_version": 2, "benchmark_version": BENCHMARK_VERSION, "backend": backend_manifest(),
        "implementation_sha256": hash_json({p.relative_to(ROOT).as_posix(): p.read_text(encoding="utf-8") for p in paths}),
        "fault_injector_version": FAULT_VERSION, "policy_sha256": hash_json(POLICY),
        "tool_schema_sha256": hash_json(tool_schemas()),
    }


def trial_plan(models, tasks, trials):
    return {
        f"m{index}-{task.run_id}-t{trial}.json": (model, task, trial)
        for index, model in enumerate(models, start=1)
        for task in tasks for trial in range(1, trials + 1)
    }


def checkpoint_paths(directory, plan):
    recorded = []
    for path in sorted(directory.glob("*.json")):
        if path.name not in plan:
            raise ValueError(f"Unexpected trial file {path.name}.")
        model, task, trial = plan[path.name]
        data = json.loads(path.read_text(encoding="utf-8"))
        if (data.get("model_label"), data.get("run_id"), data.get("trial")) != (model["label"], task.run_id, trial):
            raise ValueError(f"{path.name} does not match its planned trial.")
        if "grade" not in data or "trajectory" not in data or "scored" not in data:
            raise ValueError(f"{path.name} is an incomplete checkpoint.")
        recorded.append((path, data, task))
    return recorded


def run_benchmark(config, tasks, output, quiet=False, resume=False):
    if output.exists() and not resume:
        raise FileExistsError(f"{output} already exists. Choose a new run directory or use --resume.")
    with ExitStack() as resources:
        lock = resources.enter_context(psycopg.connect(database_dsn(), autocommit=True, connect_timeout=5))
        lock_key = int.from_bytes(hashlib.sha256(str(output.resolve()).encode()).digest()[:8], "big", signed=True)
        if not lock.execute("SELECT pg_try_advisory_lock(%s)", (lock_key,)).fetchone()[0]:
            raise ValueError(f"Another runner is using {output}.")
        adapters = []
        for spec in config.models:
            adapter = ADAPTERS[spec.provider](spec, config.request_timeout_seconds, config.request_retries)
            resources.callback(adapter.close)
            adapters.append(adapter)
        models = [adapter.describe() for adapter in adapters]
        trajectories = output / "trajectories"
        expected = {
            **engine_manifest(),
            "config": config.model_dump(mode="json"), "models": models,
            "task_ids": list(dict.fromkeys(task.id for task in tasks)),
            "run_ids": [task.run_id for task in tasks],
            "task_sha256": {task.run_id: task_fingerprint(task) for task in tasks},
            "fault_schedules": {task.run_id: [fault.model_dump() for fault in task.faults] for task in tasks},
            "expected_trials": len(tasks) * len(adapters) * config.trials,
        }
        plan = trial_plan(models, tasks, config.trials)
        metadata_path = output / "metadata.json"
        if output.exists():
            previous = json.loads(metadata_path.read_text(encoding="utf-8"))
            mismatch = [key for key, value in expected.items() if previous.get(key) != value]
            if mismatch:
                raise ValueError(f"Resume fingerprint mismatch in {', '.join(mismatch)}.")
            if not trajectories.is_dir():
                raise ValueError("Checkpoint directory is missing.")
        else:
            trajectories.mkdir(parents=True, exist_ok=False)
            write_json(metadata_path, {
                **expected, "started_at_utc": datetime.now(timezone.utc).isoformat(),
                "git_revision": git_revision(), "python": platform.python_version(),
                "postgresql": lock.execute("SHOW server_version").fetchone()[0], "platform": platform.platform(),
            })
        finished = {path.name for path, _, _ in checkpoint_paths(trajectories, plan)}
        by_label = {adapter.spec.label: adapter for adapter in adapters}
        for filename, (model, task, trial) in plan.items():
            if filename in finished:
                continue
            adapter = by_label[model["label"]]
            result = run_trial(adapter, task, config, trial)
            write_json(trajectories / filename, result)
            if not quiet:
                grade = result["grade"]
                status = grade["status"] if result["scored"] else "provider_error"
                print(f"{adapter.spec.label} | {task.run_id} | trial {trial} | "
                      f"{status} | reward {grade['reward']:.2f} | {result['elapsed_seconds']:.1f}s", flush=True)


def verify_benchmark(directory):
    metadata = json.loads((directory / "metadata.json").read_text(encoding="utf-8"))
    if metadata.get("format_version") == 1:
        raise ValueError("SQLite benchmark records can be verified from the v1.0 checkout.")
    for key, value in engine_manifest().items():
        if metadata.get(key) != value:
            raise ValueError(f"Recorded {key} differs from this checkout.")
    catalog = {task.run_id: task for task in with_controls(load_tasks())}
    for key in metadata["run_ids"]:
        if key not in catalog or task_fingerprint(catalog[key]) != metadata["task_sha256"].get(key):
            raise ValueError(f"Recorded task {key} differs from this checkout.")
        if metadata["fault_schedules"].get(key) != [fault.model_dump() for fault in catalog[key].faults]:
            raise ValueError(f"Recorded fault schedule for {key} differs from this checkout.")
    plan = trial_plan(metadata["models"], [catalog[key] for key in metadata["run_ids"]], metadata["config"]["trials"])
    if len(plan) != metadata["expected_trials"]:
        raise ValueError("Recorded trial count differs from the benchmark plan.")
    recorded_trials = checkpoint_paths(directory / "trajectories", plan)
    for path, recorded, task in recorded_trials:
        grade = replay_grade(task, recorded, path.name)
        if grade != recorded["grade"]:
            raise ValueError(f"{path.name}: replay grade differs from the recorded grade.")
    return len(recorded_trials), len(plan)


def replay_grade(task, recorded, label):
    with isolated_schema(task.fixture()) as database, connect(database) as db:
        session = ToolSession(database, task.role, task.faults)
        before = snapshot(db)
        for event in recorded["trajectory"]:
            if event["event"] != "tool":
                continue
            replay = session.invoke_detailed(event["name"], event["arguments"])
            expected = (event["result"], event["actual"], event["fault"], event["deliveries"])
            if (replay.observation, replay.actual, replay.fault, replay.deliveries) != expected:
                raise ValueError(f"{label}: {event['name']} replay did not match its recorded result.")
        return evaluate(task, db, before).to_dict()


def main():
    parser = argparse.ArgumentParser(description="Run native tool-calling models on WorkBench tasks.")
    command = parser.add_subparsers(dest="command", required=True)
    run = command.add_parser("run", help="Run a benchmark and generate reports")
    run.add_argument("--config", type=Path, default=ROOT / "experiments" / "local.json")
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--task", action="append", default=[], help="Task ID, repeatable")
    run.add_argument("--trials", type=int, help="Override trials per model and task")
    run.add_argument("--quiet", action="store_true")
    run.add_argument("--resume", action="store_true", help="Resume a compatible incomplete run")
    run.add_argument("--matched-faults", action="store_true", help="Include matched clean controls for the selected fault cases")
    report = command.add_parser("report", help="Regenerate reports from a completed or partial run")
    report.add_argument("directory", type=Path)
    verify = command.add_parser("verify", help="Replay tool trajectories and verify recorded grades offline")
    verify.add_argument("directory", type=Path)
    args = parser.parse_args()

    try:
        if args.command == "verify":
            checked, planned = verify_benchmark(args.directory)
            print(f"Verified {checked} recorded trajectories and grades ({planned} planned).")
            return
        from experiments.report import generate_report

        if args.command == "report":
            generate_report(args.directory)
            return
        config_data = json.loads(args.config.read_text(encoding="utf-8"))
        if args.trials is not None:
            config_data["trials"] = args.trials
        config = Config.model_validate(config_data)
        catalog = {task.id: task for task in load_tasks()}
        if unknown := set(args.task) - catalog.keys():
            parser.error(f"unknown task IDs: {', '.join(sorted(unknown))}")
        selected = [task for task in catalog.values() if not args.task or task.id in args.task]
        run_benchmark(config, with_controls(selected) if args.matched_faults else selected, args.out, args.quiet, args.resume)
        counts = generate_report(args.out)
        print(f"Reports written to {args.out} ({counts[0]} scored / {counts[1]} recorded trials).")
        if counts[0] < counts[1]:
            sys.exit(2)
    except psycopg.Error as exc:
        parser.exit(1, f"Workbench database: {type(exc).__name__}. Check PostgreSQL connectivity and schema permissions.\n")
    except (OSError, ValueError, ProviderError) as exc:
        parser.exit(1, f"Workbench: {exc}\n")


if __name__ == "__main__":
    main()
