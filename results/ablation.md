# Controlled output-budget comparison

Both arms ran the original 15 SQLite tasks with the same model digests, runtime, task fixtures, prompts, sampling settings, seeds, and 8,192-token context. The per-turn generation budget increased from 256 to 1,024 tokens.

| Model | Output cap | Attempted | Scored | Succeeded | Conditional success | End-to-end success | Output-limit stops | Peak observed turn tokens |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Llama 3.2 3B | 256 | 30 | 28 | 8 | 28.6% | 26.7% | 0 | 3946 |
| Llama 3.2 3B | 1024 | 30 | 28 | 8 | 28.6% | 26.7% | 0 | 3946 |
| Qwen 3.5 4B | 256 | 30 | 30 | 19 | 63.3% | 63.3% | 9 | 3683 |
| Qwen 3.5 4B | 1024 | 30 | 30 | 26 | 86.7% | 86.7% | 0 | 6365 |

| Model | Pairs | Gained success | Lost success | Succeeded in both | Unsuccessful in both |
| --- | --- | --- | --- | --- | --- |
| Llama 3.2 3B | 30 | 0 | 0 | 8 | 22 |
| Qwen 3.5 4B | 30 | 7 | 0 | 19 | 4 |

Pairs use model label, task ID, and trial index. Infrastructure errors count as unsuccessful for paired transitions and end-to-end success. Peak turn tokens sum provider-reported input and output for one turn. This small paired sample characterizes the tested settings and is sensitive to local runtime variation.

[256-token reference](reference/report.md) · [1024-token rerun](ablation-1024/report.md)
