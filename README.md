# WorkBench

WorkBench benchmarks AI agents on simulated e-commerce operations. Each trial starts from a fresh fixture in its own PostgreSQL schema. Agents use native function calling to inspect records, issue refunds, resolve tickets, and work around simulated failures. Python graders score the resulting state and transactional audit trail.

## Run locally

Requires Python 3.12, Docker Compose, and a local model server for live experiments.

```sh
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
docker compose up -d --wait postgres
python -m pytest -q
```

The default database URL is `postgresql://workbench:workbench@127.0.0.1:5432/workbench`. Set `WORKBENCH_DATABASE_URL` in your shell to use another PostgreSQL instance or port. The connection needs permission to create and drop its own schemas. [Local settings](.env.example)

### Model comparison

The simplest local configuration uses Ollama. Start Ollama and pull `qwen3.5:4b` and `llama3.2:3b`.

```sh
python -m experiments.runner run --task 017 --matched-faults --trials 1 --out results/smoke
python -m experiments.runner run --matched-faults --out results/ollama-v2
```

The measured runs used the two GGUF models through [llama.cpp](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) build b13171 on an NVIDIA GeForce RTX 4060 Laptop GPU. Launch each server in its own terminal with the matching weights. [Model aliases, checksums, endpoints, and sampling settings](experiments/llamacpp.json)

```sh
llama-server -m qwen3.5-4b.gguf --alias qwen3.5:4b --port 11441 --jinja --reasoning off -c 8192 -np 1 -ngl 99 -ctk q8_0 -ctv q8_0 -fa on
llama-server -m llama3.2-3b.gguf --alias llama3.2:3b --port 11442 --jinja --reasoning off -c 8192 -np 1 -ngl 99 -ctk q8_0 -ctv q8_0 -fa on
python -m experiments.runner run --config experiments/llamacpp.json --matched-faults --out results/local-v2
```

Rerun the same command with `--resume` to continue an interrupted experiment. The runner checks the model, configuration, task, implementation, and database fingerprints before skipping saved trials. Exit code 2 means the run wrote reports and recorded at least one provider failure. Use `python -m experiments.runner report results/local-v2` to regenerate the report.

The default local endpoints can be overridden through `OLLAMA_URL`, `QWEN_LLAMA_CPP_URL`, and `LLAMA_LLAMA_CPP_URL`. A hosted run uses `--config experiments/openai.json` with `OPENAI_API_KEY` set in the shell.

## Measured experiments

The controlled SQLite ablation repeats the same 15 tasks with the same model weights, prompts, seeds, fixtures, and 8,192-token context. Increasing the per-turn cap from 256 to 1,024 tokens increased Qwen’s full success from **19/30 to 26/30** and reduced its output-limit stops from **9 to 0**. Llama finished **8/28 scored trials** in both arms, with two provider errors in each. The longest observed turn was 6,365 tokens. [Paired comparison](results/ablation.md)

The PostgreSQL run covers all 20 tasks and matched fault-free controls for tasks 017 and 018, with two trials per condition and model. Qwen completed **37/44 attempts (84.1%)** and recovered in **6/6** trials that triggered a fault. Llama completed **8/44 attempts (18.2%)**, or **8/43 scored trials (18.6%)** after one provider error. Llama completed neither matched scenario under either condition and did not reach the injected refund fault on those two tasks. [PostgreSQL benchmark report](results/v2-reference/report.md) · [Run metadata](results/v2-reference/metadata.json)

- For task 017, Qwen reconciled a refund whose committed response had timed out. In task 018 it retried after the first transaction rolled back, and the retry posted one refund. [Timeout trajectory](results/v2-reference/trajectories/m1-017-t1.json) · [Rollback trajectory](results/v2-reference/trajectories/m1-018-t1.json)
- Both Llama attempts at task 014 sent a simulated refund confirmation when the task prohibited messages. The grader detected the committed notifications and overrode otherwise-earned partial credit. [Example trajectory](results/v2-reference/trajectories/m2-014-t1.json)

```sh
python -m experiments.runner verify results/v2-reference
python -m experiments.compare results/reference results/ablation-1024 --out results/ablation.md
```

The original 256-token reference is preserved at tag `v1.0`. Use that checkout or the original WorkBench ZIP to replay either SQLite run. [Original reference](results/reference/report.md) · [1,024-token rerun](results/ablation-1024/report.md)

## Financial workflows

Refunds accept an optional amount in cents and require a distinct idempotency key for each intended partial refund. A request with the same key and payload returns the original result. The payment lock, refundable balance, refund row, idempotency response, and double-entry posting are coordinated in one transaction. Inventory transfers lock the order and affected stock rows in a stable order. A trigger records the changed rows and fields in the audit transaction.

Captured payments post cash clearing and merchant payable entries. Refunds post the inverse. The grader reconciles every payment and refund against those journal entries and checks inventory reservations. A violation or unauthorized business mutation overrides partial credit. A task can explicitly permit a seeded historical discrepancy, as in task 020.

Fault schedules can roll back an operation, hide its committed result, reject a request temporarily, interrupt a refund between its balance update and ledger posting, or deliver an identical request twice. Tool trajectories retain the backend result, agent observation, and transactional effects. Replay initializes the same fixture and fault schedule and checks those records and the final grade.

## Task suite

| Difficulty | Scenarios |
| --- | --- |
| Easy | 001–005 Order tracking, customer details, wait for photos, inventory lookup, missing contact |
| Medium | 006–010 Return refund, stock substitution, redelivery, unavailable substitute, refund permission |
| Medium | 016 Partial refund reconciliation |
| Hard | 011–015 Authorization versus capture, duplicate payment, inventory reconciliation, mixed refunds, unreliable count |
| Hard | 017–020 Ambiguous timeout, interrupted refund, conflicting refunds, historical ledger discrepancy |

## Explore the API

```sh
docker compose --profile api up -d --build
```

Open [Swagger UI](http://127.0.0.1:8000/docs) for the isolated duplicate-payment scenario. Use `GET /tools` to discover tools, `POST /tools/{name}` to invoke one, or `POST /payments/{payment_id}/refunds` with an `Idempotency-Key` header. To use a different scenario, run `python -m environment.api --task 017` with PostgreSQL running. Production refund or messaging services are outside the simulation.

## Repository map

| Path | Responsibility |
| --- | --- |
| `environment/`, `migrations/` | PostgreSQL schema, isolated fixtures, audited tools, ledger, idempotency, and FastAPI |
| `tasks/` | Scenarios, fault schedules, and explicit permitted mutations |
| `agents/` | Provider adapters and bounded native tool-calling loop |
| `graders/` | Weighted state checks and global invariants |
| `experiments/` | Checkpointed trials, offline replay, and reports |
| `results/` | Versioned measurements, plots, and raw trajectories |
| `tests/`, `.github/workflows/` | Deterministic test and replay checks for local development and CI |
