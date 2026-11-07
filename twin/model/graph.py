"""Turn raw spans into a model: which service calls which, and how each service behaves."""
from collections import defaultdict
from urllib.parse import urlparse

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
        """The request (server span) this call belongs to, looking only inside the same service.
        Stopping at the service boundary keeps background work (e.g. a queue worker) from being
        counted as part of the request that merely queued it."""
        cur = by_key.get((s.trace_id, s.parent_id))
        while cur is not None and cur.service == s.service:
            if cur.kind == SERVER:
                return cur
            cur = by_key.get((cur.trace_id, cur.parent_id))
        return None

    # 1) Edges: every outgoing call (client span) is an arrow from caller to callee.
    edge_calls = defaultdict(list)   # (src, dst) -> [(duration_ms, offset_ms_after_request_start)]
    waiting = defaultdict(float)     # time a request spends waiting on things it called
    for s in spans:
        if s.kind != CLIENT:
            continue
        caller = server_ancestor(s)
        if caller is None:
            continue
        db = s.attrs.get("db.system") or s.attrs.get("db.system.name")   # older / newer OpenTelemetry names
        if db:                                             # database call
            dst = str(db)
        else:                                              # call to another service
            servers = [c for c in children[(s.trace_id, s.span_id)] if c.kind == SERVER]
            host = (s.attrs.get("server.address") or s.attrs.get("net.peer.name")
                    or urlparse(str(s.attrs.get("http.url") or s.attrs.get("url.full") or "")).hostname)
            dst = servers[0].service if servers else (host or "external")
        offset = (s.start_ns - caller.start_ns) / 1e6
        edge_calls[(s.service, dst)].append((s.duration_ms, offset))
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
            "own_samples_ms": own,                # real measured values, the simulator draws from these
            "errors": sum(1 for s in lst if s.error),
        }

    edges = {}
    for (src, dst), calls in edge_calls.items():
        durs = [c[0] for c in calls]
        offs = [c[1] for c in calls]
        reqs = nodes.get(src, {}).get("requests")
        edges[(src, dst)] = {
            "calls": len(durs),
            "calls_per_request": len(durs) / reqs if reqs else None,
            "mean_ms": sum(durs) / len(durs),
            "p95_ms": percentile(durs, 95),
            "samples_ms": durs,
            "mean_offset_ms": sum(offs) / len(offs),   # roughly when in the request this call happens
        }
    return {"nodes": nodes, "edges": edges}