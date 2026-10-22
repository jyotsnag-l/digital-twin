# Telemetry contract v0.1

What an application must send for the twin to model it. If an app can't meet this, the twin can't
claim to model it. Keep this file honest.

## 1. Required: traces (OTLP)
- Every span carries `service.name` (which service produced it).
- Parent/child links are preserved across services (standard trace context propagation).
- **Server spans** (kind = SERVER) exist for each request a service receives.
- **Client spans** (kind = CLIENT) exist for each outgoing call. Database calls set `db.system`
  (e.g. `postgresql`). Calls to other services have a matching server span in the callee.
- Timestamps are real start/end times in nanoseconds.

From this the twin learns: the dependency graph, calls per request, and latency per service/edge.

## 2. Optional: metrics (not used yet)
CPU utilization, request rate, queue depth. Improves accuracy; planned for a later version.

## 3. NOT learnable from traces: supplied by config
Traces show how long things took, not how much a service can handle at once. These come from a
small config file (planned: `twin-config.yaml`):

    services:
      orders:  { replicas: 1, concurrency: 5 }   # how many requests it works on at once
      payments: { replicas: 1 }

## 4. Known limitations
- A server span's duration includes time spent waiting in a queue, not only real work. Under heavy
  load, measured latency overstates how long the work itself takes. Service times should be taken
  from low-load data.
- Assumes a service's downstream calls are made one after another (not in parallel).
- Only one trace format supported: Collector file export (JSON lines).
