"""Run what-if scenarios.

  python -m twin.simulate sample-data/real_traces.jsonl --rates 10 20 30 40
  python -m twin.simulate sample-data/real_traces.jsonl --rates 20 --slow postgresql=1.7
"""
import argparse
from collections import defaultdict

import yaml

from .ingest.otlp_file import read_spans
from .model.graph import build_model
from .sim.engine import Simulation


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("traces")
    ap.add_argument("--config", default="twin-config.yaml")
    ap.add_argument("--rates", type=float, nargs="+", required=True, help="requests/sec to simulate")
    ap.add_argument("--slow", nargs="*", default=[], help="what-if, e.g. postgresql=1.7 means 70%% slower")
    ap.add_argument("--duration", type=float, default=60.0)
    ap.add_argument("--runs", type=int, default=5, help="repeat with different random seeds")
    ap.add_argument("--arrivals", choices=["poisson", "regular"], default="poisson",
                    help="request spacing: poisson (random) or regular (like k6 constant-arrival-rate)")
    a = ap.parse_args()

    model = build_model(read_spans(a.traces))
    with open(a.config, encoding="utf-8") as f:
        config = yaml.safe_load(f)
    slow = {k: float(v) for k, v in (x.split("=") for x in a.slow)}
    print(f"entry point: {Simulation(model, config, 1).entry} | what-if: {slow or 'none'} | arrivals: {a.arrivals}\n")
    print(f"{'rate':>5} {'p50 ms':>7} {'p95 ms (min-max over runs)':>28} {'done/s':>7} {'backlog':>8}  busiest")
    for rate in a.rates:
        runs = [Simulation(model, config, rate, a.duration, slow=slow, seed=i, arrivals=a.arrivals).run() for i in range(a.runs)]
        p95 = [r["p95_ms"] for r in runs]
        util = defaultdict(float)
        for r in runs:
            for k, v in r["util"].items():
                util[k] += v / len(runs)
        top = max(util, key=util.get)
        mean = lambda key: sum(r[key] for r in runs) / len(runs)
        print(f"{rate:>5.0f} {mean('p50_ms'):>7.0f} {sum(p95)/len(p95):>14.0f}  ({min(p95):.0f}-{max(p95):.0f})"
              f"{'':>6}{mean('throughput'):>7.1f} {mean('backlog'):>8.0f}  {top} {util[top]:.0%}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())