# digital-twin

A digital twin for software systems. It learns how a running application behaves from OpenTelemetry traces,
simulates "what if" scenarios without touching the real system, and **checks its own predictions against real load tests**.

> What happens if the database becomes 70% slower? If traffic doubles? If the connection pool shrinks?
> The twin answers by simulation, and this repo records where those answers matched reality and where they did not.

<!-- Add a screenshot or GIF of the dashboard here after you capture it:
![Dashboard](docs/images/dashboard.png) -->

## How it works

```mermaid
flowchart LR
  A["Real application<br/>(OpenTelemetry traces)"] --> B["OTel Collector<br/>(JSON lines file)"]
  B --> C["Ingest + model<br/>service graph, timing per service"]
  D["twin-config.yaml<br/>CPU limits, pool sizes"] --> C
  C --> E["Simulator (SimPy)<br/>queues, CPU quota, DB pool"]
  F["What-if question<br/>sliders or plain English"] --> E
  E --> G["Dashboard<br/>predicted state + metrics"]
  E --> H["Compare with real k6 results"]
```

1. **Observe.** The twin reads traces and rebuilds the call graph (`gateway → orders → payments + database`) and how long each service really works per request.
2. **Model.** Capacity facts that traces cannot show (CPU limits, connection pool size) come from a small config file.
3. **Simulate.** A discrete-event simulation sends requests through the model. Requests queue when the CPU allowance or a database slot is busy.
4. **Predict and compare.** Predictions for p95 latency, throughput, queues and the busiest component are compared with real [k6](https://k6.io) load tests of the same scenario.
5. **Ask.** An optional AI layer turns a plain-English question into a scenario. The AI never calculates: every number comes from the simulator, and an AI explanation containing any other number is rejected.

## Validation: prediction vs reality

Tested against a Dockerized three-service demo app ([twin-demo-app](../twin-demo-app)), tracing off, fresh containers for each rate.
Accuracy targets (±25% on p95) were set before each run. Full details and caveats: [docs/validation-report.md](docs/validation-report.md).

| Test | Result | Verdict |
|---|---|---|
| Healthy range, normal database (40, 50 rps) | p95 error +3%, +5% | Inconclusive: real latency is flat here, so a constant guess scores similarly |
| Database 70% slower, first attempt (20/30/40 rps) | 2 of 6 points within ±25% | **Failed.** The twin sent random arrivals; the load test sends evenly spaced ones |
| Database 40% slower, new points (25/35/45 rps) | +9%, +11%, +18% | **Passed** (after fixing the arrival pattern) |
| Database 70% slower near saturation (35/40/43 rps) | +17% at 35; real p95 was 2.9× and 10× the twin's at 40 and 43 | **Failed** near saturation |
| CPU-throttling cliff (60 rps) | Real p95 3.1 s; twin predicted about 89 ms | **Failed**: missed completely |

## Findings along the way

- **The telemetry changed the system it measured.** With tracing on, the demo app collapsed at about 50 rps in every run known to have tracing on. With tracing off it stayed healthy at 50 rps in 6 runs. The mechanism is not established.
- **Averages hide CPU throttling.** At 60 rps the Orders service averaged about 45% of its CPU allowance, yet was frozen by the container's CPU limit for 47 seconds in a 40-second test. Time spent frozen rose from 10 ms to 181 ms to 47,000 ms across 40, 50 and 60 rps, long before average CPU looked alarming.
- **Match the load generator.** The simulator's random request arrivals overpredicted queueing against k6's evenly spaced arrivals. Fixing this turned a failing test into a passing one on new data.
- **Capacity cannot be read from healthy-state averages.** CPU cost per request fell as load rose, so "CPU allowance ÷ CPU per request" overestimated capacity by about 40–60%.

## Limitations (read these)

- Validated on **one small demo app**, not arbitrary applications.
- Reliable only **below the CPU-throttling cliff** (about 55 rps for the demo app) and away from near-full resources.
- Each validation point is a **single 40-second real run**, on one Windows laptop.
- The AI layer is optional. Failures, replicas and network latency are not modelled, and the twin says so instead of guessing.
- Capacity limits come from config, not traces ([telemetry contract](docs/contract.md)).

## Quick start

Python 3.10+.

```bash
pip install -r requirements.txt
python -m twin.cli sample-data/synthetic_traces.jsonl                      # rebuild the service graph from traces
python -m twin.simulate sample-data/synthetic_traces.jsonl --rates 10 20 30 --arrivals regular
python -m uvicorn twin.api.server:app --port 8000                          # dashboard at http://localhost:8000
```

The repo ships synthetic sample traces so it runs immediately. To use real data, run the demo app, copy its
`telemetry/traces.jsonl` to `sample-data/real_traces.jsonl`, and set the CPU and pool values in `twin-config.yaml`.

Compare predictions with real load-test results (k6 `--summary-export` files named `sweep<RATE>.json`):

```bash
python -m twin.compare sample-data/real_traces.jsonl --results path/to/results --calibrate 20
```

Optional AI questions in the dashboard: set `ANTHROPIC_API_KEY` before starting the server (see below).

## Use your own application

Any application that sends OpenTelemetry traces can be loaded: start `collector/`, point your app at it, and run the
dashboard with `TWIN_TRACES` and `TWIN_CONFIG` set. Step by step, with Python, Node.js and Java examples:
[docs/connect-your-app.md](docs/connect-your-app.md). The dashboard marks predictions for a new application as unverified
until you have compared them with real load tests.

## Dashboard

- Service graph that always shows the current scenario: pool size, own time, CPU or pool busy %, queue wait, bottleneck badge.
- Controls for traffic, per-component slowdown, database pool size and arrival pattern. Everything recalculates together.
- "Ask the twin": plain-English what-if questions.
- The validation record above, shown on the page.

```powershell
$env:ANTHROPIC_API_KEY = "your-key"     # optional; without it, built-in rules read the question
python -m uvicorn twin.api.server:app --port 8000
```

## Repository layout

```
twin/ingest/      read OpenTelemetry traces (Collector file export)
twin/model/       service graph and per-service behaviour
twin/sim/         SimPy simulation: CPU quota, DB pool, queues
twin/ai/          question -> scenario, guarded explanation
twin/api/         FastAPI server for the dashboard
twin/*.py         command line tools: cli, simulate, compare
dashboard/        single-file React dashboard (no build step)
docs/             telemetry contract, validation record and report
twin-config.yaml  what traces cannot tell the twin (CPU limits, pool sizes)
```

## Roadmap

- Live OpenTelemetry ingestion instead of a saved file; a second test application.
- Model CPU throttling in 100 ms windows to capture the cliff.
- Trace the work done inside a database slot (e.g. commit) to explain the near-saturation miss.
- Failures and replicas as scenarios.
