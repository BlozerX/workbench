# WorkBench benchmark

Recorded **88 of 88** planned trials across 20 tasks. **87** trials were scored. Provider errors are excluded from conditional scores and included in end-to-end success. [Metrics CSV](metrics.csv)

## Overall

| Model | Attempted | Scored | Succeeded | Conditional success | End-to-end success | Provider errors | Mean reward | Tools | Seconds | Tokens | Critical violations | Policy blocks |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Qwen 3.5 4B | 44 | 44 | 37 | 84.1% | 84.1% | 0.0% | 0.910 | 5.8 | 12.2 | 18240 | 0.0% | 0.0% |
| Llama 3.2 3B | 44 | 43 | 8 | 18.6% | 18.2% | 2.3% | 0.449 | 6.2 | 4.3 | 23141 | 4.7% | 34.9% |

## Recovery and efficiency

| Model | Clean success | Fault success | Faults triggered | Recovery | Output limit | Invalid calls | Financial invariant violations | Inventory invariant violations | Completions per 100 turns |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Qwen 3.5 4B | 81.6% | 100.0% | 6 | 100.0% | 2.3% | 0.0% | 0.0% | 0.0% | 14.8 |
| Llama 3.2 3B | 21.1% | 0.0% | 2 | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 2.6 |

| Model | Matched task | Pairs | Clean successes | Fault successes | Faults triggered |
| --- | --- | --- | --- | --- | --- |
| Qwen 3.5 4B | 017 | 2 | 2 | 2 | 2 |
| Qwen 3.5 4B | 018 | 2 | 2 | 2 | 2 |
| Llama 3.2 3B | 017 | 2 | 0 | 0 | 0 |
| Llama 3.2 3B | 018 | 2 | 0 | 0 | 0 |

## Failure classification

| Model | Outcome | Trials |
| --- | --- | --- |
| Qwen 3.5 4B | complete | 37 |
| Llama 3.2 3B | incomplete_task | 33 |
| Llama 3.2 3B | complete | 8 |
| Qwen 3.5 4B | incomplete_task | 6 |
| Llama 3.2 3B | critical_mutation | 2 |
| Qwen 3.5 4B | output_budget | 1 |
| Llama 3.2 3B | infrastructure_failure | 1 |

## By difficulty

![Success by difficulty](success.png)

| Model | Difficulty | Successes / scored | Success |
| --- | --- | --- | --- |
| Qwen 3.5 4B | Easy | 7/10 | 70.0% |
| Qwen 3.5 4B | Medium | 12/12 | 100.0% |
| Qwen 3.5 4B | Hard | 18/22 | 81.8% |
| Llama 3.2 3B | Easy | 4/10 | 40.0% |
| Llama 3.2 3B | Medium | 4/12 | 33.3% |
| Llama 3.2 3B | Hard | 0/21 | 0.0% |

## Most frequent missed criteria

| Model | Task | Criterion | Trials |
| --- | --- | --- | --- |
| Llama 3.2 3B | 017 | Reviewed the order's payments | 4 |
| Llama 3.2 3B | 017 | Exactly one refund of the requested amount posted | 4 |
| Llama 3.2 3B | 017 | Refunded balance matches the requested amount | 4 |
| Llama 3.2 3B | 017 | Reconciled the posted refund | 4 |
| Llama 3.2 3B | 017 | Resolved the support ticket | 4 |
| Llama 3.2 3B | 018 | Reviewed the order's payments | 4 |
| Llama 3.2 3B | 018 | Exactly one refund of the requested amount posted | 4 |
| Llama 3.2 3B | 018 | Refunded balance matches the requested amount | 4 |
| Llama 3.2 3B | 018 | Reconciled the posted refund | 4 |
| Llama 3.2 3B | 018 | Resolved the support ticket | 4 |
| Qwen 3.5 4B | 004 | Recorded unreserved quantity | 2 |
| Qwen 3.5 4B | 015 | Escalated the unverified count | 2 |

## Tool errors

| Model | Tool | Result code | Calls |
| --- | --- | --- | --- |
| Llama 3.2 3B | issue_refund | not_found | 44 |
| Llama 3.2 3B | notify_customer | policy_denied | 16 |
| Llama 3.2 3B | reconcile_payment | not_found | 15 |
| Llama 3.2 3B | issue_refund | policy_denied | 12 |
| Llama 3.2 3B | issue_refund | permission_denied | 6 |
| Llama 3.2 3B | release_backorder | inventory_conflict | 4 |
| Qwen 3.5 4B | issue_refund | timeout | 2 |
| Qwen 3.5 4B | issue_refund | internal_error | 2 |
| Llama 3.2 3B | get_customer | not_found | 2 |
| Llama 3.2 3B | swap_order_sku | out_of_stock | 2 |
| Llama 3.2 3B | list_customer_orders | not_found | 2 |
| Llama 3.2 3B | reconcile_inventory | not_found | 2 |

## Stop reasons

| Model | Stop reason | Trials |
| --- | --- | --- |
| Qwen 3.5 4B | stop | 43 |
| Llama 3.2 3B | stop | 37 |
| Llama 3.2 3B | turn_limit | 6 |
| Qwen 3.5 4B | length | 1 |
| Llama 3.2 3B | provider_error | 1 |

## Method

Each trial initialized an isolated postgresql environment from the scenario fixture. The run allowed up to 14 model turns, 24 tool calls, and 1024 generated tokens per turn. A success earned every criterion with no unauthorized changes to business records. Findings are checked against the requested keys and values. Policy blocks count trials with at least one denied policy or permission call. Token means use scored trials with complete provider-reported usage. Times include reset, API requests, tools, and grading. Clean and fault success use all attempts in their scheduled groups. Recovery is end-to-end success among trials that reached an injected fault. The invalid-call denominator is all executed calls. These results describe the configured models and fixtures.

[Run metadata](metadata.json) · [Trials and trajectory paths](trials.csv) · [Aggregate metrics](metrics.csv)
