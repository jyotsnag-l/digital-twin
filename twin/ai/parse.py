"""Turn a plain-English question into a structured what-if.

The language model only fills in a form (llm_parse). All arithmetic and checking is done in code (resolve),
and the simulator, not the model, produces every number.
"""
import re

from .client import MODEL


class Unsupported(Exception):
    """The question asks for something the twin cannot model."""


CAN_MODEL = "The twin can model: changing traffic, making a component slower, and changing a connection pool size."

SCENARIO_TOOL = {
    "name": "set_scenario",
    "description": "Record the what-if scenario described in the user's question.",
    "input_schema": {
        "type": "object",
        "properties": {
            "traffic_multiplier": {"type": "number",
                                   "description": "Traffic relative to the current level (2 = doubles, 0.5 = halves). Omit if not mentioned."},
            "traffic_rps": {"type": "number", "description": "Absolute traffic in requests per second, only if the question states one."},
            "slowdowns": {"type": "array", "items": {"type": "object", "properties": {
                "component": {"type": "string", "description": "Exact component name"},
                "percent": {"type": "number", "description": "How much slower, in percent. 70 = 70% slower; '2x slower' = 100."}},
                "required": ["component", "percent"]}},
            "pool_sizes": {"type": "array", "items": {"type": "object", "properties": {
                "resource": {"type": "string", "description": "Exact resource name"},
                "size": {"type": "integer", "description": "New absolute pool size"},
                "delta": {"type": "integer", "description": "Change versus the current pool size, e.g. 2 for 'two more'"}},
                "required": ["resource"]}},
            "unsupported_reason": {"type": "string",
                                   "description": "Set ONLY if the question asks for something the twin cannot model; say briefly why."},
        },
    },
}


def _system(context):
    res = ", ".join(f"{r['name']} (pool of {r['slots']})" if r.get("slots") else r["name"] for r in context["resources"])
    return (
        "You translate questions about a software system into a structured what-if scenario by calling the "
        "set_scenario tool. You do not compute or predict anything yourself.\n"
        f"Components that can be slowed down: {', '.join(context['services'])}. Shared resources: {res}.\n"
        f"Current traffic: {context['rate']:g} requests per second.\n"
        f"{CAN_MODEL} If the question asks about anything else (a component failing or going down, adding replicas "
        "or servers, network latency, code changes, costs), set unsupported_reason and nothing else.\n"
        "Map synonyms to the exact names above (for example 'DB' or 'database' means the database resource). "
        "Call the tool exactly once."
    )


def llm_parse(question, context, client):
    msg = client.messages.create(
        model=MODEL, max_tokens=600, system=_system(context),
        tools=[SCENARIO_TOOL], tool_choice={"type": "tool", "name": "set_scenario"},
        messages=[{"role": "user", "content": question}],
    )
    for block in msg.content:
        if getattr(block, "type", "") == "tool_use" and block.name == "set_scenario":
            return dict(block.input)
    raise ValueError("the model did not return a scenario")


# ---------- built-in fallback: simple patterns, used when no API key is set ----------
_SYN = {"db": "postgres", "database": "postgres", "postgres": "postgres", "postgresql": "postgres", "sql": "postgres"}
_NUM = r"(\d+(?:\.\d+)?)"


def _component(word, names):
    w = word.lower()
    for n in names:
        if w == n.lower():
            return n
    key = _SYN.get(w)
    if key:
        for n in names:
            if key in n.lower():
                return n
    return None


def _nearest_component(text, pos, names):
    for m in reversed(list(re.finditer(r"[a-z]+", text[max(0, pos - 45):pos]))):
        c = _component(m.group(), names)
        if c:
            return c
    for m in re.finditer(r"[a-z]+", text):
        c = _component(m.group(), names)
        if c:
            return c
    return None


def rules_parse(question, services, resources):
    text = question.lower()
    names = services + [r["name"] for r in resources]
    if re.search(r"\b(down|outage|crash\w*|fail\w*|replicas?|scale out|autoscal\w*)\b|network latency", text):
        return {"unsupported_reason": "Failures, replicas and network latency are not modelled yet. " + CAN_MODEL}
    if re.search(r"\bfaster\b|\bspeed(?:s|ed)? up\b", text):
        return {"unsupported_reason": "The dashboard models slowdowns only, not speedups. " + CAN_MODEL}
    out = {"slowdowns": [], "pool_sizes": []}
    # slowdowns: "70% slower", "2x slower", "twice as slow"
    for m in list(re.finditer(_NUM + r"\s*%\s*slower", text)):
        comp = _nearest_component(text, m.start(), names)
        if not comp:
            return {"unsupported_reason": "Say which component should be slower."}
        out["slowdowns"].append({"component": comp, "percent": float(m.group(1))})
        text = text[:m.start()] + " " * (m.end() - m.start()) + text[m.end():]
    for m in list(re.finditer(_NUM + r"\s*(?:x|×|times)\s*slower|twice as slow", text)):
        comp = _nearest_component(text, m.start(), names)
        if not comp:
            return {"unsupported_reason": "Say which component should be slower."}
        times = float(m.group(1)) if m.group(1) else 2.0
        out["slowdowns"].append({"component": comp, "percent": (times - 1) * 100})
        text = text[:m.start()] + " " * (m.end() - m.start()) + text[m.end():]
    # pool size: "pool of 3", "pool size 1", "3 connections"
    m = re.search(r"pool(?: size)?\s*(?:of|to|=|is|at)?\s*(\d+)", text) or re.search(r"(\d+)\s*(?:connections|slots)", text)
    if m and resources:
        res = next((r["name"] for r in resources if _component("postgres" if "db" in text or "database" in text else "", [r["name"]])), resources[0]["name"])
        out["pool_sizes"].append({"resource": res, "size": int(m.group(1))})
        text = text[:m.start()] + " " * (m.end() - m.start()) + text[m.end():]
    # traffic
    m = re.search(_NUM + r"\s*(?:rps|req/s|requests?\s*(?:per|/)\s*(?:s|sec|second)|per second)", text)
    if m:
        out["traffic_rps"] = float(m.group(1))
    else:
        m = re.search(_NUM + r"\s*(?:x|×|times)\b", text)
        if m and re.search(r"traffic|load|requests|users", text):
            out["traffic_multiplier"] = float(m.group(1))
        elif re.search(r"\bdoubl\w*", text):
            out["traffic_multiplier"] = 2.0
        elif re.search(r"\btripl\w*", text):
            out["traffic_multiplier"] = 3.0
        elif re.search(r"\bhalf\b|\bhalve\w*", text):
            out["traffic_multiplier"] = 0.5
    return out


def resolve(parsed, current_rate, services, resources, max_rate=150.0, max_slow=5.0, max_slots=10):
    """Validate a parsed scenario and do the arithmetic. Returns ({rate, slow, slots}, notes)."""
    if parsed.get("unsupported_reason"):
        raise Unsupported(parsed["unsupported_reason"])
    names = services + [r["name"] for r in resources]
    lower = {n.lower(): n for n in names}
    defaults = {r["name"]: r.get("slots") for r in resources}
    notes = []

    rate = current_rate
    if parsed.get("traffic_rps"):
        rate = float(parsed["traffic_rps"])
    elif parsed.get("traffic_multiplier"):
        rate = current_rate * float(parsed["traffic_multiplier"])
    if rate <= 0:
        raise Unsupported("Traffic must be above zero.")
    if rate > max_rate:
        notes.append(f"Traffic limited to {max_rate:g} requests/s.")
        rate = max_rate
    rate = round(rate, 1)

    slow = {}
    for s in parsed.get("slowdowns") or []:
        name = lower.get(str(s.get("component", "")).lower())
        if not name:
            raise Unsupported(f"Unknown component '{s.get('component')}'. Known: {', '.join(names)}.")
        percent = float(s["percent"])
        if percent < 0:
            raise Unsupported("The dashboard models slowdowns only, not speedups.")
        factor = 1 + percent / 100
        if factor > max_slow:
            notes.append(f"Slowdown of {name} limited to ×{max_slow:g}.")
            factor = max_slow
        if factor != 1:
            slow[name] = round(factor, 2)

    slots = {}
    for p in parsed.get("pool_sizes") or []:
        name = lower.get(str(p.get("resource", "")).lower())
        if not name or not defaults.get(name):
            raise Unsupported(f"'{p.get('resource')}' is not a pool the twin knows the size of.")
        if p.get("size") is not None:
            size = int(p["size"])
        elif p.get("delta") is not None:
            size = defaults[name] + int(p["delta"])
        else:
            continue
        size = max(1, min(size, max_slots))
        if size != defaults[name]:
            slots[name] = size
    return {"rate": rate, "slow": slow, "slots": slots}, notes
