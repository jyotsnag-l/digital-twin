# Connecting Overmend (FastAPI + Celery workers, Docker Compose)

## What the twin can and cannot model today

| Part of Overmend | Twin support |
|---|---|
| API / control plane (FastAPI) and its PostgreSQL and Redis calls | Yes: request latency, database pool, CPU |
| Celery workers (recovery, sandbox, trust, GitHub) | **Not yet.** The twin does not understand queues or background jobs |
| React frontend | Not applicable (runs in the browser) |

Most of Overmend's work is background jobs, so for now the twin sees only the request side. A later step is to teach
it Celery: tasks waiting in a queue and a worker pool of fixed size is exactly the kind of system a simulator models well.
That should be built from real Overmend traces, not guessed.

## Safety

Use a branch, a test GitHub repository and dummy tokens. Traces contain URLs (including repository names) and database
statement text. Never commit `otel/out/` or any trace file from Overmend to a public repository.

## Phase 1: trace the API only

1. **Add the Collector files.** In the Overmend repo, create `otel/` and copy in
   `examples/overmend/otel-collector.yaml` (as `otel/otel-collector.yaml`). Copy `examples/overmend/docker-compose.otel.yml`
   next to your `docker-compose.yml`. Add `otel/out/` to `.gitignore`.
2. **Install the OpenTelemetry packages in the API image.** In the API's Dockerfile, after the line that installs your
   requirements, add:
   ```
   RUN pip install opentelemetry-distro opentelemetry-exporter-otlp && opentelemetry-bootstrap -a install
   ```
3. **Edit `docker-compose.otel.yml`:** put your real API service name and start command where it says CHANGE. Avoid
   `--reload` (auto-reload breaks instrumentation). If you use gunicorn with several workers, tell me, it needs an extra hook.
4. **Start it:**
   ```
   docker compose -f docker-compose.yml -f docker-compose.otel.yml up -d --build
   docker compose logs otel-collector --tail 20
   ```
5. **Send steady, gentle load to a cheap, read-only endpoint** (not one that starts a recovery job, which would call
   GitHub and the AI model). From the digital-twin folder:
   ```
   k6 run -e URL=http://localhost:8000/<your-endpoint> -e RATE=5 -e DURATION=60s tools/generic_load.js
   ```
   The collector log should show lines about received traces.
6. **Load it into the twin:**
   ```
   copy <overmend-repo>\otel\out\traces.jsonl sample-data\overmend_traces.jsonl
   python -m twin.cli sample-data\overmend_traces.jsonl
   ```
   Expect `overmend-api -> postgresql` and possibly `redis`. Send me the output.

## Phase 2: config and dashboard

Copy `twin-config.example.yaml` to `twin-config-overmend.yaml`. Set `overmend-api` (use the exact name the previous step
printed), its CPU limit, the database pool size (if you use SQLAlchemy, check `pool_size` and `max_overflow`), and delete
any line you do not know. Then:

```
$env:TWIN_TRACES = "sample-data\overmend_traces.jsonl"
$env:TWIN_CONFIG = "twin-config-overmend.yaml"
python -m uvicorn twin.api.server:app --port 8101
```

The dashboard will say the twin has not been validated on this application. Validate it with real load tests before
trusting any number (`docs/connect-your-app.md`, step 7).

## Phase 3 (not built yet): Celery workers

Needs support for queues and worker pools in the twin. Once Phase 1 works, send me a trace file that includes a worker
task and I will build it against the real span shapes, which differ between Celery and OpenTelemetry versions.
Note for later: Celery's default worker mode (prefork) needs OpenTelemetry started inside each worker process.