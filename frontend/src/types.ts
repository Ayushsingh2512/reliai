export type Incident = {
  id: string
  title: string
  description: string | null
  severity: string
  status: string
  detection_mode?: string
  detected_at: string
  resolved_at?: string | null
  created_by_rule: string | null
  correlation_score?: number | null
  blast_radius?: number | null
}

export type Evidence = {
  id: string
  kind: string
  service: string
  observation: string
}

export type Diagnosis = {
  rca_mode: string
  is_mock: boolean
  root_cause_summary: string
  affected_component: string | null
  failure_type: string | null
  adjusted_confidence: number | null
  analysis_duration_ms: number | null
  evidence_used: Evidence[]
  suggested_investigation: string[] | null
}

export const providerLabels = {
  offline: 'Offline baseline',
  mock: 'Mock provider',
  live: 'Live Gemini provider',
} as const

export type ProviderMode = keyof typeof providerLabels

export type Investigation = {
  evidence: Evidence[]
  diagnosis: Diagnosis | null
  linked_poll_count: number | null
  latest_poll_at: string | null
}

export type LinkedSignals = {
  metrics: {
    id: string
    service: string
    metric_name: string
    value: number | null
    timestamp: string
    p99_ms: number | null
  }[]
  logs: {
    id: string
    service: string
    message: string | null
    timestamp: string
  }[]
}

export type IncidentEvent = {
  id: string
  actor: string
  message: string | null
  occurred_at: string
  event_type?: string
}

export type Recommendation = {
  id: string
  action: string
  reason: string
  risk: string
  status: string
  reviewed_at: string | null
}

export type UserProfile = {
  email: string
  role: string
}

export type Service = {
  id: string
  name: string
  display_name: string | null
  service_type: string
  prometheus_job: string | null
  slo_availability: number | null
  slo_latency_p99_ms: number | null
}

export type TopologyEdge = {
  source_service_id: string
  target_service_id: string
  dependency_type: string
  is_critical: boolean
  last_observed_at: string | null
}

export type TargetHealth = {
  job: string
  instance?: string
  observed_at?: number
  up: boolean
}

export type MetricPoint = {
  id: string
  collected_at: string
  request_count: number | null
  error_count: number | null
  error_rate: number | null
  p50_ms: number | null
  p95_ms: number | null
  p99_ms: number | null
  db_connection_pool_available: number | null
  collection_status: string
}

export type LogEntry = {
  id: string
  timestamp: string
  level: string | null
  message: string | null
  source: string
}

export type DailyCount = {
  day: string
  count: number
}

export type ServiceDay = DailyCount & {
  service_id: string
  high_or_critical: number
}

export type Resolution = {
  service_id: string
  service: string
  resolved_incidents: number
  mean_seconds: number
}

export type SavedAnalysis = {
  incident_id: string
  title: string
  saved_at: string
  rca_mode: string | null
  is_mock: boolean
  adjusted_confidence: number | null
  analysis_duration_ms: number | null
}

export type SloCompliance = {
  service_id: string
  service: string
  observed_windows: number
  compliant_windows: number
  success_target: number
  p99_target_ms: number
}

export type ExperimentResult = {
  file: string
  status: string
  scenario: string
  mode: string
  repetition: number
  formal_study: boolean
  detection_ms: number | null
}

export function targetStatus(service: Service, targets: TargetHealth[]) {
  const rows = targets.filter((target) => target.job === service.prometheus_job)
  return rows.length === 0 ? 'Unknown' : rows.every((row) => row.up) ? 'Up' : 'Down'
}
