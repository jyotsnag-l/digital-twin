"""Discrete-event simulation of the modelled application.

Each simulated request walks the dependency graph. Time only moves when something takes time
(own work, a database slot, a downstream call), and requests queue when a resource is busy.
"""
import random
from collections import defaultdict

import simpy

from ..model.graph import percentile


class CpuQuota:
    """A container's CPU limit as a prepaid allowance that refills continuously.

    Idle service: allowance is full, requests run at full speed (no waiting).
    Overloaded service: allowance runs dry, requests wait for the refill, so throughput is capped
    at cpu_limit / cpu_seconds_per_request.
    """

    def __init__(self, env, cpu_limit, period=0.1, tick=0.005):
        self.env, self.rate, self.tick = env, cpu_limit, tick
        self.cap = cpu_limit * period
        self.bucket = simpy.Container(env, capacity=self.cap, init=self.cap)
        self.used = 0.0
        env.process(self._refill())

    def _refill(self):
        while True:
            yield self.env.timeout(self.tick)
            add = min(self.rate * self.tick, self.bucket.capacity - self.bucket.level)
            if add > 0:
                yield self.bucket.put(add)

    def spend(self, cpu_s):
        self.used += cpu_s
        while cpu_s > 1e-12:
            take = min(cpu_s, self.cap)
            yield self.bucket.get(take)
            cpu_s -= take


class Simulation:
    def __init__(self, model, config, rate, duration_s=60.0, warmup_s=5.0, slow=None, seed=1, arrivals="poisson"):
        self.model, self.config = model, config
        self.rate, self.duration, self.warmup = rate, duration_s, warmup_s
        self.arrivals = arrivals        # "poisson" = random gaps (typical web traffic); "regular" = evenly spaced (what k6 constant-arrival-rate sends)
        self.slow = slow or {}          # what-if: {"postgresql": 1.7} = that part is 70% slower
        self.rng = random.Random(seed)
        self.env = simpy.Environment()
        nodes = model["nodes"]
        svc_cfg = config.get("services", {})

        self.cpu, self.cpu_s = {}, {}
        for svc in nodes:
            c = svc_cfg.get(svc, {})
            if c.get("cpu_limit") and c.get("cpu_ms"):
                self.cpu[svc] = CpuQuota(self.env, c["cpu_limit"])
                self.cpu_s[svc] = c["cpu_ms"] / 1000

        self.slots, self.res, self.res_busy = {}, {}, defaultdict(float)
        for (_, dst) in model["edges"]:
            if dst not in nodes and dst not in self.res:
                n = config.get("resources", {}).get(dst, {}).get("slots", 10**6)
                self.slots[dst] = n
                self.res[dst] = simpy.Resource(self.env, capacity=n)

        self.downstream = defaultdict(list)
        for (src, dst), e in model["edges"].items():
            self.downstream[src].append((e["mean_offset_ms"], dst, e))
        for k in self.downstream:
            self.downstream[k].sort(key=lambda x: x[0])
        called = {dst for (_, dst) in model["edges"] if dst in nodes}
        entries = [s for s in nodes if s not in called]
        self.entry = max(entries, key=lambda s: nodes[s]["requests"])

        self.lat_ms, self.offered, self.completed = [], 0, 0
        self.node_stats = defaultdict(lambda: defaultdict(float))   # service -> {n, queue, total}  (seconds)
        self.res_stats = defaultdict(lambda: defaultdict(float))    # resource -> {n, wait, hold}   (seconds)
        self.overhead_ms = config.get("client_overhead_ms", 0.0)

    def _count(self, cpr):
        base = int(cpr)
        return base + (1 if self.rng.random() < cpr - base else 0)

    def _visit(self, svc):
        t_in = self.env.now
        counted = t_in >= self.warmup
        cpu_wait = 0.0
        if svc in self.cpu:
            yield from self.cpu[svc].spend(self.cpu_s[svc])
            cpu_wait = self.env.now - t_in            # time spent waiting for CPU allowance
        own = self.rng.choice(self.model["nodes"][svc]["own_samples_ms"]) * self.slow.get(svc, 1.0)
        yield self.env.timeout(own / 1000)
        for _, dst, e in self.downstream[svc]:
            calls = self._count(e["calls_per_request"] or 1.0)
            if dst in self.model["nodes"]:
                for _ in range(calls):
                    yield from self._visit(dst)
            elif calls:
                hold = sum(self.rng.choice(e["samples_ms"]) for _ in range(calls))
                hold = hold * self.slow.get(dst, 1.0) / 1000
                t_req = self.env.now
                with self.res[dst].request() as req:
                    yield req
                    wait = self.env.now - t_req
                    self.res_busy[dst] += hold
                    yield self.env.timeout(hold)
                if counted:
                    st = self.res_stats[dst]
                    st["n"] += 1
                    st["wait"] += wait
                    st["hold"] += hold
        if counted:
            st = self.node_stats[svc]
            st["n"] += 1
            st["queue"] += cpu_wait
            st["total"] += self.env.now - t_in

    def _request(self):
        t0 = self.env.now
        counted = t0 >= self.warmup
        self.offered += counted
        yield from self._visit(self.entry)
        if counted:
            self.completed += 1
            self.lat_ms.append((self.env.now - t0) * 1000 + self.overhead_ms)

    def _arrivals(self):
        while True:
            gap = 1.0 / self.rate if self.arrivals == "regular" else self.rng.expovariate(self.rate)
            yield self.env.timeout(gap)
            self.env.process(self._request())

    def run(self):
        self.env.process(self._arrivals())
        self.env.run(until=self.duration)
        window = self.duration - self.warmup
        util = {f"{s} CPU": q.used / (q.rate * self.duration) for s, q in self.cpu.items()}
        util.update({f"{n} pool": b / (self.slots[n] * self.duration) for n, b in self.res_busy.items()})
        detail = {}
        for svc, st in self.node_stats.items():
            n = st["n"] or 1
            detail[svc] = {"queue_ms": st["queue"] / n * 1000, "total_ms": st["total"] / n * 1000}
        for name, st in self.res_stats.items():
            n = st["n"] or 1
            detail[name] = {"queue_ms": st["wait"] / n * 1000, "total_ms": (st["wait"] + st["hold"]) / n * 1000}
        return {
            "detail": detail,
            "p50_ms": percentile(self.lat_ms, 50),
            "p95_ms": percentile(self.lat_ms, 95),
            "p99_ms": percentile(self.lat_ms, 99),
            "throughput": self.completed / window,
            "backlog": self.offered - self.completed,   # requests still stuck at the end = overload
            "util": util,
        }