# Validation report: how accurate is the twin?

Everything below was measured on one machine (Windows, Docker Desktop) against the demo app in `twin-demo-app`:
gateway → orders → (PostgreSQL, payments), each Python service limited to 0.5 CPU, database pool of 5 by default.
Load came from k6 (`constant-arrival-rate`, 40 s per rate). Unless stated otherwise: OpenTelemetry tracing **off**,
containers freshly recreated before each rate, 15 s warm-up. The twin ran 5 simulations of 60 s per point.
Accuracy targets were written down before the runs. Each real data point is a single run, so treat differences of a
few percent as noise.

## 1. Healthy range, normal database

The twin is calibrated at 20 rps only to set a fixed client overhead (network, load tool), then tested at higher rates.

| rps | Real p95 | Twin p95 | Error |
|---|---|---|---|
| 40 | 86 ms | 88 ms | +3% |
| 50 | 83 ms | 88 ms | +5% |
| 60 | 3.1 s (overloaded) | 89 ms | **missed** |

Real latency is flat at about 83–86 ms from 20 to 50 rps, so a constant guess would score about the same.
This test shows no large bias in the healthy range; it does not show predictive skill. At 60 rps the real app was
past its limit and the twin did not notice.

## 2. Database 70% slower, first attempt: failed

Pool of 1, so the database is a real bottleneck. Target: within ±25% at all six points. Result: **2 of 6**.

| Case | Real p95 | Twin p95 | Error |
|---|---|---|---|
| 20 rps, normal DB | 83 ms | 95 ms | +14% |
| 30 rps, normal DB | 85 ms | 100 ms | +18% |
| 40 rps, normal DB | 86 ms | 110 ms | +28% |
| 20 rps, DB slowed | 94 ms | 134 ms | +43% |
| 30 rps, DB slowed | 95 ms | 184 ms | +94% |
| 40 rps, DB slowed | 534 ms | 346 ms | −35% |

The twin overpredicted how much a slow database hurts at low load, and underpredicted it near saturation.

**Likely cause of the overprediction:** the twin sent requests at random intervals, while k6 sends them evenly spaced.
Random arrivals bunch up and form queues even at low utilization. At 20 rps the twin's database pool was only 25% busy
yet its p95 already rose, while the real app did not move. This was a hypothesis; the next test checked it.

## 3. Database 40% slower, new points after the fix: passed

After adding an evenly spaced arrival option that matches k6. Pool of 1, new rates the twin had not been tuned on.
Target: ±25% at all three points.

| rps | Real p95 | Twin p95 | Error |
|---|---|---|---|
| 25 | 88 ms | 96 ms | +9% |
| 35 | 89 ms | 99 ms | +11% |
| 45 | 97 ms | 114 ms | +18% |

Passed, with caveats: the twin runs consistently high, and real latency moves little in this range, so a flat guess of
90 ms would also have been within 8%. Correct lesson: the fix removed a large bias; it did not prove predictive power.

## 4. Database 70% slower near saturation: failed

Pool of 1, database about 21.6 ms per request, so capacity is roughly 46 requests/s. Target: ±25% at 35 rps, within a
factor of 2 at 40 and 43 rps (near saturation, small timing differences become large latency differences).

| rps | Real p95 | Twin p95 | Result |
|---|---|---|---|
| 35 | 98 ms | 115 ms | +17%, pass |
| 40 | 435 ms | 151 ms | real is 2.9× the twin, **fail** |
| 43 | 2,034 ms | 204 ms | real is 10× the twin, **fail** |

The real app was fine at 35, hurt at 40 and nearly overloaded at 43 (35 requests never started). The twin showed the
database pool at 75%, 86% and 91% busy: it flagged the right rates as risky but badly underestimated the latency.
An earlier run at 40 rps gave 534 ms, so the real behaviour is repeatable.

**Likely cause (untested):** the twin takes the time a request holds a database slot from the database spans in the
traces. Work inside that slot which is not traced, such as the commit or connection handoff, makes the twin's capacity
too optimistic. A cheap check would be to trace the commit separately.

## 5. CPU throttling cliff: missed

With tracing off: 20, 40 and 50 rps were healthy (p95 83–86 ms). At 60 rps p95 was 3.1 s. The twin, using a smooth
CPU model, predicted about 89 ms. Docker enforces a CPU limit in 100 ms windows: a service that uses its allowance early
in a window is frozen for the rest of it. The counter `throttled_usec` showed it:

| rps | Orders frozen by CPU limit | p95 |
|---|---|---|
| 20 | 0 ms | 86 ms |
| 40 | 10 ms | 86 ms |
| 50 | 181 ms | 83 ms |
| 60 | 47,034 ms | 3.1 s |

Orders averaged only about 45% of its CPU allowance at 60 rps. The twin's formula, allowance ÷ CPU per request, put
capacity near 80 rps, about 40–60% above where the real app broke. CPU per request fell as load rose (7.9 ms at 20 rps,
6.3 ms at 50 rps), so healthy-state averages cannot predict the cliff.

## Other findings

**Tracing overhead.** With OpenTelemetry tracing on, the demo app collapsed at about 50 rps in every run known to have tracing on
(for example p95 30.5 s and 21.7% failures on freshly started, warmed-up containers). With tracing off, the same rate was
healthy in 6 runs, including 3 fresh restarts and a second run on the same containers. Removing the CPU limit (2 CPUs instead of 0.5, tracing on) also gave
p95 91 ms at 50 rps, though 2.6% of requests failed, probably a start-up effect that was not confirmed. So the telemetry feeding a twin can change the system it measures. The mechanism (creating spans versus
exporting them in batches) was not isolated.
One sweep labelled "tracing off" collapsed at 50 rps. Tracing was probably back on for that run (the flag was not
checked), but this was not confirmed, so this inconsistency is unresolved.

**Test hygiene.** Back-to-back runs contaminated each other once a service collapsed, so every real point uses freshly
restarted containers. An early capacity estimate came from a single CPU reading and was wrong; averaging several
readings gave a different picture. Several conclusions were revised after better measurements, and the record above
reflects the corrected ones.

## What this does and does not show

- The twin rebuilds the service graph and per-service timing from traces, and predicts latency well in the healthy range.
- It correctly points at the database pool as the busy resource when the pool is the limit.
- It does **not** predict latency near saturation, and it does **not** model CPU throttling, which in this app was the
  real limit.
- Evidence is one app, one machine, single runs per point.
