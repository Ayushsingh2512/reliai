# Chapter 3 · System design

ReliAI investigates failures in a controlled checkout application. The gateway
routes requests to order-service and user-service. PostgreSQL holds demo service
data and the reliability system’s durable records. Redis provides the demo cache,
operational log buffers, and a broker for background execution. The verification
profile places the order snapshot cache and the log buffer in separate Redis
instances so a cache outage still leaves telemetry available.

The workbench supports a human-led incident lifecycle. It shows the observed
signals, loads a saved diagnosis, and records status changes. A remediation
recommendation remains a proposal until an authorized engineer approves it.
Comparative diagnosis can expose selected evidence to a model. Its tools are
read-only and scoped to one incident.

## Use cases

```mermaid
flowchart LR
  Viewer[Signed-in investigator] --> Observe([Review service health and alerts])
  Viewer --> Diagnose([Request or reload a diagnosis])
  Viewer --> Resolve([Resolve an incident])
  Engineer[Engineer] --> Approve([Review a remediation recommendation])
  Operator[Experiment operator] --> Trial([Run an isolated fault trial])
  Reviewer[Independent reviewer] --> Grade([Score a blind packet])
```

## Class diagram

```mermaid
classDiagram
  class SignalCollector {
    +poll_once()
    +aclose()
  }
  class MetricSnapshot {
    service_id
    timestamp
    metric_name
    value
  }
  class Incident {
    id
    detection_mode
    severity
    status
  }
  class IncidentEvent {
    event_type
    occurred_at
  }
  class RCAResult {
    rca_mode
    evidence_used
    full_output
  }
  class Recommendation {
    action
    risk
    status
  }
  SignalCollector --> MetricSnapshot
  Incident "1" --> "*" MetricSnapshot
  Incident "1" --> "*" IncidentEvent
  Incident "1" --> "0..1" RCAResult
  Incident --> Recommendation
```

## Diagnosis sequence

```mermaid
sequenceDiagram
  actor Investigator
  participant Workbench
  participant API
  participant DB as PostgreSQL
  Investigator->>Workbench: Open incident
  Workbench->>API: GET investigation
  API->>DB: Load evidence and saved diagnosis
  DB-->>API: Incident evidence and diagnosis
  API-->>Workbench: Render evidence and saved state
  opt Investigator requests diagnosis
    Workbench->>API: POST analysis with selected mode
    API->>DB: Lock incident and check for saved result
    API->>API: Build and validate diagnosis
    API->>DB: Persist diagnosis and event
    API-->>Workbench: Return diagnosis with citations
  end
```

## Detection activity

```mermaid
flowchart TB
  Start([Scheduled poll]) --> Sample[Collect service signals]
  Sample --> Persist[Save raw measurements]
  Persist --> Rules[Evaluate sustained and immediate threshold conditions]
  Rules --> Mode{Configured profile}
  Mode -->|Formal threshold| Independent[Create one alert per rule and poll]
  Mode -->|Formal hybrid| Cluster[Correlate failing services and score anomalies]
  Mode -->|Workbench profile| Operational[Apply operational deduplication]
  Cluster --> Score{Score exceeds configured threshold}
  Score -->|Yes| Alert[Persist grouped alert and evidence]
  Score -->|No| End([Wait for next poll])
  Alert --> End
  Independent --> End
  Operational --> End
```

## Data flow

```mermaid
flowchart LR
  Traffic[Controlled traffic] --> Demo[Gateway and demo services]
  Demo --> Collection[Metric and log collection]
  Demo --> Telemetry[Prometheus and trace ingestion]
  Collection --> DB[(ReliAI PostgreSQL)]
  Telemetry --> DB
  DB --> Investigation[Incident investigation]
  Investigation --> UI[Signed-in workbench]
  DB --> Trial[Trial runner]
  Trial --> Raw[(Local JSON Lines results)]
  Raw --> Blind[Blind grading packets]
```

## Entity relationships

```mermaid
erDiagram
  SERVICE ||--o{ SERVICE_DEPENDENCY : "appears in"
  SERVICE ||--o{ METRIC_SNAPSHOT : produces
  SERVICE ||--o{ LOG_SNAPSHOT : produces
  INCIDENT o|--o{ METRIC_SNAPSHOT : links
  INCIDENT o|--o{ LOG_SNAPSHOT : links
  INCIDENT ||--o{ INCIDENT_EVENT : records
  INCIDENT ||--o| RCA_RESULT : has
```

Study runs isolate services, cache contents, metrics and application records with
separate Compose projects. This keeps the treatment assignment outside the
fault injector. Both detection modes can receive the same workload and
observation window. The research protocol and its scoring definitions are
specified in the [evaluation plan](evaluation-plan.md).
