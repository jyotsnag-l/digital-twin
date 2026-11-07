"""Prediction vs reality: run the twin at the same request rates as the real k6 tests and compare.

  python -m twin.compare sample-data/real_traces.jsonl --results ../twin-demo-app/results --calibrate 10

Expects k6 summary files named sweep<RATE>.json (e.g. sweep10.json, sweep20.json).
The calibration rate is used ONLY to set client_overhead_ms; it is not counted as a test.
"""
import argparse
import glob
import json
import os
import re
from copy import deepcopy

import yaml

from .ingest.otlp_file import read_spans
from .model.graph import build_model
from .sim.engine import Simulation

NEAR_LIMIT = 0.85   # queueing rule of thumb: latency gets unstable above ~80-85% utilization


def load_k6(results_dir):
    out = {}
    for path in glob.glob(os.path.join(results_dir, "sweep*.json")):
        m = re.search(r"sweep(\d+)\.json$", path)
        if not m:
            continue
        with open(path, encoding="utf-8-sig") as f:
            d = json.load(f)["metrics"]
        dur = d["http_req_duration"]
        out[int(m.group(1))] = {"p50": dur["med"], "p95": dur["p(95)"], "failed": d["http_req_failed"]["value"]}
    return dict(sorted(out.items()))


def predict(model, config, rate, duration, runs, arrivals="poisson"):
    rs = [Simulation(model, config, rate, duration, seed=i, arrivals=arrivals).run() for i in range(runs)]
    p95 = [r["p95_ms"] for r in rs]
    window = duration - 5.0
    backlog = sum(r["backlog"] for r in rs) / runs
    mean_p95 = sum(p95) / runs
    util = {}
    for r in rs:
        for k, v in r["util"].items():
            util[k] = util.get(k, 0.0) + v / runs
    top = max(util, key=util.get) if util else "-"
    return {
        "p50": sum(r["p50_ms"] for r in rs) / runs,
        "p95": mean_p95, "lo": min(p95), "hi": max(p95),
        "overloaded": backlog > 0.05 * rate * window or mean_p95 > 2000,
        "top": top, "top_util": util.get(top, 0.0),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("traces")
    ap.add_argument("--results", required=True, help="folder with k6 sweep<RATE>.json files")
    ap.add_argument("--config", default="twin-config.yaml")
    ap.add_argument("--calibrate", type=int, required=True, help="a LOW rate used only to set client overhead")
    ap.add_argument("--duration", type=float, default=60.0)
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--arrivals", choices=["poisson", "regular"], default="poisson")
    a = ap.parse_args()

    model = build_model(read_spans(a.traces))
    with open(a.config, encoding="utf-8") as f:
        config = deepcopy(yaml.safe_load(f))
    real = load_k6(a.results)
    if a.calibrate not in real:
        raise SystemExit(f"no sweep{a.calibrate}.json found in {a.results} (found rates: {list(real)})")

    config["client_overhead_ms"] = 0.0
    base = predict(model, config, a.calibrate, a.duration, a.runs, a.arrivals)
    overhead = real[a.calibrate]["p50"] - base["p50"]
    config["client_overhead_ms"] = overhead
    print(f"calibration at {a.calibrate} rps: real median {real[a.calibrate]['p50']:.1f} ms, "
          f"twin median {base['p50']:.1f} ms -> client overhead {overhead:.1f} ms\n")

    print(f"{'rps':>4} | {'real p95':>10} | {'twin p95 (min-max)':>22} | {'twin busiest':>18} | result")
    errs, real_over, twin_over, twin_warn = [], [], [], []
    for rate, m in real.items():
        p = predict(model, config, rate, a.duration, a.runs, a.arrivals)
        r_over = m["failed"] > 0.01 or m["p95"] > 2000
        if r_over:
            real_over.append(rate)
        if p["overloaded"]:
            twin_over.append(rate)
        near = p["top_util"] >= NEAR_LIMIT
        if near:
            twin_warn.append(rate)
        real_txt = f"{m['p95']/1000:.1f} s" if r_over else f"{m['p95']:.0f} ms"
        twin_txt = (f"{p['p95']/1000:.1f} s" if p["p95"] > 2000 else f"{p['p95']:.0f} ms") + f" ({p['lo']:.0f}-{p['hi']:.0f})"
        busiest = f"{p['top']} {p['top_util']:.0%}"
        if rate == a.calibrate:
            verdict = "calibration point (not a test)"
        elif r_over and p["overloaded"]:
            verdict = "both overloaded - agree"
        elif r_over and not p["overloaded"]:
            verdict = "MISMATCH: real app overloaded, twin says healthy" + (" (but twin shows it near its limit)" if near else "")
        elif p["overloaded"]:
            verdict = "MISMATCH: real app healthy, twin says overloaded"
        else:
            err = (p["p95"] - m["p95"]) / m["p95"] * 100
            errs.append(abs(err))
            verdict = f"error {err:+.0f}%" + (" (twin warns: near limit)" if near else "")
        print(f"{rate:>4} | {real_txt:>10} | {twin_txt:>22} | {busiest:>18} | {verdict}")

    def first(rates):
        return f"at {min(rates)} rps" if rates else "never in this range"
    print(f"\nReal app: first overloaded {first(real_over)}")
    print(f"Twin: first overloaded {first(twin_over)}; first near its limit (>= {NEAR_LIMIT:.0%} busy) {first(twin_warn)}")
    if errs:
        print(f"p95 error on healthy test rates: mean {sum(errs)/len(errs):.0f}%, worst {max(errs):.0f}% (from {len(errs)} rates only)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())