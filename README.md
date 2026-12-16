# ReliAI

[![CI](https://github.com/Ayushsingh2512/reliai/actions/workflows/ci.yml/badge.svg)](https://github.com/Ayushsingh2512/reliai/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

ReliAI is a B.Tech CSE major project for automated incident detection, root
cause analysis, and reliability management. The full project monitors a
controlled microservice environment, correlates logs, metrics, and traces into
incidents, presents evidence-grounded LLM diagnoses and human-approved
remediation, and compares threshold-only detection with hybrid correlation.

The workbench covers a synthetic S1 investigation and detection from collected
order-service signals. It includes an incident timeline, comments, remediation
review, and monitoring views for services, metrics, logs, and dependencies.
The roadmap below tracks acceptance against the approved architecture and
evaluation plan.

## Start the local demo

Install Docker Desktop with the Linux engine and start it. From Windows Explorer
you can double-click [Start-ReliAI.bat](Start-ReliAI.bat) (and [Stop-ReliAI.bat](Stop-ReliAI.bat) to shut down): it creates `.env` from `.env.example`, launches all services including Celery workers, waits for database health, and opens http://localhost:5173.

Or run manually from PowerShell (`docker info` should show a Server section):

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
docker compose --profile jobs up --build -d --wait --wait-timeout 240
docker compose ps
Invoke-RestMethod http://localhost:8001/health/db
```

The API runs Alembic migrations on startup. Wait for the database health
request to succeed before opening the workbench. If startup fails, inspect
`docker compose logs --tail 100 backend frontend postgres`.

| Service | Local address |
| --- | --- |
| Incident workbench | [localhost:5173](http://localhost:5173) |
| FastAPI documentation | [localhost:8001/docs](http://localhost:8001/docs) |
| PostgreSQL / Redis | Ports 5433 / 6380 |
| Demo gateway / user / order services | Ports 8080 / 8081 / 8082 |
| Prometheus | [localhost:9090](http://localhost:9090) |

### Local settings

| Setting | Purpose |
| --- | --- |
| `ENVIRONMENT=development` and `DEMO_ENABLED=true` | Enable the synthetic sample endpoints for signed-in users. |
| `AUTOMATIC_DETECTION_ENABLED=true` | Enable the order-service HTTP 5xx rule in the signal collector. |
| `DETECTION_MODE=THRESHOLD_ONLY` | Use the operational S1 rule. `HYBRID_CORRELATION` also evaluates Prometheus peer signals, rolling anomalies, and topology for HTTP 5xx. |
| `JWT_SECRET_KEY` | Signs local access tokens. The example value is for isolated local use. |
| `DATABASE_URL` | Compose supplies the internal PostgreSQL URL. The example points to port 5433 for host-side commands. |
| `CHAOS_TOKEN` | Shared between the collector and the demo order service. The example is sufficient locally. |
| `INGEST_API_KEY`, `INGEST_API_KEY_HASH` | Key sent by OpenTelemetry Collector and matching SHA-256 digest checked by FastAPI. The example values are for local demos. |
| `REDIS_URL` | Redis log buffer connection. Compose sets the container URL. |
| `AI_MOCK_MODE=true` | Enable the deterministic mock provider. |
| `LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY` | Configure live Gemini diagnosis with a model that supports structured output on your account. |
| `TEST_DATABASE_URL` | Optional host-side test override. Use a disposable database whose name ends in `_test`. |

The offline and mock workflows need no LLM API key. The workbench labels
offline, mock, and live results. A diagnosis stores its original mode with the
incident. Create a second sample to demonstrate another mode. Links in the
result point to the stored evidence records. Live mode sends the selected
incident title and linked demo evidence to the configured Gemini model.
Vite proxies `/api` to FastAPI.
Compose sets `RELIAI_API_TARGET` to the backend container. Host-side Vite
defaults to `http://localhost:8001`.

Stop the stack with `docker compose down`. The named PostgreSQL volume
retains the saved investigations.

## Walk through the viva demo

1. Open the workbench and create a local account (assigned the standard `user`
   role), or sign in with the bootstrapped local engineer account from `.env`
   (`engineer@reliai.local` / `EngineerLocal123!`). You can also provision an
   `engineer` or `admin` account anytime with `python scripts/create_user.py`.
2. Select **Create S1 sample**. ReliAI stores an incident, a metric snapshot
   showing 40 failed requests out of 100, and an HTTP 500 log snapshot.
3. Review **Incident evidence**, then select **Run baseline analysis**.
4. Explain the application-level error hypothesis, its two evidence citations,
   and the suggested investigation. The 70% is the evaluation plan's
   fixed rule confidence and has no statistical calibration.
5. Sign out, sign back in, and reopen the sample to show that the result
   was saved in PostgreSQL.
6. In a second sample, select **Mock provider** and analyze the fixture. Open
   **Remediation review** to show the pending recommendation. Signed in as an
   `engineer` or `admin` (such as `engineer@reliai.local`), approve or reject it,
   and resolve incidents via **Resolve incident**. The decision records the
   reviewer and time for a human to act on.
7. Open **Dashboard**, **Metrics**, **Logs**, and **Dependencies** to follow the
   collected signals and the configured service topology.

To check persistence across an API restart, record the incident ID and both
evidence citations, run `docker compose restart backend`, wait for
`/health/db`, then reopen the same incident. The diagnosis and both citations
should be present when the investigation loads.

## Exercise automatic detection

Use a local demo stack with the two demo flags above enabled. The backend
seeds the demo topology after migrations so the collector can find
`order-service`. Set `$reliaiChaosToken` to the demo stack's configured
`CHAOS_TOKEN`. The example environment uses `dev-chaos-token`.

```powershell
$reliaiChaosHeaders = @{ 'X-Chaos-Token' = $reliaiChaosToken }
Invoke-RestMethod http://localhost:8080/api/orders/A100
Invoke-RestMethod http://localhost:8082/chaos -Method Post -Headers $reliaiChaosHeaders `
  -ContentType application/json -Body '{"mode":"crash","duration_seconds":60}'
1..8 | ForEach-Object {
  try { Invoke-RestMethod http://localhost:8080/api/orders/A100 }
  catch { $_.Exception.Response.StatusCode }
  Start-Sleep -Seconds 4
}
Invoke-RestMethod http://localhost:8082/chaos -Method Delete -Headers $reliaiChaosHeaders
```

During the fault the gateway should return HTTP 500. Open the workbench,
sign in, select **Refresh list**, and open **Order service HTTP 5xx spike**.
The detector requires two consecutive order-service polls strictly above 5%
and a linked HTTP 5xx log. It groups repeated observations for the same
active incident within the configured deduplication window. Reopen the same
incident after another qualifying poll and verify that the linked-poll count
and latest timestamp advance while the original evidence stays the same.
This operational
deduplication is distinct from the evaluation plan's proposed independent
threshold-only comparison condition. The controlled crash can be analyzed
with the offline rule using the collected evidence.
Use **Resolve incident** to close the investigation. FastAPI records the
resolution time using the incident status update endpoint.

## Verification

With PostgreSQL running, install the backend dependencies and run the checks
from the repository root. The backend suite recreates its dedicated test
database and applies the migrations before executing tests.

```powershell
python -m pip install -e './backend[dev]'
python -m pytest -q tests/backend
python -m pytest -q tests/test_s1_baseline.py tests/test_detection_rule.py tests/test_correlation.py tests/test_metric_scraper.py
python -m ruff check backend
Push-Location backend
python -m mypy app
Pop-Location
npm --prefix frontend ci
npm --prefix frontend run lint
npm --prefix frontend run build
docker compose config --quiet
```

The S1 regression checks the expected `order-service` component,
`CODE_ERROR` classification, cited evidence, persistent analysis, and retry
behavior. The workbench displays the measured analysis duration, which
excludes time spent creating the incident and rendering the UI.

## Current scope

The demo uses synthetic S1 evidence and a deterministic implementation of the
HTTP 5xx baseline rule for that fixture. Sample incidents are shared among
signed-in users in this local demo database. The existing order-service
collector and signal endpoints are separate from sample generation.

The S1 unit checks establish fixture-level behavior. Detection rates, provider
latency, confidence calibration, and comparative accuracy across the eight
scenarios require the full experimental setup.

### Runtime acceptance status

For a fresh verification stack from interactive PowerShell, run the following
from the repository root. The unique project name gives the stack its own
network and volumes. The override binds its browser and fault endpoints to
loopback on separate ports.

```powershell
docker --context desktop-linux info --format '{{.ServerVersion}}'
$env:RELIAI_VERIFY_ENV_FILE = if (Test-Path -LiteralPath .env -PathType Leaf) { '.env' } else { '.env.example' }
$reliaiVerifyProject = 'reliai-verify-' + (Get-Date -Format 'yyyyMMddHHmmss')
$reliaiCompose = @('--env-file',$env:RELIAI_VERIFY_ENV_FILE,'-f','docker-compose.yml','-f','docker-compose.verify.yml','-p',$reliaiVerifyProject)
docker --context desktop-linux compose @reliaiCompose up -d --build --wait --wait-timeout 240
docker --context desktop-linux compose @reliaiCompose run --rm --no-deps backend-tests
Invoke-RestMethod http://127.0.0.1:18001/health/db
python -m pip install playwright
python tests/e2e/verify_demo.py $reliaiVerifyProject
```

Verification uses an existing `.env` file when present and falls back to
`.env.example` when `.env` is absent or is a directory. Keep
`RELIAI_VERIFY_ENV_FILE` set in the same PowerShell session for browser checks
that restart the backend through Compose.

### Recovering an order-service build after a PyPI failure

Let the existing build exit before starting this procedure. Keep the same
Compose project, environment file, and port settings. Download the complete
wheel set from the Linux Python base in a separate step. A base layer in
BuildKit's cache may still need to be pulled into the Docker image store before
`docker run` can use it. The wheels stay in the temporary directory for reuse.

```powershell
$services = Resolve-Path -LiteralPath .\demo-services\order-service
$pythonBase = 'python:3.11-slim'
docker --context desktop-linux image inspect $pythonBase --format '{{.Id}}' 2>$null
if ($LASTEXITCODE -ne 0) {
    docker --context desktop-linux pull $pythonBase
    if ($LASTEXITCODE -ne 0) { throw 'Could not pull the Linux Python base' }
}
$wheelhouse = Join-Path $env:TEMP ("reliai-order-wheels-" + (Get-Date -Format 'yyyyMMddHHmmss'))
New-Item -ItemType Directory -Path $wheelhouse | Out-Null
docker --context desktop-linux run --rm --pull never --mount "type=bind,source=$services,target=/source,readonly" --mount "type=bind,source=$wheelhouse,target=/wheelhouse" $pythonBase python -m pip download --only-binary=:all: --retries 8 --timeout 60 -r /source/requirements.txt -d /wheelhouse
if ($LASTEXITCODE -ne 0) { throw 'The wheelhouse is incomplete' }
Get-ChildItem -LiteralPath $wheelhouse -Filter '*.whl' | Get-FileHash -Algorithm SHA256 |
    ForEach-Object { "$($_.Hash)  $([IO.Path]::GetFileName($_.Path))" } |
    Set-Content -LiteralPath (Join-Path $wheelhouse 'SHA256SUMS')
$orderImages = docker --context desktop-linux compose @reliaiCompose config --images order-service
if ($LASTEXITCODE -ne 0) { throw 'Could not resolve the Compose images' }
$orderImage = @($orderImages | Where-Object { $_ -match '-order-service(?::[^:]+)?$' })
if ($orderImage.Count -ne 1) { throw 'Could not resolve the existing order-service image tag' }
docker --context desktop-linux build --progress plain --build-context "wheelhouse=$wheelhouse" -f docker/order-offline.Dockerfile -t "$($orderImage[0])" demo-services/order-service
```

The install runs with BuildKit networking disabled and uses only the recorded
wheel set. Keep the wheelhouse and its checksum manifest together. Build any
missing service images separately with the existing Compose arguments, then
start with `docker --context desktop-linux compose @reliaiCompose up -d
--no-build --wait` to retain the offline-built order-service image.

On December 4, the fallback downloaded 25 Linux wheels and exported the
order-service image for verification project `reliai-verify-20261203234439`.
The package installation completed with networking disabled. The remaining
source images rebuilt using cached dependency layers. Using `.env.example`
and loopback ports 61200–61204, the stack reached Alembic revision
`8c713aa394b6`. The frontend, backend database check, order readiness check,
and gateway order and user requests all returned HTTP 200.
All four Prometheus targets were up. The Compose `backend-tests` profile
passed 102 backend and 29 demo-service tests.

The signed-in S1 sample `d4ecb1c0-1749-4601-bdbb-50f014d8c685` preserved
its 46 ms offline diagnosis after a backend-only restart. The browser made
zero new analysis requests. Both citations survived the restart,
`e35f1e80-530c-49b8-8e13-85562fcf9872` and
`e2a85a46-cdf7-485f-9d05-571823bd254c`.

The signed-in detection check produced 0, 1, and 1 new incidents across three
violating polls. HIGH incident `bbf51eed-0186-4fa4-b646-92737be7f85c`
retained its original evidence. Its third linked poll was at
`2026-12-04T01:14:06.057190Z`. Resolution at `2026-12-04T01:14:14.507425Z`
survived reload. The browser observed detection **47,363 ms** after the fault.
The signed-in monitoring rerun passed for the dashboard, live Redis logs,
topology, analytics, and saved diagnoses. The heatmap check selects the real
`order-service` row by exact name when the synthetic S1 row is also present.

After the scenario changes, sample `5ac91dc8-7883-4ade-96d6-d01f0a5d06a9`
kept its 19 ms offline diagnosis and citations
`e7808787-2de2-42b1-bd7f-a6e09f296707` and
`3d97c884-ea27-47e9-9c42-5d5552c1c20c` after a backend-only restart.
The detector rerun produced 0, 1, and 1 incidents across three violating
polls. Incident `e5370262-9451-4809-bc4c-0fb55af91f53` retained its first
evidence, showed the latest poll at `2026-12-04T16:19:05.107856Z`, and
reloaded as resolved. The monitoring browser rerun passed after scoping
the dependency check to the graph node. The focused PostgreSQL regressions
passed **27 tests**, the demo-service suite passed **34 tests**, and
**12** database-independent checks passed.
The subsequent pool and query timing fix passed **24 affected PostgreSQL
tests** and **22 order-service tests**. Final readiness returned HTTP 200
for the database check, workbench, checkout route, and user route. All four
Prometheus targets were up, and the verification and pilot volumes were retained.

The suite creates and migrates `reliai_acceptance_suite_test` inside the
isolated PostgreSQL container and uses a separate database for demo-service
tests. The browser check uses installed Microsoft Edge. Use
`--channel chrome` for Chrome, or `--flow sample` and `--flow detection` to
repeat individual workflows. Use `--flow monitoring` to exercise the dashboard,
Redis logs, topology, operational analytics, and saved diagnoses. Open the
workbench at `http://127.0.0.1:15173`. For the
fault walkthrough, use gateway port `18080`, order-service port `18082`, and
the verification stack's `reliai-local-verification` chaos token. To check
S1 persistence, run `docker --context desktop-linux compose @reliaiCompose restart backend`.
Prometheus is available on port `19090`. Set
`$env:RELIAI_VERIFY_PROMETHEUS_PORT = '29090'` before startup if that port is
occupied. When finished, use
`docker --context desktop-linux compose @reliaiCompose down` to stop the test
stack while retaining its named volumes.

The Docker Linux engine reported version `29.10.1` when the command ran with
desktop access. A fresh isolated PostgreSQL 15.19 instance reached Alembic
revision `6ab771e57dd8`. An isolated Compose test run passed **87 backend tests**
and **25 demo-service tests**. The backend suite also passed independently
against a disposable PostgreSQL database. The next isolated regression run
passed **100 backend tests** and **25 demo-service tests** after adding latency
persistence and service health.
All four Prometheus scrape targets
were up. Gateway-to-user trace `745db90044804461b0de7ded69d09764` stored nine
span references.

The signed-in S1 browser check passed against an isolated Compose API and
PostgreSQL database, with the production frontend served on a temporary host
preview port. Restarting only the backend preserved incident
`aa4faac8-dd7c-47e5-9f99-ebc0dbfb5f77` and evidence
`8f1c7b52-46a8-402c-9ef5-7f97195c067d` and `fe215670-eff8-4972-ab05-19062626dd07`.
The browser reloaded the saved diagnosis and made zero new analysis requests.
The offline analysis recorded **34 ms** for this trial.

The automatic-detection browser check measured **0, 1, and 1 new incidents**
across the first three violating polls. The third poll linked to HIGH incident
`19ca323a-682a-4e5c-952f-1574fc9f7cf7` and preserved its original evidence.
The workbench displayed the third poll at `2026-12-03T08:30:55.084063Z`.
The browser diagnosed the incident and verified its resolution after reload.
The test observed the incident **49,014 ms** after starting fault injection.
This run used a 20-second verification cadence. The local development stack
uses a 10-second collector cadence by default.

A separate packaged startup served the production frontend with HTTP 200 and
confirmed Alembic revision `6ab771e57dd8` and five seeded services on a fresh
PostgreSQL volume. After retrying with lighter health probes, all nine services
passed `docker compose up --no-build --no-recreate --wait`, the packaged
`/health/db` responded successfully, and Prometheus reported all four targets
up. A one-command build and cold start on a separate machine remains open.
The packaged browser loaded the dashboard, dependency view, operational
analytics, and saved diagnoses against the real API.
Two successful gateway requests also produced structured Redis records with
request and trace IDs. One recorded `GET /api/users/1 returned HTTP 200` at
`2026-12-03T09:22:10.867194Z`.
All named databases and volumes were retained.

For fresh-stack diagnostics, check the backend directly at `/health/db`,
the order database at `/ready`, and the gateway through `GET /api/orders/A100`
before running the fault experiments. The verification gateway waits for
order database readiness. Registration and login failures can be traced with the
Playwright request diagnostics and `docker --context desktop-linux compose
@reliaiCompose logs --tail 50 frontend backend order-service api-gateway`.
Browser and proxy diagnostics print methods, paths, and failure codes without
printing request contents. A gateway-generated 503 also logs the upstream
transport exception type.

### Measured evaluation results

The database-independent S1, threshold, correlation, and Prometheus parser
checks passed **16 tests**, and standalone JWT and password checks passed
**15 tests**. Backend Ruff and mypy, frontend lint and production build, and
Compose configuration validation also passed. The integration rerun for
Redis ingestion, buffer retention, service history, and operational analytics
passed all **3 tests**. A further **6 tests** passed for hybrid incident
creation, trace-derived topology, and diagnosis and remediation APIs.
After the resolution and analytics changes, a focused run against a separate
disposable PostgreSQL database passed **14 tests** covering latency evidence,
saved diagnosis, resolution snapshots, telemetry, service health, and counts
for the incident heat map.
Detection accuracy,
alert compression, and comparative provider latency remain unmeasured.
Live Gemini verification requires a configured key and model. The formal
paired study still needs the independent-alert baseline, hybrid detection
for S2–S8, comparative RCA modes, and blind human grading.

`experiments/s1_smoke.py` runs one timed S1–S8 smoke against an isolated stack.
It records the observed time until the incident is visible and the saved
offline analysis duration. Select hybrid mode with
`$env:RELIAI_VERIFY_DETECTION_MODE = 'HYBRID_CORRELATION'` before starting the
verification stack. Run each mode on a fresh stack for independent samples.

```powershell
python experiments/s1_smoke.py --api http://127.0.0.1:18001 --gateway http://127.0.0.1:18080 --order http://127.0.0.1:18082 --mode HYBRID_CORRELATION --baseline-seconds 110
python experiments/s1_smoke.py --api http://127.0.0.1:18001 --gateway http://127.0.0.1:18080 --order http://127.0.0.1:18082 --mode THRESHOLD_ONLY --scenario S2 --baseline-seconds 65 --observation-seconds 110
python experiments/s1_smoke.py --api http://127.0.0.1:18001 --gateway http://127.0.0.1:18080 --order http://127.0.0.1:18082 --mode THRESHOLD_ONLY --scenario S3 --baseline-seconds 65 --observation-seconds 110
python experiments/s1_smoke.py --api http://127.0.0.1:18001 --gateway http://127.0.0.1:18080 --order http://127.0.0.1:18082 --mode THRESHOLD_ONLY --scenario S4 --baseline-seconds 65 --observation-seconds 110
Get-Content -Raw experiments/s1_smoke.py | docker --context desktop-linux compose @reliaiCompose exec -T backend python - --api http://backend:8000 --gateway http://api-gateway:8000 --order http://order-service:8000 --user http://user-service:8000 --mode THRESHOLD_ONLY --scenario S4 --s4-service user --baseline-seconds 65 --observation-seconds 110
```

Use the same isolated project name and loopback ports selected at startup.
Use `--s4-service both` in the in-container S4 command to start the two
service-specific query faults after both baseline windows pass.
The S5 and S6 smoke commands use the local Docker CLI to stop and restart
only the order snapshot cache or user service, respectively. S7 requests a
checkout with user details and injects lookup failures while the user
service health endpoint remains available. S8 uses the verification profile's
768 MiB order-service limit and measures actual process RSS during a bounded
480 MiB allocation and controlled request slowdown.

```powershell
python experiments/s1_smoke.py --api http://127.0.0.1:61200 --gateway http://127.0.0.1:61202 --order http://127.0.0.1:61203 --mode THRESHOLD_ONLY --scenario S5 --compose-project reliai-verify-20261203234439 --baseline-seconds 65 --observation-seconds 150
python experiments/s1_smoke.py --api http://127.0.0.1:61200 --gateway http://127.0.0.1:61202 --order http://127.0.0.1:61203 --mode THRESHOLD_ONLY --scenario S6 --compose-project reliai-verify-20261203234439 --baseline-seconds 65 --observation-seconds 150
Get-Content -Raw experiments/s1_smoke.py | docker --context desktop-linux compose @reliaiCompose exec -T backend python - --api http://backend:8000 --gateway http://api-gateway:8000 --order http://order-service:8000 --user http://user-service:8000 --mode THRESHOLD_ONLY --scenario S7 --baseline-seconds 65 --observation-seconds 150
Get-Content -Raw experiments/s1_smoke.py | docker --context desktop-linux compose @reliaiCompose exec -T backend python - --api http://backend:8000 --gateway http://api-gateway:8000 --order http://order-service:8000 --mode THRESHOLD_ONLY --scenario S8 --baseline-seconds 65 --observation-seconds 150
```

The detection study runner reuses built image IDs and gives each trial its
own project, ports, database, Redis data, and metric baseline. It saves one
JSON Lines record per attempted or blocked condition and stops each trial
project after recording its outcome. The default schedule requests five
repetitions per detection condition.

```powershell
python experiments/runner.py --image-project reliai-verify-20261203234439 --seed 20261204 --output experiments/results/detection-trials.jsonl
python experiments/analysis/results_analysis.py experiments/results/detection-trials.jsonl --csv experiments/results/detection-summary.csv
```

The isolated S1 pilot used seed `20261204`, a 110-second healthy baseline,
10-second collection intervals, and one trial per mode. Threshold detection
opened one incident after **19,467 ms**. Hybrid detection opened one incident
after **19,478 ms**, with a correlation score of **0.6533**. Each trial used
fresh PostgreSQL and Redis volumes and saved its diagnosis and resolution.
This is a pipeline verification with two detection observations. The
five-repetition matrix, the independent threshold baseline in the evaluation
plan, hybrid S2–S8, and comparative RCA grading remain open.
[Raw pilot measurements](experiments/results/2026-12-04-s1-paired-pilot.jsonl)
[Pilot CSV](experiments/results/2026-12-04-s1-paired-pilot-summary.csv)

One S2 threshold smoke recorded 30 healthy baseline requests. An injected
3-second order delay produced HIGH incident `fca3fd55-e7a9-45cb-8c09-672412ec7e8e`
in **42,493 ms** at the verification stack's 20-second polling cadence. The two
linked p99 measurements were **3,099.85 ms** and **3,174.41 ms**. Recorded evidence
IDs were `911ebc62-9e05-4300-89b8-c63a885f9d27` and
`f61d60e3-98a0-4840-89f9-4e8537bed864`.
The isolated runtime database reported Alembic revision `8c713aa394b6`,
which adds p99 latency to the persisted metric snapshots.
S3 reserves the isolated order service's PostgreSQL connection slots until the
fault expires or is cleared. The smoke observes the resulting HTTP 503 and checks
for a HIGH incident with a linked `db_connection_pool_available` measurement.
Separate PostgreSQL checks passed **19 backend tests** and **18 order-service
tests**, including one that filled the real connection pool, observed HTTP 503,
cleared the fault, and verified that requests recovered.
The first live S3 attempt stopped at its healthy baseline. On December 4, a
live rerun in `reliai-verify-20261203234439` passed after **24 healthy gateway
requests**. The detector recorded HIGH incident
`f6e72805-3fc8-4500-a83f-cc9888348eb2` **15,114 ms** after injection, and the
runner observed it after **19,429 ms**. Two zero-slot readings
(`b79fc680-6632-442a-baec-8a8648ca3521`,
`e0d95589-0b75-4621-8aee-9e4a1c9335c9`) linked to the same incident.
Clearing the fault restored 15 available slots and HTTP 200, and the
incident was resolved. The smoke retries the idempotent clear if its first
network response is lost.

The latest S3 rerun separated connection checkout from SQL execution timing.
It recorded one HIGH incident, `6151f09c-6e5e-45b8-97f9-711dd09bfc62`,
in **7,332 ms** after 32 healthy requests. Both cited polls recorded zero
available connections. All 15 slots recovered, and the PostgreSQL diagnosis
and resolution were reloaded.
[Raw S3 rerun](experiments/results/2026-12-04-s3-compatibility-smoke.json)

The S4 runner supports order-service and user-service as separate branches.
Each injects a bounded delay in PostgreSQL, measures database and request p99
separately, and cites those measurements in the offline diagnosis. The
user-service command runs from the backend container to reach the internal
service without publishing its fault-control endpoint. One live order-service run
recorded **30 healthy requests** before the fault. The detector recorded HIGH
incident `65caa6f9-3606-443a-9d9d-6d2b27c6af9f` after **18,318 ms**, and the
runner observed it after **23,426 ms**. The cited PostgreSQL query p99 was
**3,039.04 ms** (`8a282a40-36e5-4c4b-8aea-e8bb1834cde0`). The offline
diagnosis identified PostgreSQL and took **18 ms**. The gateway request took
**22 ms** after the fault cleared, and the incident was resolved.

The S4 user-service branch passed after **31 healthy requests**. HIGH
incident `b020e6ec-9cb9-4e0b-b05d-e5225fd64528` was detected after
**13,981 ms** and became visible to the smoke runner after **17,726 ms**.
The next poll kept the same incident and retained its original evidence.
The offline diagnosis took **47 ms**, identified PostgreSQL as the affected
dependency, and cited both polls. Query p99 reached **2,459.36 ms** and
returned to **1.16 ms** after cleanup. The recovered gateway request took
**156 ms**. Resolution and the saved diagnosis were both reloaded.
[Raw S4 user-service measurements](experiments/results/2026-12-04-s4-user-threshold-smoke.json)

The corrected joint S4 smoke armed both query faults within 56 ms. It
detected order-service after **16,985 ms** and user-service after
**16,968 ms**, with one incident per service. The measured query p99
values reached **3,039.76 ms** and **2,230.37 ms**, respectively.
Both offline diagnoses cited PostgreSQL measurements, retained their
first evidence, and persisted after recovery and resolution.
[Raw joint S4 measurements](experiments/results/2026-12-04-s4-compatibility-smoke.json)

S5 passed after the collector stopped opening a separate latency incident
for the same cache failure. The rerun recorded one HIGH incident,
`5da7501f-1223-4408-ad8e-4c19940534d0`, after **5,048 ms** and 30 healthy
gateway requests. Redis operation errors reached **40%**. The incident
kept both linked polls, and the offline diagnosis cited both and identified
Redis. After restart, the cache error rate returned to **0%**, orders
returned HTTP 200, and resolution persisted.
[Raw S5 measurements](experiments/results/2026-12-04-s5-threshold-smoke.json)

S6 passed end to end with CRITICAL incident
`a8a2f20d-d77b-4316-8fa2-bd6f7e6994c6` after **41,602 ms** and 29 healthy
baseline rounds. Three failed health checks remained linked to the same
incident. The saved diagnosis cited the first two checks and identified
user-service unavailability. Both gateway routes and the collector
recovered, and resolution persisted.
[Raw S6 measurements](experiments/results/2026-12-04-s6-threshold-smoke.json)

S7 produced one HIGH incident, `73bb7e7a-7f57-42c0-89b8-07b46ad07306`,
after **23,096 ms** and 30 healthy checkouts. The first linked error rates
were 28% at user-service, 38.46% at order-service, and 42.31% at the
gateway. The next poll linked another reading from each service to the
same incident. The saved offline diagnosis cited the first three readings
and identified the user-service cascade. Checkout recovered to HTTP 200
with the user details present, and resolution persisted.
[Raw S7 measurements](experiments/results/2026-12-04-s7-threshold-smoke.json)

S8 produced one MEDIUM incident, `9b3407a3-a4b2-4f83-9d7a-3d21a3f273c1`,
after **9,630 ms** and 31 healthy requests. Resident memory rose from
**90,673,152 bytes** to **593,842,176 bytes**, and request p99 reached
**984.45 ms**. The next poll retained the original evidence. The saved
resource-exhaustion diagnosis cited both measurements. RSS returned to
**90,673,152 bytes**, the recovered gateway request took **66 ms**, and
resolution persisted.
[Raw S8 measurements](experiments/results/2026-12-04-s8-threshold-smoke.json)

New hybrid S1 incidents save the contributing metric snapshot IDs, rates, and
anomaly flags in their detection event for the smoke report.

One live hybrid S1 smoke in `reliai-hybrid-20261204065531` recorded **46 healthy
requests**. It opened incident `66143974-afc7-4855-a6f8-f315b99d3319`
**40,593 ms** after fault injection, and the runner observed it after **41,934 ms**.
The detector recorded a correlation score of **0.5867** and a critical
dependency. The gateway contributed 27 requests and a 70.3704% error rate
(`c3ea62ab-eb01-4a64-995c-db2b8cd8b9c2`). The order service contributed 27
requests and a 70.37% error rate
(`519038cb-d5ad-4afd-a011-91af81c2e936`). The order reading was flagged as
anomalous. The offline diagnosis took **23 ms**, and the incident was resolved.
This was one smoke run.

The latest offline pass verified **23 tests** for S1 diagnosis, threshold
detection, S4 query latency, correlation, and fault cleanup. Playwright launched Microsoft
Edge using the verification script's Python interpreter. Backend Ruff and
mypy, frontend lint and build, and the merged Compose configuration passed
in the recorded offline checks. No live timing was recorded while the order
image was still building.

## Formal study commands

The formal study is paused. The [transfer handoff](docs/research/evaluation-handoff.md)
records the saved progress and the commands for use after explicit approval.

Use a folder dedicated to study output. The formal flag evaluates the
independent threshold and hybrid study profiles over a fixed fault window.
Each condition uses its own Compose project and named volumes. The results
include the image IDs, seed, source fingerprint, and timing settings.
Pass `--resume` with the original arguments and image IDs to preserve
completed conditions and retry failures.
The full matrix reserves at least 15 hours and 46 minutes for baseline and
observation windows alone when run sequentially. Setup, recovery, and host
availability add to that time.

```powershell
python experiments/runner.py --formal --image-project reliai-verify-20261203234439 --seed 20261204 --output experiments/results/formal-detection.jsonl
python experiments/analysis/results_analysis.py experiments/results/formal-detection.jsonl --csv experiments/results/formal-detection.csv
$env:PYTHONPATH='backend'
python -m experiments.analysis.rca_trials experiments/results/formal-detection.jsonl --provider mock --output experiments/results/formal-rca-mock.jsonl
```

The runner uses the threshold condition to freeze a single evidence package
for each scenario and repetition. The RCA command supports `none` for
offline baseline only, `mock` for labelled provider integration, and `live`
when an existing Gemini key and supported model are configured. Completed
outputs can be exported as blind packets with a separate coordinator key.
Use `--resume` for the same RCA output and provider settings to skip completed
evaluations. Use different output files for mock and live results.
[Grading instructions](docs/research/grading-rubric.md)

The first formal S1 hybrid attempt reached fault injection. Docker container
health checks stopped starting during the measurement window. The attempt
contributes zero valid samples and zero misses.
[Raw formal attempt](experiments/results/2026-12-04-formal-s1-first-pair.jsonl)
[Formal attempt summary](experiments/results/2026-12-04-formal-s1-first-pair-summary.csv)
[Historical operational pilot](experiments/results/2026-12-04-s1-paired-pilot.jsonl)
All five RCA modes for that S1 pair were blocked because there was no frozen
threshold evidence package.
[RCA status records](experiments/results/2026-12-04-formal-s1-rca-blocked.jsonl)

### Background jobs and coverage

The jobs profile starts a worker and Celery Beat. Set
`RELIAI_CELERY_SIGNAL_COLLECTION=true` before bringing up the backend and
the jobs together if Beat should own collection. The normal signed-in
diagnosis path remains available. For a queued diagnosis use
`POST /api/v1/analysis/{incident_id}/trigger?mode=offline`, then read the
saved output through `GET /api/v1/analysis/{incident_id}`.

```powershell
$env:RELIAI_CELERY_SIGNAL_COLLECTION='true'
docker --context desktop-linux compose @reliaiCompose --profile jobs up -d --build backend worker beat
$reliaiCoverage = Join-Path (Get-Location) 'experiments/results/coverage'
New-Item -ItemType Directory -Force $reliaiCoverage | Out-Null
$reliaiTestDatabase = "postgresql+asyncpg://reliai:password@postgres:5432/reliai_coverage_$(Get-Date -Format yyyyMMddHHmmss)_test"
docker --context desktop-linux compose @reliaiCompose run --rm --no-deps -e "TEST_DATABASE_URL=$reliaiTestDatabase" -v "${reliaiCoverage}:/coverage-out" backend-tests sh -ec 'pip install -q -r /verification/demo-services/api-gateway/requirements.txt; cd /verification; python -m pytest tests/backend --cov=app --cov-report=term-missing --cov-report=json:/coverage-out/backend.json --cov-fail-under=81'
```

Clean-machine startup remains pending a separate Docker Desktop host free
of ReliAI build layers and volumes. Run the documented verification startup
there using a new Compose project.

### Current offline verification

The offline command passed 53 tests, including the equivalent synthetic
observations for S1–S8, the RCA boundaries, task retry handling, and
evaluation resume. It deselected two PostgreSQL-dependent detector checks.
Ruff, mypy on 47 backend source files, frontend lint and build, and the
merged Compose configuration check also passed. Runtime integration,
signed-in browser reruns, and coverage await a healthy Docker engine.

```powershell
$env:PYTHONPATH='backend'
$reliaiOfflineTests = @(Get-ChildItem tests -Filter 'test_*.py' -File | ForEach-Object FullName)
python -m pytest -q -p no:cacheprovider --noconftest @reliaiOfflineTests tests/backend/test_study_detection.py -k 'not distinct_polls and not correlates_latency_across_connected_services'
docker compose --env-file .env.example -f docker-compose.yml -f docker-compose.verify.yml --profile jobs --profile test config --quiet
npm --prefix frontend run lint
npm --prefix frontend run build
python -m ruff check backend/app experiments tests/backend/test_study_detection.py tests/backend/test_analytics.py tests/backend/test_demo.py tests/test_celery_tasks.py tests/test_grading.py tests/test_study_rca.py tests/test_evaluation_runner.py tests/e2e/verify_demo.py
python -m mypy --config-file backend/pyproject.toml backend/app
git diff --check
```

## Phase checklist

| Phase | Acceptance criteria and current status |
| --- | --- |
| 0 · Architecture | Blueprint, ADRs, and evaluation protocol documented. |
| 1 · Development infrastructure | Isolated Compose startup from the current source passed using the order-service wheelhouse and cached dependency layers for the other images. |
| 2 · Backend and PostgreSQL | Fresh migration verified to `8c713aa394b6`. The 102-test PostgreSQL suite passed, including JWT sign-in, refresh rotation, and logout. The remaining schema and auth coverage target are open. |
| 3 · Demo services | The 34-test demo-service suite passed. The local S1–S8 smoke paths implement the faults, baselines, and recovery checks. |
| 4 · Observability | Prometheus scrape, gateway-to-user trace storage, live gateway Redis writes, and historical log queries verified. Celery Beat and collection tasks are implemented. Live worker and scheduler checks are pending. |
| 5 · Detection | Live threshold smokes passed across S1–S8, including both S4 branches. S1 hybrid passed in a fresh project. The formal profile implements independent threshold alerts and hybrid scoring. Formal live acceptance remains open. |
| 6 · Incident lifecycle | API tests verified CRUD, timeline, service history, resolution snapshots, preserved diagnosis citations, and operational analytics. The earlier workbench check verified that resolution survived reload. |
| 7 · RCA and remediation | Offline diagnosis, saved mock diagnosis with linked citations, and engineer review passed. Comparative evidence ablations, bounded agent tools, and a queued diagnosis endpoint are implemented. Live Gemini and queued diagnosis verification remain open. |
| 8 · React dashboard | Signed-in investigation, dashboard, service, metrics, live logs, analytics, and saved diagnosis views passed earlier browser checks. The experiments list is implemented and awaits its signed-in rerun. |
| 9 · Topology and graph analytics | Signed-in topology navigation, heat map, and heat-map aggregates passed earlier checks. The SLO table is implemented. Its PostgreSQL and browser checks are pending. |
| 10 · Evaluation | Two historical S1 pilot observations were recorded. The formal runner, raw exports, mock-compatible RCA runner, blind-packet generator, and kappa calculation are available. The formal 80 and 200 run matrices and independent grades remain open. |
| 11 · Testing | Current offline verification passed 53 tests. The previous checkpoint passed 27 affected PostgreSQL regressions, 34 demo-service integration tests, and all three signed-in browser workflows. The updated live suites and backend coverage target remain open. |
| 12 · Deployment | Packaged Compose readiness passed on a fresh isolated project after startup retries. Clean-machine validation remains open. |
| 13 · Documentation | Setup, walkthroughs, six diagrams, and draft Chapters 3–5 are available. Final academic review and completion of Chapter 5's formal results remain open. |

- [System architecture](docs/architecture/system-architecture.md)
- [Technical decisions](docs/architecture/technical-decisions.md)
- [Development roadmap](docs/architecture/development-roadmap.md)
- [Evaluation plan](docs/research/evaluation-plan.md)
- [Dissertation Chapter 3 · System design](docs/research/chapter-3-design.md)
- [Dissertation Chapter 4 · Implementation](docs/research/chapter-4-implementation.md)
- [Dissertation Chapter 5 · Results](docs/research/chapter-5-results.md)
- [Frontend design system](docs/frontend/design-system.md)

**JECRC University · B.Tech CSE · 2026–2027**

Ayush Singh · Supervisor Mrs. Shipra Khandelwal
