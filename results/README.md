# WorkBench results

| Experiment | Condition | Report |
| --- | --- | --- |
| Original reference | SQLite, 15 tasks, 256 output tokens | [Baseline](reference/report.md) |
| Controlled rerun | Same SQLite tasks, 1,024 output tokens | [Rerun](ablation-1024/report.md) |
| Paired ablation | Aligned model, task, and trial identities | [Comparison](ablation.md) |
| WorkBench v2 | PostgreSQL, 20 tasks plus two matched clean controls, 1,024 output tokens | [v2 report](v2-reference/report.md) |

Each run contains metadata, one JSON trajectory per trial, trial and aggregate CSVs, and a success-by-difficulty chart. The first two runs use the legacy SQLite engine from the `v1.0` checkout. The v2 run can be checked offline with `python -m experiments.runner verify results/v2-reference`.
