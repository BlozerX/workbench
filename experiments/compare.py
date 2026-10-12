"""Pair the original SQLite trials with the controlled output-budget rerun."""

import argparse
import json
import os
from pathlib import Path

from experiments.report import table


def read_run(directory):
    metadata = json.loads((directory / "metadata.json").read_text(encoding="utf-8"))
    trials = {}
    for path in (directory / "trajectories").glob("*.json"):
        run = json.loads(path.read_text(encoding="utf-8"))
        key = (run["model_label"], run["task_id"], run["trial"])
        if key in trials:
            raise ValueError(f"Duplicate trial {key}")
        trials[key] = run
    if len(trials) != metadata["expected_trials"]:
        raise ValueError(f"Incomplete comparison arm at {directory}")
    return metadata, trials


def success(run):
    return run["scored"] and run["grade"]["status"] == "success"


def statistics(trials):
    full = sum(map(success, trials))
    scored = sum(run["scored"] for run in trials)
    longest = max(
        (event["input_tokens"] + event["output_tokens"] for run in trials for event in run["trajectory"]
         if event["event"] == "assistant" and event["input_tokens"] is not None and event["output_tokens"] is not None),
        default=0,
    )
    return [len(trials), scored, full, f"{full / scored:.1%}" if scored else "—", f"{full / len(trials):.1%}",
            sum(run["stop_reason"] == "length" for run in trials), longest]


def comparison(baseline, revised, output):
    left_meta, left = read_run(baseline)
    right_meta, right = read_run(revised)
    left_config = left_meta["config"].copy()
    right_config = right_meta["config"].copy()
    low = left_config.pop("max_output_tokens")
    high = right_config.pop("max_output_tokens")
    fixed_fields = ("format_version", "sqlite", "task_ids", "task_sha256", "tool_schema_sha256", "models")
    if low >= high or left_config != right_config or any(left_meta[key] != right_meta[key] for key in fixed_fields):
        raise ValueError("Runs do not isolate a larger output budget.")
    if left.keys() != right.keys():
        raise ValueError("Runs do not have the same paired trial identities.")
    for key in left:
        if left[key]["seed"] != right[key]["seed"] or left[key]["trajectory"][0] != right[key]["trajectory"][0]:
            raise ValueError(f"Initial prompt or seed changed for {key}.")
    labels = list(dict.fromkeys(key[0] for key in sorted(left)))
    summary = []
    transitions = []
    for label in labels:
        keys = [key for key in sorted(left) if key[0] == label]
        summary.extend([
            [label, low, *statistics([left[key] for key in keys])],
            [label, high, *statistics([right[key] for key in keys])],
        ])
        paired = [(success(left[key]), success(right[key])) for key in keys]
        transitions.append([label, len(keys), paired.count((False, True)), paired.count((True, False)),
                            paired.count((True, True)), paired.count((False, False))])

    def report_link(directory):
        return Path(os.path.relpath(directory / "report.md", output.parent)).as_posix()

    body = [
        "# Controlled output-budget comparison", "",
        f"Both arms ran the original 15 SQLite tasks with the same model digests, runtime, task fixtures, prompts, "
        f"sampling settings, seeds, and {left_config['context_tokens']:,}-token context. "
        f"The per-turn generation budget increased from {low:,} to {high:,} tokens.",
        "", *table(["Model", "Output cap", "Attempted", "Scored", "Succeeded", "Conditional success",
                     "End-to-end success", "Output-limit stops", "Peak observed turn tokens"], summary),
        "", *table(["Model", "Pairs", "Gained success", "Lost success", "Succeeded in both",
                     "Unsuccessful in both"], transitions), "",
        "Pairs use model label, task ID, and trial index. Infrastructure errors count as unsuccessful for paired "
        "transitions and end-to-end success. Peak turn tokens sum provider-reported input and output for one turn. "
        "This small paired sample characterizes the tested settings and is sensitive to local runtime variation.",
        "", f"[{low}-token reference]({report_link(baseline)}) · [{high}-token rerun]({report_link(revised)})", "",
    ]
    output.write_text("\n".join(body), encoding="utf-8", newline="\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("revised", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        comparison(args.baseline, args.revised, args.out)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Comparison: {exc}\n")


if __name__ == "__main__":
    main()
