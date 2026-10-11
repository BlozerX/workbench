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
    "success", "reward", "critical_violation", "policy_block", "tool_calls", "elapsed_seconds",
    "input_tokens", "output_tokens", "tokens", "stop_reason", "failure_reason", "trajectory",
]


def trial_row(run, path):
    grade = run["grade"]
    scored = run["scored"]
    complete = run["token_counts_complete"]
    return {
        **{name: run[name] for name in ("model_label", "model", "task_id", "title", "difficulty",
                                       "trial", "scored", "tool_calls", "elapsed_seconds",
                                       "stop_reason", "failure_reason")},
        "status": grade["status"] if scored else "provider_error",
        "success": scored and grade["status"] == "success",
        "reward": grade["reward"] if scored else None,
        "critical_violation": bool(grade["critical_violations"]),
        "policy_block": grade["denied_policy_calls"] > 0,
        "input_tokens": run["input_tokens"] if complete else None,
        "output_tokens": run["output_tokens"] if complete else None,
        "tokens": run["input_tokens"] + run["output_tokens"] if complete else None,
        "trajectory": f"trajectories/{path.name}",
    }


def aggregate(rows, labels):
    summary = []
    for label in labels:
        model = rows[rows["model_label"] == label]
        for level in ("overall", *LEVELS):
            group = model if level == "overall" else model[model["difficulty"] == level]
            scored = group[group["scored"].astype(bool)]
            summary.append({
                "model": label, "difficulty": level, "recorded": len(group), "scored": len(scored),
                "successes": int(scored["success"].sum()), "success_rate": scored["success"].mean(),
                "mean_reward": scored["reward"].mean(), "mean_tool_calls": scored["tool_calls"].mean(),
                "mean_seconds": scored["elapsed_seconds"].mean(), "mean_tokens": scored["tokens"].mean(),
                "critical_violation_rate": scored["critical_violation"].mean(),
                "policy_block_rate": scored["policy_block"].mean(),
                "provider_errors": len(group) - len(scored),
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


def markdown(metadata, runs, rows, summary):
    count, scored = len(runs), int(rows["scored"].sum())
    metrics = []
    for row in summary[summary["difficulty"] == "overall"].itertuples():
        metrics.append([
            row.model, f"{row.scored}/{row.recorded}", format_metric(row.success_rate, ".1%"),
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
    config = metadata["config"]
    lines = [
        "# WorkBench benchmark", "",
        f"Recorded **{count} of {metadata['expected_trials']}** planned trials across "
        f"{len(metadata['task_ids'])} tasks. **{scored}** trials were scored. Provider errors "
        "are excluded from model metrics and counted in [metrics.csv](metrics.csv).", "",
        "## Overall", "",
        *table(["Model", "Scored / recorded", "Success", "Mean reward", "Tools", "Seconds",
                "Tokens", "Critical violations", "Policy blocks"], metrics), "",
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
        f"Each trial reset SQLite from the scenario fixture and used the same tool schemas and task prompt. "
        f"The run allowed up to {config['max_turns']} model turns, {config['max_tool_calls']} tool calls, "
        f"and {config['max_output_tokens']} generated tokens per turn. "
        "A success earned every criterion with no unauthorized changes to business records. "
        "Findings are checked against the requested keys and values. Policy blocks count trials "
        "with at least one denied policy or permission call. Token means use scored trials with complete "
        "provider-reported usage. Times include reset, API requests, tools, and grading. "
        "These results describe the configured models and fixtures.", "",
        "[Run metadata](metadata.json) · [Trials and trajectory paths](trials.csv) · [Aggregate metrics](metrics.csv)", "",
    ]
    if revision := metadata.get("grading_git_revision"):
        lines.extend([
            f"Tool responses were captured at revision `{metadata['git_revision']}`. "
            f"Scores were replayed offline at revision `{revision}` using the captured actions.", "",
        ])
    return "\n".join(lines)


def generate_report(directory):
    metadata = json.loads((directory / "metadata.json").read_text(encoding="utf-8"))
    files = sorted((directory / "trajectories").glob("*.json"))
    runs = [json.loads(path.read_text(encoding="utf-8")) for path in files]
    rows = pd.DataFrame([trial_row(run, path) for run, path in zip(runs, files)], columns=TRIAL_COLUMNS)
    labels = [model["label"] for model in metadata["models"]]
    summary = aggregate(rows, labels)
    rows.to_csv(directory / "trials.csv", index=False)
    summary.to_csv(directory / "metrics.csv", index=False)
    plot(summary, labels, directory / "success.png")
    (directory / "report.md").write_text(markdown(metadata, runs, rows, summary), encoding="utf-8")
    return int(rows["scored"].sum()), len(runs)
