"""Turn raw spans into a model: which service calls which, and how each service behaves."""
from collections import defaultdict

SERVER, CLIENT = 2, 3


def percentile(values: list[float], p: float) -> float:
    s = sorted(values)
    if not s:
        return 0.0
    k = (len(s) - 1) * p / 100
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def build_model(spans):
    by_key = {(s.trace_id, s.span_id): s for s in spans}
    children = defaultdict(list)
    for s in spans:
        children[(s.trace_id, s.parent_id)].append(s)

    def server_ancestor(s):
        cur = by_key.get((s.trace_id, s.parent_id))
        while cur is not None:
            if cur.kind == SERVER:
                return cur
            cur = by_key.get((cur.trace_id, cur.parent_id))
        return None

    # 1) Edges: every outgoing call (client span) is an arrow from caller to callee.
    edge_calls = defaultdict(list)
    waiting = defaultdict(float)  # time a request spends waiting on things it called
    for s in spans:
        if s.kind != CLIENT:
            continue
        caller = server_ancestor(s)
        if caller is None:
            continue
        if s.attrs.get("db.system"):                       # database call
            dst = str(s.attrs["db.system"])
        else:                                              # call to another service
            servers = [c for c in children[(s.trace_id, s.span_id)] if c.kind == SERVER]
            dst = servers[0].service if servers else str(
                s.attrs.get("server.address") or s.attrs.get("net.peer.name") or "external")
        edge_calls[(s.service, dst)].append(s.duration_ms)
        waiting[(caller.trace_id, caller.span_id)] += s.duration_ms

    # 2) Nodes: behaviour of each service, from requests it received (server spans).
    by_service = defaultdict(list)
    for s in spans:
        if s.kind == SERVER:
            by_service[s.service].append(s)

    nodes = {}
    for svc, lst in by_service.items():
        durs = [s.duration_ms for s in lst]
        own = [max(s.duration_ms - waiting.get((s.trace_id, s.span_id), 0.0), 0.0) for s in lst]
        starts = [s.start_ns for s in lst]
        span_s = (max(starts) - min(starts)) / 1e9
        nodes[svc] = {
            "requests": len(lst),
            "rate_per_s": (len(lst) - 1) / span_s if len(lst) > 1 and span_s > 0 else None,
            "p50_ms": percentile(durs, 50),
            "p95_ms": percentile(durs, 95),
            "own_mean_ms": sum(own) / len(own),   # time spent in the service itself, not waiting on others
            "errors": sum(1 for s in lst if s.error),
        }

    edges = {}
    for (src, dst), durs in edge_calls.items():
        reqs = nodes.get(src, {}).get("requests")
        edges[(src, dst)] = {
            "calls": len(durs),
            "calls_per_request": len(durs) / reqs if reqs else None,
            "mean_ms": sum(durs) / len(durs),
            "p95_ms": percentile(durs, 95),
        }
    return {"nodes": nodes, "edges": edges}
