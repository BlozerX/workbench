import argparse
import hashlib
import json
import platform
import sqlite3
import subprocess
import sys
from contextlib import ExitStack, closing
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator

from agents.adapters import ADAPTERS, ModelSpec, ProviderError, Settings
from agents.loop import run_agent
from environment.store import connect, encode, reset, snapshot
from environment.tools import ToolSession, tool_schemas
from graders.evaluate import evaluate
from tasks.catalog import load_tasks

ROOT = Path(__file__).resolve().parents[1]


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
        return self


def hash_json(value):
    return hashlib.sha256(encode(value).encode("utf-8")).hexdigest()


def write_json(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
                         encoding="utf-8")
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


def run_trial(adapter, task, config, trial, db_path):
    started = perf_counter()
    reset(db_path, task.fixture())
    with closing(connect(db_path)) as db:
        before = snapshot(db)
        session = ToolSession(db_path, task.role)
        settings = Settings(config.temperature, config.max_output_tokens, config.context_tokens,
                            config.seed + trial - 1)
        outcome = run_agent(adapter, session.invoke, task, settings, config.max_turns, config.max_tool_calls)
        grade = evaluate(task, db, before)
    return {
        "task_id": task.id, "title": task.title, "difficulty": task.difficulty, "role": task.role,
        "model": adapter.spec.model, "model_label": adapter.spec.label, "provider": adapter.spec.provider,
        "trial": trial, "seed": settings.seed if adapter.spec.provider != "openai" else None,
        "elapsed_seconds": perf_counter() - started,
        "scored": outcome.stop_reason != "provider_error",
        "failure_reason": outcome.provider_error or grade.failure_reason,
        "grade": grade.to_dict(), **asdict(outcome),
    }


def run_benchmark(config, tasks, output, quiet=False):
    if output.exists():
        raise FileExistsError(f"{output} already exists. Choose a new run directory.")
    with ExitStack() as resources:
        adapters = []
        for spec in config.models:
            adapter = ADAPTERS[spec.provider](spec, config.request_timeout_seconds, config.request_retries)
            resources.callback(adapter.close)
            adapters.append(adapter)
        models = [adapter.describe() for adapter in adapters]
        output.mkdir(parents=True, exist_ok=False)
        trajectories = output / "trajectories"
        trajectories.mkdir()
        write_json(output / "metadata.json", {
            "format_version": 1, "started_at_utc": datetime.now(timezone.utc).isoformat(),
            "git_revision": git_revision(), "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version, "platform": platform.platform(),
            "config": config.model_dump(mode="json"), "models": models,
            "task_ids": [task.id for task in tasks],
            "task_sha256": {task.id: task_fingerprint(task) for task in tasks},
            "tool_schema_sha256": hash_json(tool_schemas()),
            "expected_trials": len(tasks) * len(adapters) * config.trials,
        })
        for model_index, adapter in enumerate(adapters, start=1):
            for task in tasks:
                for trial in range(1, config.trials + 1):
                    with TemporaryDirectory(prefix="workbench-") as temp:
                        result = run_trial(adapter, task, config, trial, Path(temp) / "run.sqlite")
                    write_json(trajectories / f"m{model_index}-{task.id}-t{trial}.json", result)
                    if not quiet:
                        grade = result["grade"]
                        status = grade["status"] if result["scored"] else "provider_error"
                        print(f"{adapter.spec.label} | {task.id} | trial {trial} | "
                              f"{status} | reward {grade['reward']:.2f} | {result['elapsed_seconds']:.1f}s",
                              flush=True)


def verify_benchmark(directory):
    metadata = json.loads((directory / "metadata.json").read_text(encoding="utf-8"))
    catalog = {task.id: task for task in load_tasks()}
    if metadata["tool_schema_sha256"] != hash_json(tool_schemas()):
        raise ValueError("Recorded tool schema differs from this checkout.")
    for task_id, digest in metadata["task_sha256"].items():
        if task_id not in catalog or task_fingerprint(catalog[task_id]) != digest:
            raise ValueError(f"Recorded task {task_id} differs from this checkout.")
    planned = {(model["label"], task_id, trial)
               for model in metadata["models"] for task_id in metadata["task_ids"]
               for trial in range(1, metadata["config"]["trials"] + 1)}
    paths = sorted((directory / "trajectories").glob("*.json"))
    for path in paths:
        recorded = json.loads(path.read_text(encoding="utf-8"))
        identity = (recorded["model_label"], recorded["task_id"], recorded["trial"])
        if identity not in planned:
            raise ValueError(f"{path.name}: unexpected or duplicate trial {identity}.")
        planned.remove(identity)
        grade = replay_grade(catalog[recorded["task_id"]], recorded, path.name)
        if grade != recorded["grade"]:
            raise ValueError(f"{path.name}: replay grade differs from the recorded grade.")
    return len(paths), metadata["expected_trials"]


def replay_grade(task, recorded, label):
    with TemporaryDirectory(prefix="workbench-verify-") as temp:
        db_path = Path(temp) / "replay.sqlite"
        reset(db_path, task.fixture())
        session = ToolSession(db_path, task.role)
        with closing(connect(db_path)) as db:
            before = snapshot(db)
            for event in recorded["trajectory"]:
                if event["event"] != "tool":
                    continue
                result = session.invoke(event["name"], event["arguments"])
                if result != event["result"]:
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
        run_benchmark(config, selected, args.out, args.quiet)
        counts = generate_report(args.out)
        print(f"Reports written to {args.out} ({counts[0]} scored / {counts[1]} recorded trials).")
        if counts[0] < counts[1]:
            sys.exit(2)
    except (OSError, ValueError, ProviderError) as exc:
        parser.exit(1, f"Workbench: {exc}\n")


if __name__ == "__main__":
    main()
