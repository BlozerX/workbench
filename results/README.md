# WorkBench results

The [reference comparison](reference/report.md) contains 60 recorded trials, with two trials per model and task. The [run metadata](reference/metadata.json) identifies the capture revision, model weights, and settings.

Each benchmark run creates its own directory. It contains run metadata, one JSON trajectory per trial, trial and aggregate CSVs, a Markdown report, and a success-rate chart. Use `python -m experiments.runner report <run-directory>` to regenerate the report or `python -m experiments.runner verify <run-directory>` to replay the recorded tool calls offline and verify their scores.

Use the metadata to identify the exact model digests or model names, fixture and tool schema hashes, sampling settings, and planned trial count. A scored trial can have a zero reward. Provider errors are logged and all available state is graded, but these trials are omitted from model performance aggregates.
