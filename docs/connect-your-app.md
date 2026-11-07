# Connect your own application

The twin only needs OpenTelemetry traces plus a small config file. It never touches your application's code.

## What your application must send (see also `contract.md`)

- Traces, with `service.name` set on every service.
- A **server span** for each request a service handles, and a **client span** for each outgoing call (HTTP, gRPC, database).
- Trace context passed between services, so a request is one trace across services. Standard auto-instrumentation does this.
- Database calls marked with `db.system` (older name) or `db.system.name` (newer name). Most instrumentation does this.

Things the twin does not understand yet: message queues (Kafka and similar), background jobs that have no incoming
request, and calls made in parallel (it assumes a service makes its calls one after another).

## Safety first

Traces can contain URLs, user ids and SQL text. Use a development or staging copy of your application, not production,
and never commit trace files from a real application to a public repository.

## 1. Start a Collector that saves traces

Docker Desktop must be running.

```powershell
cd collector
docker compose up -d
```

It listens on `localhost:4317` (gRPC) and `localhost:4318` (HTTP) and writes `collector\out\traces.jsonl`.

## 2. Make your application send traces to it

Set these environment variables in the window where you start your application, then start it the way you normally do.
Use a different `OTEL_SERVICE_NAME` for each service.

**Python (FastAPI, Flask, Django):**
```powershell
pip install opentelemetry-distro opentelemetry-exporter-otlp
opentelemetry-bootstrap -a install
$env:OTEL_SERVICE_NAME = "myapp"
$env:OTEL_TRACES_EXPORTER = "otlp"; $env:OTEL_METRICS_EXPORTER = "none"; $env:OTEL_LOGS_EXPORTER = "none"
$env:OTEL_EXPORTER_OTLP_PROTOCOL = "grpc"
$env:OTEL_EXPORTER_OTLP_ENDPOINT = "http://localhost:4317"
opentelemetry-instrument uvicorn app:app --port 3000      # or: opentelemetry-instrument python app.py
```

**Node.js:**
```powershell
npm install @opentelemetry/api @opentelemetry/auto-instrumentations-node
$env:OTEL_SERVICE_NAME = "myapp"
$env:OTEL_TRACES_EXPORTER = "otlp"; $env:OTEL_METRICS_EXPORTER = "none"; $env:OTEL_LOGS_EXPORTER = "none"
$env:OTEL_EXPORTER_OTLP_PROTOCOL = "http/protobuf"
$env:OTEL_EXPORTER_OTLP_ENDPOINT = "http://localhost:4318"
$env:NODE_OPTIONS = "--require @opentelemetry/auto-instrumentations-node/register"
node app.js
```

**Java:** download `opentelemetry-javaagent.jar` from the opentelemetry-java-instrumentation releases on GitHub.
```powershell
$env:OTEL_SERVICE_NAME = "myapp"
$env:OTEL_METRICS_EXPORTER = "none"; $env:OTEL_LOGS_EXPORTER = "none"
$env:OTEL_EXPORTER_OTLP_PROTOCOL = "grpc"
$env:OTEL_EXPORTER_OTLP_ENDPOINT = "http://localhost:4317"
java -javaagent:C:\path\to\opentelemetry-javaagent.jar -jar app.jar
```

Other languages (.NET, Go, Ruby, PHP): see the "Instrumentation" section of opentelemetry.io/docs.

If your application runs in Docker, use `http://host.docker.internal:4317` as the endpoint instead of `localhost`.

## 3. Send steady, low traffic for a minute

Low load matters: heavy load distorts the timings the twin learns from, and tracing itself can change behaviour at high load.

```powershell
k6 run -e URL=http://localhost:3000/your/endpoint -e RATE=10 -e DURATION=60s tools/generic_load.js
Start-Sleep 15
```

## 4. Check what the twin sees

```powershell
copy collector\out\traces.jsonl sample-data\myapp_traces.jsonl
python -m twin.cli sample-data\myapp_traces.jsonl
```

You should see your services and who calls whom. If the graph is empty or wrong, the traces are missing server or client
spans or trace context is not being passed between services. Fix that before going further.

## 5. Describe what traces cannot tell the twin

Copy `twin-config.example.yaml` to `twin-config-myapp.yaml` and fill in CPU limits, CPU time per request and database
pool sizes. Delete lines you do not know: the twin then shows "no capacity info" for that part. Leave
`client_overhead_ms` at 0 until you have load-test results to calibrate against.

## 6. Run the dashboard on your application

```powershell
$env:TWIN_TRACES = "sample-data\myapp_traces.jsonl"
$env:TWIN_CONFIG = "twin-config-myapp.yaml"
python -m uvicorn twin.api.server:app --port 8101
```

Open http://localhost:8101. The dashboard will say the twin has not been validated on this application, and every AI
answer carries the same warning.

## 7. Validate it (this is what makes the predictions mean something)

Run real load tests at several steady rates against your application, with tracing off and the application restarted
before each rate, save each as `sweep<RATE>.json` with `--summary-export`, then:

```powershell
python -m twin.compare sample-data\myapp_traces.jsonl --config twin-config-myapp.yaml --results path\to\results --calibrate 10
```

Until you have done this, treat every prediction as unverified.
