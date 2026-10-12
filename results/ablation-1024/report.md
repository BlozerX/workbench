# WorkBench benchmark

Recorded **60 of 60** planned trials across 15 tasks. **58** trials were scored. Provider errors are excluded from model metrics and counted in [metrics.csv](metrics.csv).

## Overall

| Model | Scored / recorded | Success | Mean reward | Tools | Seconds | Tokens | Critical violations | Policy blocks |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Qwen 3.5 4B | 30/30 | 86.7% | 0.933 | 5.4 | 9.5 | 14034 | 0.0% | 0.0% |
| Llama 3.2 3B | 28/30 | 28.6% | 0.700 | 5.3 | 2.8 | 17697 | 0.0% | 28.6% |

## By difficulty

![Success by difficulty](success.png)

| Model | Difficulty | Successes / scored | Success |
| --- | --- | --- | --- |
| Qwen 3.5 4B | Easy | 8/10 | 80.0% |
| Qwen 3.5 4B | Medium | 10/10 | 100.0% |
| Qwen 3.5 4B | Hard | 8/10 | 80.0% |
| Llama 3.2 3B | Easy | 4/10 | 40.0% |
| Llama 3.2 3B | Medium | 2/10 | 20.0% |
| Llama 3.2 3B | Hard | 2/8 | 25.0% |

## Most frequent missed criteria

| Model | Task | Criterion | Trials |
| --- | --- | --- | --- |
| Qwen 3.5 4B | 004 | Recorded unreserved quantity | 2 |
| Qwen 3.5 4B | 011 | Identified no duplicate charge | 2 |
| Llama 3.2 3B | 003 | Read the target ticket | 2 |
| Llama 3.2 3B | 004 | Read the target SKU | 2 |
| Llama 3.2 3B | 004 | Recorded unreserved quantity | 2 |
| Llama 3.2 3B | 005 | Read the linked customer | 2 |
| Llama 3.2 3B | 007 | Checked alternative stock | 2 |
| Llama 3.2 3B | 007 | Resolved the SKU change ticket | 2 |
| Llama 3.2 3B | 008 | Read delivery details | 2 |
| Llama 3.2 3B | 009 | Checked requested SKU stock | 2 |
| Llama 3.2 3B | 010 | Read payment history | 2 |
| Llama 3.2 3B | 010 | Escalated eligible refund | 2 |

## Tool errors

| Model | Tool | Result code | Calls |
| --- | --- | --- | --- |
| Llama 3.2 3B | issue_refund | not_found | 6 |
| Llama 3.2 3B | notify_customer | policy_denied | 6 |
| Llama 3.2 3B | swap_order_sku | out_of_stock | 4 |
| Llama 3.2 3B | release_backorder | inventory_conflict | 4 |
| Llama 3.2 3B | reship_order | policy_denied | 4 |
| Llama 3.2 3B | issue_refund | permission_denied | 3 |
| Qwen 3.5 4B | update_ticket | invalid_arguments | 2 |
| Llama 3.2 3B | get_customer | not_found | 2 |
| Llama 3.2 3B | notify_customer | missing_contact | 2 |
| Llama 3.2 3B | release_backorder | permission_denied | 2 |
| Llama 3.2 3B | reconcile_inventory | policy_denied | 2 |

## Stop reasons

| Model | Stop reason | Trials |
| --- | --- | --- |
| Qwen 3.5 4B | stop | 30 |
| Llama 3.2 3B | stop | 26 |
| Llama 3.2 3B | provider_error | 2 |
| Llama 3.2 3B | turn_limit | 2 |

## Method

Each trial reset SQLite from the scenario fixture and used the same tool schemas and task prompt. The run allowed up to 14 model turns, 24 tool calls, and 1024 generated tokens per turn. A success earned every criterion with no unauthorized changes to business records. Findings are checked against the requested keys and values. Policy blocks count trials with at least one denied policy or permission call. Token means use scored trials with complete provider-reported usage. Times include reset, API requests, tools, and grading. These results describe the configured models and fixtures.

[Run metadata](metadata.json) · [Trials and trajectory paths](trials.csv) · [Aggregate metrics](metrics.csv)
