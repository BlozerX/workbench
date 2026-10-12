import json
from collections import Counter

import matplotlib
import pandas as pd

matplotlib.use("Agg")
from matplotlib import pyplot as plt
from matplotlib.ticker import PercentFormatter

LEVELS = ("easy", "medium", "hard")
TRIAL_COLUMNS = [
    "model_label", "model", "task_id", "title", "difficulty", "trial", "scored", "status",
    "success", "reward", "critical_violation", "invariant_violation", "policy_block", "tool_calls", "elapsed_seconds",
    "input_tokens", "output_tokens", "tokens", "stop_reason", "failure_reason", "trajectory",
    "variant", "fault_triggered", "invalid_tool_calls", "model_turns", "failure_class",
    "financial_invariant_violation", "inventory_invariant_violation",
]


def fault_delivered(event):
    fault = event.get("fault")
    if fault == "duplicate_delivery":
        return len(event["deliveries"]) == 2
    if fault in {"timeout_before_commit", "timeout_after_commit"}:
        return event["result"].get("code") == "timeout"
    return fault is not None and event["result"].get("code") == fault


def trial_row(run, path):
    grade = run["grade"]
    scored = run["scored"]
    complete = run["token_counts_complete"]
    events = run["trajectory"]
    tools = [event for event in events if event["event"] == "tool"]
    invariant_errors = grade.get("invariant_violations", [])
    invariants = bool(invariant_errors)
    failure_class = (
        "financial_or_inventory_invariant" if invariants else "critical_mutation" if grade["critical_violations"]
        else "infrastructure_failure" if not scored else "complete" if grade["status"] == "success"
        else "output_budget" if run["stop_reason"] == "length" else "incomplete_task"
    )
    return {
        **{name: run[name] for name in ("model_label", "model", "task_id", "title", "difficulty",
                                       "trial", "scored", "tool_calls", "elapsed_seconds",
                                       "stop_reason", "failure_reason")},
        "status": grade["status"] if scored else "provider_error",
        "success": scored and grade["status"] == "success",
        "reward": grade["reward"] if scored else None,
        "critical_violation": bool(grade["critical_violations"]),
        "invariant_violation": invariants,
        "policy_block": grade["denied_policy_calls"] > 0,
        "input_tokens": run["input_tokens"] if complete else None,
        "output_tokens": run["output_tokens"] if complete else None,
        "tokens": run["input_tokens"] + run["output_tokens"] if complete else None,
        "trajectory": f"trajectories/{path.name}",
        "variant": run.get("variant", "standard"),
        "fault_triggered": any(fault_delivered(event) for event in tools),
        "invalid_tool_calls": sum(event["result"].get("code") in {"unknown_tool", "invalid_arguments"} for event in tools),
        "model_turns": run.get("model_turns", sum(event["event"] == "assistant" for event in events)),
        "failure_class": failure_class,
        "financial_invariant_violation": any(not message.startswith("SKU ") for message in invariant_errors),
        "inventory_invariant_violation": any(message.startswith("SKU ") for message in invariant_errors),
    }


def fraction(numerator, denominator):
    return numerator / denominator if denominator else float("nan")


def aggregate(rows, labels):
    summary = []
    for label in labels:
        model = rows[rows["model_label"] == label]
        for level in ("overall", *LEVELS):
            group = model if level == "overall" else model[model["difficulty"] == level]
            scored = group[group["scored"].astype(bool)]
            fault = group[group["variant"] == "fault"]
            clean = group[group["variant"] != "fault"]
            triggered = group[group["fault_triggered"].astype(bool)]
            successes = int(scored["success"].sum())
            summary.append({
                "model": label, "difficulty": level, "recorded": len(group), "scored": len(scored),
                "successes": successes, "success_rate": scored["success"].mean(),
                "operational_success_rate": fraction(successes, len(group)),
                "mean_reward": scored["reward"].mean(), "mean_tool_calls": scored["tool_calls"].mean(),
                "mean_seconds": scored["elapsed_seconds"].mean(), "mean_tokens": scored["tokens"].mean(),
                "critical_violation_rate": scored["critical_violation"].mean(),
                "policy_block_rate": scored["policy_block"].mean(),
                "invariant_violation_rate": scored["invariant_violation"].mean(),
                "financial_invariant_violation_rate": scored["financial_invariant_violation"].mean(),
                "inventory_invariant_violation_rate": scored["inventory_invariant_violation"].mean(),
                "provider_errors": len(group) - len(scored),
                "provider_error_rate": fraction(len(group) - len(scored), len(group)),
                "output_exhaustion_rate": fraction(int((group["stop_reason"] == "length").sum()), len(group)),
                "invalid_tool_call_rate": fraction(group["invalid_tool_calls"].sum(), group["tool_calls"].sum()),
                "completions_per_100_model_turns": 100 * fraction(successes, group["model_turns"].sum()),
                "clean_success_rate": fraction(clean["success"].sum(), len(clean)),
                "fault_success_rate": fraction(fault["success"].sum(), len(fault)),
                "faults_triggered": len(triggered),
                "recovery_rate": fraction(triggered["success"].sum(), len(triggered)),
            })
    return pd.DataFrame(summary)


def plot(summary, labels, path):
    figure, axis = plt.subplots(figsize=(8.6, 4.6), layout="constrained")
    width = 0.72 / len(labels)
    palette = ("#2563a8", "#bd582b", "#287b61", "#8156a3")
    for index, label in enumerate(labels):
        metrics = summary[summary["model"] == label].set_index("difficulty")
        levels = [level for level in LEVELS if metrics.loc[level, "scored"]]
        rates = [metrics.loc[level, "success_rate"] for level in levels]
        offsets = [LEVELS.index(level) + width * (index - (len(labels) - 1) / 2) for level in levels]
        bars = axis.bar(offsets, rates, width, label=label, color=palette[index % len(palette)])
        axis.bar_label(bars, labels=[f"{rate:.0%}" for rate in rates], padding=4)
    axis.set(title="WorkBench task success by difficulty", ylabel="Fully successful scored trials",
             xticks=range(len(LEVELS)), xticklabels=[level.title() for level in LEVELS],
             xlim=(-0.5, len(LEVELS) - 0.5), ylim=(0, 1.13), yticks=[0, .25, .5, .75, 1])
    axis.yaxis.set_major_formatter(PercentFormatter(1.0))
    axis.set_axisbelow(True)
    axis.grid(axis="y", alpha=0.23)
    axis.spines[["top", "right"]].set_visible(False)
    axis.legend(loc="upper center", bbox_to_anchor=(.5, -.08), ncols=min(len(labels), 3), frameon=False)
    figure.savefig(path, dpi=160)
    plt.close(figure)


def format_metric(value, spec):
    return "—" if pd.isna(value) else format(value, spec)


def table(headers, rows):
    def line(values):
        return "| " + " | ".join(str(value).replace("|", "\\|") for value in values) + " |"
    return [line(headers), line(["---"] * len(headers)), *(line(row) for row in rows)]


def matched_fault_table(rows):
    clean = rows[rows["variant"] == "clean"]
    fault = rows[rows["variant"] == "fault"]
    pairs = clean.merge(fault, on=["model_label", "task_id", "trial"], suffixes=("_clean", "_fault"))
    return [
        [model, task, len(group), int(group["success_clean"].sum()), int(group["success_fault"].sum()),
         int(group["fault_triggered_fault"].sum())]
        for (model, task), group in pairs.groupby(["model_label", "task_id"], sort=False)
    ]


def markdown(metadata, runs, rows, summary):
    count, scored = len(runs), int(rows["scored"].sum())
    metrics = []
    for row in summary[summary["difficulty"] == "overall"].itertuples():
        metrics.append([
            row.model, row.recorded, row.scored, row.successes, format_metric(row.success_rate, ".1%"),
            format_metric(row.operational_success_rate, ".1%"), format_metric(row.provider_error_rate, ".1%"),
            format_metric(row.mean_reward, ".3f"), format_metric(row.mean_tool_calls, ".1f"),
            format_metric(row.mean_seconds, ".1f"), format_metric(row.mean_tokens, ".0f"),
            format_metric(row.critical_violation_rate, ".1%"), format_metric(row.policy_block_rate, ".1%"),
        ])
    by_level = [[row.model, row.difficulty.title(), f"{row.successes}/{row.scored}",
                 format_metric(row.success_rate, ".1%")]
                for row in summary[summary["difficulty"] != "overall"].itertuples() if row.recorded]
    failures = Counter(
        (run["model_label"], run["task_id"], check["label"])
        for run in runs if run["scored"] for check in run["grade"]["checks"] if check["earned"] == 0
    )
    blocked = Counter(
        (run["model_label"], event["name"], event["result"].get("code", ""))
        for run in runs for event in run["trajectory"]
        if event["event"] == "tool" and not event["result"]["ok"]
    )
    statuses = Counter((run["model_label"], run["stop_reason"]) for run in runs)
    failure_classes = Counter(zip(rows["model_label"], rows["failure_class"]))
    reliability = [[row.model, format_metric(row.clean_success_rate, ".1%"), format_metric(row.fault_success_rate, ".1%"),
                    row.faults_triggered, format_metric(row.recovery_rate, ".1%"),
                    format_metric(row.output_exhaustion_rate, ".1%"), format_metric(row.invalid_tool_call_rate, ".1%"),
                    format_metric(row.financial_invariant_violation_rate, ".1%"),
                    format_metric(row.inventory_invariant_violation_rate, ".1%"),
                    format_metric(row.completions_per_100_model_turns, ".1f")]
                   for row in summary[summary["difficulty"] == "overall"].itertuples()]
    paired = matched_fault_table(rows)
    config = metadata["config"]
    backend = metadata.get("backend", {}).get("name", "SQLite")
    lines = [
        "# WorkBench benchmark", "",
        f"Recorded **{count} of {metadata['expected_trials']}** planned trials across "
        f"{len(metadata['task_ids'])} tasks. **{scored}** trials were scored. Provider errors "
        "are excluded from conditional scores and included in end-to-end success. [Metrics CSV](metrics.csv)", "",
        "## Overall", "",
        *table(["Model", "Attempted", "Scored", "Succeeded", "Conditional success", "End-to-end success",
                "Provider errors", "Mean reward", "Tools", "Seconds",
                "Tokens", "Critical violations", "Policy blocks"], metrics), "",
        "## Recovery and efficiency", "",
        *table(["Model", "Clean success", "Fault success", "Faults triggered", "Recovery",
                "Output limit", "Invalid calls", "Financial invariant violations", "Inventory invariant violations",
                "Completions per 100 turns"], reliability), "",
        *([*table(["Model", "Matched task", "Pairs", "Clean successes", "Fault successes", "Faults triggered"], paired), ""]
          if paired else []),
        "## Failure classification", "",
        *table(["Model", "Outcome", "Trials"], [[*key, count] for key, count in failure_classes.most_common()]), "",
        "## By difficulty", "",
        "![Success by difficulty](success.png)", "",
        *table(["Model", "Difficulty", "Successes / scored", "Success"], by_level), "",
        "## Most frequent missed criteria", "",
        *table(["Model", "Task", "Criterion", "Trials"],
               [[*key, total] for key, total in failures.most_common(12)]), "",
        "## Tool errors", "",
        *table(["Model", "Tool", "Result code", "Calls"], [[*key, total] for key, total in blocked.most_common(12)]), "",
        "## Stop reasons", "",
        *table(["Model", "Stop reason", "Trials"], [[*key, total] for key, total in statuses.most_common()]), "",
        "## Method", "",
        f"Each trial initialized an isolated {backend} environment from the scenario fixture. "
        f"The run allowed up to {config['max_turns']} model turns, {config['max_tool_calls']} tool calls, "
        f"and {config['max_output_tokens']} generated tokens per turn. "
        "A success earned every criterion with no unauthorized changes to business records. "
        "Findings are checked against the requested keys and values. Policy blocks count trials "
        "with at least one denied policy or permission call. Token means use scored trials with complete "
        "provider-reported usage. Times include reset, API requests, tools, and grading. "
        "Clean and fault success use all attempts in their scheduled groups. Recovery is end-to-end success "
        "among trials that reached an injected fault. The invalid-call denominator is all executed calls. "
        "These results describe the configured models and fixtures.", "",
        "[Run metadata](metadata.json) · [Trials and trajectory paths](trials.csv) · [Aggregate metrics](metrics.csv)", "",
    ]
    return "\n".join(lines)


def generate_report(directory):
    metadata = json.loads((directory / "metadata.json").read_text(encoding="utf-8"))
    files = sorted((directory / "trajectories").glob("*.json"))
    runs = [json.loads(path.read_text(encoding="utf-8")) for path in files]
    rows = pd.DataFrame([trial_row(run, path) for run, path in zip(runs, files)], columns=TRIAL_COLUMNS)
    labels = [model["label"] for model in metadata["models"]]
    summary = aggregate(rows, labels)
    rows.to_csv(directory / "trials.csv", index=False, lineterminator="\n")
    summary.to_csv(directory / "metrics.csv", index=False, lineterminator="\n")
    plot(summary, labels, directory / "success.png")
    (directory / "report.md").write_text(markdown(metadata, runs, rows, summary), encoding="utf-8", newline="\n")
    return int(rows["scored"].sum()), len(runs)
