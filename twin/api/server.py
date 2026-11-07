"""Web API + dashboard for the digital twin.

  pip install -r requirements.txt
  python -m uvicorn twin.api.server:app --port 8000
  then open http://localhost:8000

Environment variables (optional): TWIN_TRACES (trace file), TWIN_CONFIG (config file).
"""
import json
import os
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..ingest.otlp_file import read_spans
from ..model.graph import build_model
from ..sim.engine import Simulation
from ..ai.client import get_client
from ..ai.explain import build_facts, explain
from ..ai.parse import CAN_MODEL, Unsupported, llm_parse, resolve, rules_parse

ROOT = Path(__file__).resolve().parents[2]
_real = ROOT / "sample-data" / "real_traces.jsonl"
TRACES = Path(os.getenv("TWIN_TRACES", _real if _real.exists() else ROOT / "sample-data" / "synthetic_traces.jsonl"))
CONFIG_PATH = Path(os.getenv("TWIN_CONFIG", ROOT / "twin-config.yaml"))

MODEL = build_model(read_spans(str(TRACES)))
with open(CONFIG_PATH, encoding="utf-8") as f:
    CONFIG = yaml.safe_load(f) or {}
ENTRY = Simulation(MODEL, CONFIG, 1).entry
SERVICES = list(MODEL["nodes"])
RESOURCES = sorted({dst for (_, dst) in MODEL["edges"] if dst not in MODEL["nodes"]})

app = FastAPI(title="Digital Twin")


class Scenario(BaseModel):
    rate: float = Field(20, gt=0, le=300)                  # requests per second
    slow: dict[str, float] = {}                            # {"postgresql": 1.7} = that part is 70% slower
    slots: dict[str, int] = {}                             # {"postgresql": 3} = DB pool size
    arrivals: Literal["regular", "poisson"] = "regular"    # regular = how k6 sends load
    duration: float = Field(30, ge=10, le=60)
    runs: int = Field(3, ge=1, le=5)


def _summarize(rs, rate, duration):
    n = len(rs)
    p95 = [r["p95_ms"] for r in rs]
    util = {}
    for r in rs:
        for key, v in r["util"].items():
            node = key.rsplit(" ", 1)[0]          # "orders CPU" -> "orders"
            util[node] = util.get(node, 0.0) + v / n
    detail = {}
    for r in rs:
        for node, d in r["detail"].items():
            acc = detail.setdefault(node, {k: 0.0 for k in d})
            for k, v in d.items():
                acc[k] += v / n
    backlog = sum(r["backlog"] for r in rs) / n
    mean_p95 = sum(p95) / n
    busiest = max(util, key=util.get) if util else None
    return {
        "p50_ms": sum(r["p50_ms"] for r in rs) / n,
        "p95_ms": mean_p95, "p95_min": min(p95), "p95_max": max(p95),
        "throughput": sum(r["throughput"] for r in rs) / n,
        "backlog": backlog,
        "overloaded": backlog > 0.05 * rate * (duration - 5.0) or mean_p95 > 2000,
        "util": util,
        "detail": detail,        # per component: average queue wait and time spent there, in ms
        "busiest": {"name": busiest, "util": util[busiest]} if busiest else None,
    }


def _run(rate, slow, slots, arrivals, duration, runs):
    cfg = deepcopy(CONFIG)
    for name, n in slots.items():
        cfg.setdefault("resources", {}).setdefault(name, {})["slots"] = n
    rs = [Simulation(MODEL, cfg, rate, duration, slow=slow, seed=i, arrivals=arrivals).run() for i in range(runs)]
    return _summarize(rs, rate, duration)


@lru_cache(maxsize=64)
def _baseline(rate, arrivals, duration, runs):
    return _run(rate, {}, {}, arrivals, duration, runs)


@app.get("/api/model")
def get_model():
    res_cfg = CONFIG.get("resources", {})
    return {
        "source": TRACES.name,
        "llm": get_client() is not None,
        "synthetic": "synthetic" in TRACES.name,
        "entry": ENTRY,
        "nodes": [{"name": n, "requests": d["requests"], "own_mean_ms": d["own_mean_ms"], "p95_ms": d["p95_ms"]}
                  for n, d in MODEL["nodes"].items()],
        "resources": [{"name": r, "slots": res_cfg.get(r, {}).get("slots")} for r in RESOURCES],
        "edges": [{"src": s, "dst": d, "calls_per_request": e["calls_per_request"], "mean_ms": e["mean_ms"]}
                  for (s, d), e in MODEL["edges"].items()],
    }


@app.post("/api/simulate")
def simulate(sc: Scenario):
    return _simulate(sc)


def _simulate(sc: Scenario):
    for name, factor in sc.slow.items():
        if name not in SERVICES + RESOURCES:
            raise HTTPException(422, f"unknown component: {name}")
        if not 0.1 <= factor <= 10:
            raise HTTPException(422, f"slowdown for {name} must be between 0.1 and 10")
    for name, n in sc.slots.items():
        if name not in RESOURCES:
            raise HTTPException(422, f"unknown resource: {name}")
        if not 1 <= n <= 100:
            raise HTTPException(422, f"slots for {name} must be between 1 and 100")
    slow = {k: v for k, v in sc.slow.items() if v != 1.0}
    default_slots = {r: CONFIG.get("resources", {}).get(r, {}).get("slots") for r in RESOURCES}
    slots = {k: v for k, v in sc.slots.items() if v != default_slots.get(k)}
    base = _baseline(sc.rate, sc.arrivals, sc.duration, sc.runs)
    changed = bool(slow or slots)
    scenario = _run(sc.rate, slow, slots, sc.arrivals, sc.duration, sc.runs) if changed else base
    effective_slots = {r: sc.slots.get(r, default_slots.get(r)) for r in RESOURCES}
    return {
        "params": {"rate": sc.rate, "slow": sc.slow, "slots": sc.slots, "arrivals": sc.arrivals},  # echoed back
        "settings": {"slots": effective_slots, "slow": slow},
        "changed": changed, "baseline": base, "scenario": scenario,
    }


@app.get("/api/validation")
def get_validation():
    custom = os.getenv("TWIN_VALIDATION")
    if not custom and TRACES.name not in ("real_traces.jsonl", "synthetic_traces.jsonl"):
        return {"tests": [], "unvalidated": True,
                "limits": ["This twin has not been checked against real load tests of this application yet. Treat its predictions as unverified."]}
    path = Path(custom) if custom else ROOT / "docs" / "validation.json"
    if not path.exists():
        return {"tests": [], "limits": []}
    return json.loads(path.read_text(encoding="utf-8"))


class Ask(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    rate: float = Field(20, gt=0, le=300)           # current traffic on the dashboard
    arrivals: Literal["regular", "poisson"] = "regular"


def _caveats(rate, scenario):
    val = get_validation()
    out = []
    if val.get("unvalidated"):
        out.append("This twin has not been checked against real load tests of this application, so treat these predictions as unverified.")
    limit = val.get("validated_max_rps")
    if limit and rate > limit:
        out.append(f"{rate:g} requests/s is above the range this twin was checked against the real app ({limit:g} requests/s).")
    top = scenario.get("busiest")
    if top and top["util"] >= 0.75 and val.get("near_saturation_note"):
        out.append(val["near_saturation_note"])
    return out


@app.post("/api/ask")
def ask(a: Ask):
    """Question in plain English -> structured scenario -> simulator -> plain-English explanation."""
    client = get_client()
    resources = [{"name": r, "slots": CONFIG.get("resources", {}).get(r, {}).get("slots")} for r in RESOURCES]
    parser, note, parsed = "rules", None, None
    if client:
        try:
            parsed = llm_parse(a.question, {"services": SERVICES, "resources": resources, "rate": a.rate}, client)
            parser = "ai"
        except Exception as e:
            note = f"AI unavailable ({type(e).__name__}); used the built-in rules instead."
    if parsed is None:
        parsed = rules_parse(a.question, SERVICES, resources)
    try:
        scenario, notes = resolve(parsed, a.rate, SERVICES, resources)
    except Unsupported as e:
        return {"supported": False, "reason": str(e), "parser": parser, "note": note}
    if not scenario["slow"] and not scenario["slots"] and scenario["rate"] == a.rate:
        return {"supported": False, "parser": parser, "note": note,
                "reason": "I could not find a change in that question. " + CAN_MODEL}
    sc = Scenario(rate=scenario["rate"], slow=scenario["slow"], slots=scenario["slots"], arrivals=a.arrivals)
    result = _simulate(sc)
    caveats = _caveats(sc.rate, result["scenario"])
    before = _baseline(a.rate, a.arrivals, sc.duration, sc.runs)     # the unchanged system at today's traffic
    facts = build_facts(a.question, sc.rate, sc.slow, sc.slots, result, caveats, current_rate=a.rate, before=before)
    text, source = explain(facts, client)
    return {"supported": True, "parser": parser, "note": note, "notes": notes,
            "interpreted": {"rate": sc.rate, "slow": sc.slow, "slots": sc.slots, "arrivals": sc.arrivals},
            "result": result, "explanation": text, "explanation_source": source, "caveats": caveats}


app.mount("/", StaticFiles(directory=str(ROOT / "dashboard"), html=True), name="dashboard")
