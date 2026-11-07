"""Explain simulator output in plain language.

The language model may only reword numbers the simulator produced. Its answer is rejected, and a fixed
template used instead, if it contains any number that is not in the simulator's output.
"""
import json
import re

from .client import MODEL


def fmt_ms(v):
    return f"{v / 1000:.1f} s" if v >= 2000 else f"{round(v)} ms"


def _summ(s):
    return {"median_latency_ms": round(s["p50_ms"]), "p95_latency_ms": round(s["p95_ms"]),
            "requests_served_per_s": round(s["throughput"], 1), "requests_stuck_at_end": round(s["backlog"]),
            "overloaded": s["overloaded"]}


def build_facts(question, rate, slow, slots, result, caveats, current_rate=None, before=None):
    scn, base = result["scenario"], result["baseline"]
    top = scn["busiest"]
    facts = {
        "question": question,
        "scenario": {"traffic_requests_per_s": rate,
                     "current_traffic_requests_per_s": current_rate,
                     "slowdown_factor": slow,
                     "slowdown_percent": {k: round((v - 1) * 100) for k, v in slow.items()},
                     "pool_sizes": slots},
        "baseline_at_same_traffic": _summ(base),
        "predicted": {**_summ(scn),
                      "busiest_component": {"name": top["name"], "busy_percent": round(top["util"] * 100)} if top else None,
                      "busy_percent_by_component": {k: round(v * 100) for k, v in scn["util"].items()}},
        "caveats": caveats,
    }
    if before is not None and current_rate is not None and current_rate != rate:
        facts["unchanged_system_at_current_traffic"] = _summ(before)   # what it looks like now, before the change
    return facts


def template_explanation(f):
    sc, p, b = f["scenario"], f["predicted"], f["baseline_at_same_traffic"]
    changes = [f"{k} {v}% slower" for k, v in sc["slowdown_percent"].items()]
    changes += [f"{k} pool of {v}" for k, v in sc["pool_sizes"].items()]
    with_ = f", with {' and '.join(changes)}," if changes else ""
    s = f"At {sc['traffic_requests_per_s']:g} requests/s{with_} the twin predicts a p95 latency of {fmt_ms(p['p95_latency_ms'])}"
    now = f.get("unchanged_system_at_current_traffic")
    if now:
        s += f" (now, at {sc['current_traffic_requests_per_s']:g} requests/s: {fmt_ms(now['p95_latency_ms'])}). "
    else:
        s += f" (unchanged system: {fmt_ms(b['p95_latency_ms'])}). "
    top = p["busiest_component"]
    if p["overloaded"]:
        s += "The system is overloaded: requests arrive faster than they are served, so queues keep growing. "
    elif top and top["busy_percent"] >= 85:
        s += f"{top['name']} is {top['busy_percent']}% busy, close to its limit. "
    elif top and top["busy_percent"] >= 60:
        s += f"{top['name']} is {top['busy_percent']}% busy, which leaves limited headroom. "
    elif top:
        s += f"The busiest component, {top['name']}, is {top['busy_percent']}% busy, so nothing is close to its limit. "
    return (s + " ".join(f["caveats"])).strip()


def _numbers(obj):
    out = set()

    def walk(x):
        if isinstance(x, bool) or x is None:
            return
        if isinstance(x, (int, float)):
            out.add(float(x))
        elif isinstance(x, str):
            out.update(float(m) for m in re.findall(r"\d+(?:\.\d+)?", x))
        elif isinstance(x, dict):
            for k, v in x.items():
                walk(k)
                walk(v)
        elif isinstance(x, (list, tuple)):
            for v in x:
                walk(v)
    walk(obj)
    return out


def numbers_ok(text, facts):
    """True if every number in `text` is one of the simulator's numbers (rounded, or ms shown as seconds)."""
    allowed = set()
    for a in _numbers(facts):
        for d in (0, 1, 2):
            allowed.add(round(a, d))
            if a >= 100:
                allowed.add(round(a / 1000, d + 1))
    return all(any(abs(float(n) - a) < 1e-9 for a in allowed) for n in re.findall(r"\d+(?:\.\d+)?", text))


EXPLAIN_SYSTEM = (
    "You explain the output of a software performance simulator to a developer. You get JSON facts. "
    "Answer the question in 2 to 4 plain sentences. Use only numbers that appear in the facts (you may show "
    "milliseconds as seconds). Do no new arithmetic and do not guess at causes beyond the facts. Always mention "
    "the caveats if there are any. If overloaded is true, say requests pile up faster than they are served. "
    "No bullet points, no headings."
)


def llm_explain(facts, client):
    msg = client.messages.create(model=MODEL, max_tokens=400, system=EXPLAIN_SYSTEM,
                                 messages=[{"role": "user", "content": json.dumps(facts)}])
    return "".join(getattr(b, "text", "") for b in msg.content if getattr(b, "type", "") == "text").strip()


def explain(facts, client):
    """Returns (text, source). source says whether the AI wording was used."""
    if client is None:
        return template_explanation(facts), "template"
    try:
        text = llm_explain(facts, client)
    except Exception as e:
        return template_explanation(facts), f"template (AI unavailable: {type(e).__name__})"
    if text and numbers_ok(text, facts):
        return text, "ai"
    return template_explanation(facts), "template (the AI's wording contained numbers the simulator did not produce, so it was not used)"
