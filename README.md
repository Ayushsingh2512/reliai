# ReliAI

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

Install Docker Desktop with the Linux engine and start it. Check that
`docker info` shows a Server section, then run these commands from the
repository root. On Bash, use `cp .env.example .env` for the first step.
Keep your existing `.env` if you already have one and check the settings below.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
docker compose up --build -d --wait --wait-timeout 240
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

1. Open the workbench and create a local account, then sign in. Use a local
   email such as `viva@example.com` and a password of at least eight characters.
2. Select **Create S1 sample**. ReliAI stores an incident, a metric snapshot
   showing 40 failed requests out of 100, and an HTTP 500 log snapshot.
3. Review **Incident evidence**, then select **Run baseline analysis**.
4. Explain the application-level error hypothesis, its two evidence citations,
   and the suggested investigation. The 70% is the evaluation plan's
   fixed rule confidence and has no statistical calibration.
5. Sign out, sign back in, and reopen the sample to show that the result
   was saved in PostgreSQL.
6. In a second sample, select **Mock provider** and analyze the fixture. Open
   **Remediation review** to show the pending recommendation. An engineer or
   administrator can approve or reject it. The decision records the reviewer
   and time for a human to act on.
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
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
$reliaiVerifyProject = 'reliai-verify-' + (Get-Date -Format 'yyyyMMddHHmmss')
$reliaiCompose = @('-f','docker-compose.yml','-f','docker-compose.verify.yml','-p',$reliaiVerifyProject)
docker --context desktop-linux compose @reliaiCompose up -d --build --wait --wait-timeout 240
docker --context desktop-linux compose @reliaiCompose run --rm --no-deps backend-tests
Invoke-RestMethod http://127.0.0.1:18001/health/db
python -m pip install playwright
python tests/e2e/verify_demo.py $reliaiVerifyProject
```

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
against a disposable PostgreSQL database. All four Prometheus scrape targets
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

### Measured evaluation results

The database-independent S1, threshold, correlation, and Prometheus parser
checks passed **16 tests**, and standalone JWT and password checks passed
**15 tests**. Backend Ruff and mypy, frontend lint and production build, and
Compose configuration validation also passed. The integration rerun for
Redis ingestion, buffer retention, service history, and operational analytics
passed all **3 tests**. A further **6 tests** passed for hybrid incident
creation, trace-derived topology, and diagnosis and remediation APIs.
Detection accuracy,
alert compression, and comparative provider latency remain unmeasured.
Live Gemini verification requires a configured key. The paired study also
requires the remaining scenario runners and blind human grading.

`experiments/s1_smoke.py` runs one timed S1 smoke against an isolated stack.
It records the observed time until the incident is visible and the saved
offline analysis duration. Select hybrid mode with
`$env:RELIAI_VERIFY_DETECTION_MODE = 'HYBRID_CORRELATION'` before starting the
verification stack. Run each mode on a fresh stack for independent samples.

```powershell
python experiments/s1_smoke.py --api http://127.0.0.1:18001 --gateway http://127.0.0.1:18080 --order http://127.0.0.1:18082 --mode HYBRID_CORRELATION --baseline-seconds 110
```

## Phase checklist

| Phase | Acceptance criteria and current status |
| --- | --- |
| 0 · Architecture | Blueprint, ADRs, and evaluation protocol documented. |
| 1 · Development infrastructure | Compose and local development scaffolding present. Clean startup on the current checkout remains open. |
| 2 · Backend and PostgreSQL | Fresh migration verified to `6ab771e57dd8`. PostgreSQL suite passed, including JWT sign-in, refresh rotation, and logout. Remaining schema and the auth coverage target remain open. |
| 3 · Demo services | The gateway-to-order S1 crash and 25 demo-service tests passed. Remaining scenario injectors and their acceptance checks are open. |
| 4 · Observability | Prometheus scrape, gateway-to-user trace storage, live gateway Redis writes, and historical log queries verified. Full observability coverage and Celery scheduling remain open. |
| 5 · Detection | The two-poll HTTP 5xx threshold browser check and PostgreSQL hybrid correlation check passed. Live hybrid acceptance and the remaining scenario rules are open. |
| 6 · Incident lifecycle | CRUD, linked evidence, workbench resolution, timeline, comments, service history, and initial operational analytics implemented. Resolution snapshots and remaining acceptance checks are open. |
| 7 · RCA and remediation | S1 offline, saved mock diagnosis with matching citations, and engineer review passed. A structured Gemini adapter is available. Live provider verification, the remaining rules and experimental modes, and Celery are open. |
| 8 · React dashboard | Investigation workbench and initial dashboard, service, metrics, and log views implemented. Remaining views and full browser acceptance remain open. |
| 9 · Topology and graph analytics | Configured dependencies, observed trace edges, and a linked dependency view implemented. Interactive graph visualization, reliability heat maps, and topology evaluation remain open. |
| 10 · Evaluation | The protocol specifies eight scenarios and 280 detection and RCA evaluations. Repeatable scenario runners and measured results remain open. |
| 11 · Testing | Database-backed integration, frontend lint and build, and both checkpoint browser flows passed. The complete final regression sweep, remaining browser coverage, and backend coverage target are open. |
| 12 · Deployment | Packaged Compose readiness passed on a fresh isolated project after startup retries. Clean-machine validation remains open. |
| 13 · Documentation | Setup and walkthroughs present. Verified demo and final academic documentation remain open. |

- [System architecture](docs/architecture/system-architecture.md)
- [Technical decisions](docs/architecture/technical-decisions.md)
- [Development roadmap](docs/architecture/development-roadmap.md)
- [Evaluation plan](docs/research/evaluation-plan.md)
- [Frontend design system](docs/frontend/design-system.md)

**JECRC University · B.Tech CSE · 2026–2027**

Ayush Singh · Supervisor Mrs. Shipra Khandelwal
