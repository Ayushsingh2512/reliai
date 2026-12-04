# Chapter 4 · Implementation

The backend uses FastAPI, asynchronous SQLAlchemy sessions, and Alembic
migrations. React presents authenticated workbench and monitoring routes. The
demo services expose rolling request measurements and health endpoints. The
collector stores raw measurements separately from the evidence attached to
incidents. A copied evidence row retains the source snapshot ID so the original
reading can be identified even when several alerts cite it.

## Failure scenarios and detector profiles

The demo has controlled paths for HTTP errors, request latency, database
connection exhaustion, slow queries, Redis failure, service outage, a cascading
lookup failure, and bounded resident-memory pressure. Their smoke checks drove
traffic through the gateway and checked detection, diagnosis, and recovery.
The slow-query path measures execution after connection checkout. This lets the
collector distinguish a slow PostgreSQL query from a request waiting for a pool
slot.

The workbench retains its operational detection behavior. The formal study
profile applies the independent threshold rules to the observed measurements.
A distinct input poll may yield multiple alerts. Retrying storage of the same
poll and rule returns the existing alert. The study’s hybrid detector uses
those same threshold findings, a recent metric history, and the service graph to
compute a correlation score. A detection event records signal values and source
snapshot references. Candidates below the configured score stay in the raw
measurements without creating an incident.

## Diagnosis and human review

The saved diagnosis workflow locks the incident row before writing, and the
database enforces one saved diagnosis per incident. Offline diagnosis and
mock-provider output remain available alongside the Gemini adapter. The
comparative evidence-free strategy sends the title, alert summary, and affected
service. The graph ablation withholds dependency evidence. The agent starts with
the alert and can request a limited number of read-only evidence categories.
Returned citation IDs are checked against the data the chosen strategy saw.
The experimental API returns each comparative result separately from the saved
workbench diagnosis.

The queued diagnosis task calls the existing persistence path. Celery Beat can
schedule collection, and a Redis lock protects against overlapping poll tasks.
The jobs profile is opt-in so an existing verification stack can continue using
its in-process collectors. The remediation approval interface requires an
engineer to make the final decision.

## Analytics and study records

The monitoring routes expose service status, logs, dependencies, historical
incident counts, and saved diagnoses. The SLO table reports the fraction of
sampled traffic windows meeting both a 99.9% success target and a 500 ms p99
target. It shows the observed denominator. Idle and missing measurements are
excluded. Those percentages describe sampled windows.

The trial runner records settings, source and image fingerprints, and one
record per measured condition. A resume request verifies the original run
configuration. The grading utility creates a shuffled packet with anonymous
review IDs and writes the mode mapping separately. Agreement calculations
require paired reviewer scores. [Operational commands](../../README.md)
