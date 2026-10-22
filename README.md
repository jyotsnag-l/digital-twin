# digital-twin

Builds a model of a software application from OpenTelemetry traces, simulates "what-if" scenarios,
and checks its predictions against real load tests.

Status: step 1 (read traces -> dependency graph + per-service behaviour).

## Run (Python 3.10+, no installs needed)
    python -m twin.cli sample-data/synthetic_traces.jsonl

To use real data, copy `telemetry/traces.jsonl` from `twin-demo-app` into `sample-data/real_traces.jsonl`
and run the same command on it.

## Docs
- [Telemetry contract](docs/contract.md)
