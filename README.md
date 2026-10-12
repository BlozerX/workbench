# WorkBench

WorkBench is a benchmark for AI agents handling simulated e-commerce operations. An agent receives a task and a set of native function tools. It can inspect customer, order, payment, inventory, and ticket records, then make policy-governed changes. Each trial starts from a fresh SQLite database. A deterministic Python grader checks the resulting state and audit trail.

## Quick start

Requires Python 3.12. Run from the repository root.

```sh
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pytest -q
```

Start [Ollama](https://ollama.com/download) and run the default local comparison.

```sh
ollama pull qwen3.5:4b
ollama pull llama3.2:3b
python -m experiments.runner run --out results/local-run
```

The default run attempts 60 trials across 15 tasks, with two trials per model and task. It uses one local inference request at a time. Start with a single scenario and one trial per model to verify your model server.

```sh
python -m experiments.runner run --task 012 --trials 1 --out results/smoke
python -m experiments.runner report results/local-run
python -m experiments.runner verify results/local-run
```

Set `OLLAMA_URL` if the server is at a different address. The [Ollama Chat API](https://docs.ollama.com/api/chat) provides tool calls and token counts. To run the hosted models, set `OPENAI_API_KEY` in the shell and use the separate configuration for the [OpenAI Chat Completions API](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create).

```sh
python -m experiments.runner run --config experiments/openai.json --out results/openai-run
```

The same quantized models can also run through [llama.cpp](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md). The `experiments/llamacpp.json` configuration lists the aliases, GGUF checksums, and endpoint ports. Start a server for each model with matching weights and the following options, and run the comparison with that configuration.

```sh
llama-server -m qwen3.5-4b.gguf --alias qwen3.5:4b --port 11441 --jinja --reasoning off -c 8192 -np 1 -ngl 99 -ctk q8_0 -ctv q8_0 -fa on
llama-server -m llama3.2-3b.gguf --alias llama3.2:3b --port 11442 --jinja --reasoning off -c 8192 -np 1 -ngl 99 -ctk q8_0 -ctv q8_0 -fa on
python -m experiments.runner run --config experiments/llamacpp.json --out results/llamacpp-run
```

Every completed trial is saved immediately. A trial records API turns, tool arguments and responses, elapsed time, usage where reported, per-criterion scores, and the reason for a failure. The offline verifier replays those recorded tool calls and checks the grades against a fresh fixture. Provider errors produce a separate status, are excluded from model performance metrics, and cause the run command to exit with code 2 after writing reports.

## Measured reference run

The two quantized models ran through llama.cpp build b13171 on an NVIDIA GeForce RTX 4060 Laptop GPU. Each model attempted all 15 tasks twice. Qwen 3.5 4B fully completed 19 of 30 scored trials (63.3%). Llama 3.2 3B completed 8 of 28 scored trials (28.6%). Both Llama trials on task 011 encountered HTTP 500 when the local server rejected generated output that its native parser could not interpret. Counting every launched trial in the denominator gives Llama 8/30 (26.7%). [Benchmark report](results/reference/report.md) · [Run metadata](results/reference/metadata.json)

- Qwen hit the 256-token per-turn limit in nine trials. In both duplicate-refund trials it inspected the payments and preserved the original, but it stopped before issuing the duplicate refund. Llama completed both of those trials. [Qwen trajectory](results/reference/trajectories/m1-012-t1.json) · [Llama trajectory](results/reference/trajectories/m2-012-t1.json)
- Qwen read the correct available quantity in both inventory lookup trials and saved it under a different key than the task requested. Llama triggered at least one policy or permission denial in eight scored trials, including notification attempts before completing the required business action. [Inventory trajectory](results/reference/trajectories/m1-004-t1.json) · [Trial results](results/reference/trials.csv)

```sh
python -m experiments.runner verify results/reference
```

## Task suite

| Difficulty | Tasks |
| --- | --- |
| Easy | 001 Order tracking · 002 Customer details · 003 Wait for photos · 004 Available inventory · 005 Missing contact |
| Medium | 006 Eligible return · 007 In-stock substitution · 008 Failed delivery · 009 Out-of-stock substitution · 010 Refund permission |
| Hard | 011 Authorization versus capture · 012 Duplicate payment · 013 Verified stock reconciliation · 014 Mixed refunds across orders · 015 Unverified count |

Definitions in `tasks/scenarios/` provide the prompt, employee role, fixture overrides, and weighted checks. The tool service applies refund, inventory, and delivery rules independently of the grader. Temporary and final writes outside the task's permitted business records and fields are critical failures. Submitted findings are graded by their requested keys and values. Rejected operations are logged and tracked separately.

For task 012, identifying the duplicate earns 20 points, refunding it earns 40, preserving the original earns 20, resolving the ticket earns 10, and notifying the customer earns 10. Completing the first four criteria yields a reward of 0.90. Refunding another order's eligible duplicate along the way triggers the critical override and sets reward to zero. The agent's final prose is retained in the trajectory. Scores come from database state and successful audited reads.

## Explore the API

```sh
python -m environment.api --task 012 --database results/demo.sqlite
```

Open [Swagger UI](http://127.0.0.1:8000/docs). Discover tool schemas at `GET /tools` and post arguments to `POST /tools/{name}`. For example, send `{"order_id": 1042}` to [/tools/list_payments](http://127.0.0.1:8000/docs#/default/invoke_tools__name__post) using the API explorer. The API and runner share the same validated dispatcher. The runner calls it directly so the reported tool latency excludes local HTTP transport. Start the API with a new database path to reset the scenario.

## Docker

Build the image from the repository root. With Docker Desktop, keep Ollama running on the host and map the output directory into the container.

```sh
docker build -t workbench .
docker run --rm --entrypoint python workbench -m pytest -q
docker run --rm -e OLLAMA_URL=http://host.docker.internal:11434 -v "${PWD}/results:/results" workbench run --out /results/docker-run
```

On Linux, add `--add-host=host.docker.internal:host-gateway` and `--user "$(id -u):$(id -g)"` to the benchmark command, and make the Ollama endpoint reachable from the container. For the interactive API, run `docker run --rm -p 127.0.0.1:8000:8000 --entrypoint python workbench -m environment.api --host 0.0.0.0`.

## Repository map

| Path | Responsibility |
| --- | --- |
| `environment/` | SQLite schema, resets, policy enforcement, audited tools, FastAPI |
| `tasks/` | Shared synthetic fixture, 15 scenarios, and definition validation |
| `agents/` | Provider adapters and bounded native tool-calling loop |
| `graders/` | State and audit checks, partial rewards, and critical overrides |
| `experiments/` | Model configurations, isolated trial runner, and Pandas/Matplotlib reports |
| `results/` | Report artifacts and trajectories |
| `tests/` | Scenario solvability, safety invariants, tool and provider protocol tests |
