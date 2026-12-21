import { Suspense, useEffect, useState } from 'react'
import {
  Activity, AlertTriangle, CheckCircle2, Database, FlaskConical, GitFork, List, RefreshCw, Server, Sparkles,
} from 'lucide-react'
import { publicDemo, request } from '../api'
import {
  targetStatus, type DailyCount, type ExperimentResult, type Incident, type LogEntry,
  type MetricPoint, type Resolution, type SavedAnalysis, type Service, type ServiceDay,
  type SloCompliance, type TargetHealth, type TopologyEdge,
} from '../types'
import { Button, Empty, MetricCard, PageHeading, Panel, Pill, Skeleton, Status } from './UI'

import TopologyGraph from './Infrastructure'

function useResource<T>(path: string | null, token: string) {
  const [state, setState] = useState<{ path: string; data?: T; error?: string }>()
  useEffect(() => {
    if (!path) return
    let canceled = false
    void request<T>(path, token).then(
      (data) => { if (!canceled) setState({ path, data }) },
      (cause: unknown) => {
        if (!canceled) setState({ path, error: cause instanceof Error ? cause.message : 'Request failed' })
      },
    )
    return () => { canceled = true }
  }, [path, token])
  return state?.path === path ? state : undefined
}

function dateLabel(value: string) {
  return new Date(/Z$|[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`).toLocaleString()
}

function HealthBadge({ service, targets }: { service: Service; targets: TargetHealth[] }) {
  return <Status state={targetStatus(service, targets)} />
}

function ServiceTable({ services, targets }: { services: Service[]; targets: TargetHealth[] }) {
  return services.length ? (
    <div className="table-wrap">
      <table>
        <thead>
          <tr><th>Service</th><th>Type</th><th>Scrape health</th><th>Availability SLO</th><th>Latency SLO</th></tr>
        </thead>
        <tbody>
          {services.map((service) => (
            <tr key={service.id}>
              <td><a href={`/services/${service.id}`}>{service.display_name || service.name}</a></td>
              <td><code>{service.service_type}</code></td>
              <td><HealthBadge service={service} targets={targets} /></td>
              <td>{service.slo_availability === null ? '—' : `${service.slo_availability}%`}</td>
              <td>{service.slo_latency_p99_ms === null ? '—' : `${service.slo_latency_p99_ms} ms`}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  ) : (
    <Empty icon={Server}>No registered services.</Empty>
  )
}

function MetricsTrendChart({ items, sloMs }: { items: MetricPoint[]; sloMs?: number | null }) {
  const chronological = [...items].reverse().slice(-40)
  if (chronological.length < 2) return null
  const sloThreshold = sloMs || 0
  const width = 680
  const height = 180
  const padX = 16
  const padY = 16
  const plotW = width - padX * 2
  const plotH = height - padY * 2
  const maxP99 = Math.max(1, ...chronological.map((item) => item.p99_ms ?? 0))
  const stepX = plotW / Math.max(chronological.length - 1, 1)

  const p99Points = chronological.map((item, idx) => {
    const x = padX + idx * stepX
    const y = padY + plotH - ((item.p99_ms ?? 0) / maxP99) * plotH
    return { x, y, item }
  })
  const polyline = p99Points.map((pt) => `${pt.x.toFixed(1)},${pt.y.toFixed(1)}`).join(' ')
  const area = `${padX},${padY + plotH} ${polyline} ${(padX + (chronological.length - 1) * stepX).toFixed(1)},${padY + plotH}`
  const slaY = padY + plotH - (Math.min(sloThreshold, maxP99) / maxP99) * plotH

  return (
    <div className="chart-box">
      <div className="chart-header">
        <span>Latency p99 &amp; HTTP 5xx trend ({chronological.length} telemetry windows)</span>
        <span className="chart-legend">
          <Pill tone="blue">p99 (peak {chronological.some(i=>i.p99_ms!=null)?Math.max(...chronological.map(i=>i.p99_ms??0)).toFixed(0)+" ms":"—"})</Pill>
          {!!sloThreshold&&<Pill tone="amber">{sloThreshold} ms SLO</Pill>}
          <Pill tone="rose">Error rate %</Pill>
        </span>
      </div>
      <svg viewBox={`0 0 ${width} ${height}`} className="trend-svg" role="img" aria-label="Service p99 latency and error rate trend">
        <defs>
          <linearGradient id="p99-area-grad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#5b9bff" stopOpacity="0.32" />
            <stop offset="100%" stopColor="#5b9bff" stopOpacity="0" />
          </linearGradient>
        </defs>
        {[0.25, 0.5, 0.75].map((ratio) => (
          <line key={ratio} x1={padX} x2={width - padX} y1={padY + plotH * ratio} y2={padY + plotH * ratio} stroke="#1c2533" strokeDasharray="3 4" />
        ))}
        {sloThreshold>0 && maxP99 >= sloThreshold && (
          <line x1={padX} x2={width - padX} y1={slaY} y2={slaY} stroke="rgba(251, 191, 36, 0.45)" strokeDasharray="5 4" />
        )}
        {p99Points.map(({ x, item }) => {
          const rate = item.error_rate ?? 0
          if (rate <= 0) return null
          const barH = Math.max(4, rate * plotH)
          return (
            <rect key={`${item.id}-err`} x={x - 3.5} y={padY + plotH - barH} width={7} height={barH} rx={2} fill="rgba(251, 113, 133, 0.55)">
              <title>{`${dateLabel(item.collected_at)} · error rate ${(rate * 100).toFixed(1)}%`}</title>
            </rect>
          )
        })}
        {chronological.every(i=>i.p99_ms!=null)&&<><polygon points={area} fill="url(#p99-area-grad)" />
        <polyline points={polyline} fill="none" stroke="#6ea8ff" strokeWidth="2.4" strokeLinejoin="round" /></>}
        {p99Points.map(({ x, y, item }) => item.p99_ms!=null&&(
          <circle key={item.id} cx={x} cy={y} r={3} fill="#9fc2ff">
            <title>{`${dateLabel(item.collected_at)} · p99 ${(item.p99_ms ?? 0).toFixed(0)} ms · errors ${item.error_rate==null?'—':(item.error_rate * 100).toFixed(1)+'%'}`}</title>
          </circle>
        ))}
      </svg>
    </div>
  )
}

function MetricsSection({ token, service }: { token: string; service: Service | undefined }) {
  const [hours, setHours] = useState('1')
  const [rangeEnd, setRangeEnd] = useState(Date.now)
  const since = new Date(rangeEnd - Number(hours) * 3_600_000).toISOString()
  const response = useResource<{ items: MetricPoint[] }>(
    service ? `/services/${service.id}/metrics?limit=500&since=${encodeURIComponent(since)}` : null,
    token,
  )
  const items = response?.data?.items ?? []
  const latest = items[0]

  return (
    <Panel>
      <div className="panel-heading">
        <div>
          <h2>Metric snapshots</h2>
          <p>Rolling window telemetry collected from Prometheus and service `/metrics` endpoints.</p>
        </div>
        <div className="control-bar">
          <label className="provider">
            Time range
            <select value={hours} onChange={(event) => { setHours(event.target.value); setRangeEnd(Date.now()) }}>
              <option value="1">Last hour</option>
              <option value="6">Last 6 hours</option>
              <option value="24">Last 24 hours</option>
            </select>
          </label>
          <Button onClick={() => setRangeEnd(Date.now())}>
            <RefreshCw size={14} aria-hidden="true" /> Refresh metrics
          </Button>
        </div>
      </div>

      {latest && (
        <div className="kpi-grid kpi-grid-compact">
          <MetricCard
            label="Latest p99"
            value={latest.p99_ms == null ? '—' : `${latest.p99_ms.toFixed(0)} ms`}
            tone={latest.p99_ms && latest.p99_ms > 500 ? 'amber' : 'blue'}
          />
          <MetricCard
            label="5xx error rate"
            value={latest.error_rate === null ? '—' : `${(latest.error_rate * 100).toFixed(1)}%`}
            tone={latest.error_rate && latest.error_rate > 0.05 ? 'rose' : 'green'}
          />
          <MetricCard label="Window requests" value={latest.request_count ?? '—'} />
          <MetricCard
            label="DB pool slots"
            value={latest.db_connection_pool_available ?? '—'}
            tone={latest.db_connection_pool_available !== null && latest.db_connection_pool_available <= 2 ? 'rose' : 'neutral'}
          />
        </div>
      )}

      {items.length > 1 && <MetricsTrendChart items={items} sloMs={service?.slo_latency_p99_ms} />}

      {response?.error ? (
        <p className="notice notice-error" role="alert">{response.error}</p>
      ) : !response ? (
        <Skeleton label="Loading metrics" />
      ) : items.length ? (
        <div className="table-wrap">
          <table>
            <thead>
              <tr><th>Collected</th><th>Requests</th><th>5xx rate</th><th>p95</th><th>p99</th><th>Collection</th></tr>
            </thead>
            <tbody>
              {items.map((row) => (
                <tr key={row.id} className={row.error_rate && row.error_rate > 0.05 ? 'row-alert' : undefined}>
                  <td><time dateTime={row.collected_at}>{dateLabel(row.collected_at)}</time></td>
                  <td>{row.request_count ?? '—'}</td>
                  <td>{row.error_rate === null ? '—' : `${(row.error_rate * 100).toFixed(1)}%`}</td>
                  <td>{row.p95_ms === null ? '—' : `${row.p95_ms.toFixed(0)} ms`}</td>
                  <td>{row.p99_ms == null ? '—' : `${row.p99_ms.toFixed(0)} ms`}</td>
                  <td><Status state={row.collection_status} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <Empty icon={Activity}>No metrics in this range.</Empty>
      )}
    </Panel>
  )
}

function LogsSection({ token, service }: { token: string; service: Service | undefined }) {
  const [filter, setFilter] = useState('')
  const [debouncedFilter, setDebouncedFilter] = useState('')
  const [level, setLevel] = useState('')
  const [refresh, setRefresh] = useState(0)
  const [autoRefresh, setAutoRefresh] = useState(false)

  useEffect(() => {
    const timer = window.setTimeout(() => setDebouncedFilter(filter), 250)
    return () => window.clearTimeout(timer)
  }, [filter])

  useEffect(() => {
    if (!autoRefresh) return
    const timer = window.setInterval(() => setRefresh((count) => count + 1), 5000)
    return () => window.clearInterval(timer)
  }, [autoRefresh])

  const params = new URLSearchParams({ limit: '100', service: service?.id ?? '', level, query: debouncedFilter, refresh: String(refresh) })
  const response = useResource<{ items: LogEntry[]; buffer_available: boolean }>(service ? `/logs?${params}` : null, token)
  const entries = response?.data?.items

  return (
    <Panel>
      <div className="panel-heading">
        <div>
          <h2>Recent logs</h2>
          <p>Live Redis log stream merged with persisted error snapshots.</p>
        </div>
        {response?.data && (
          <Pill tone={response.data.buffer_available ? 'green' : 'amber'} pulse={response.data.buffer_available}>
            {response.data.buffer_available ? 'Redis stream active' : 'PostgreSQL fallback'}
          </Pill>
        )}
      </div>

      <div className="control-bar">
        <label className="provider">
          Search messages
          <input type="search" maxLength={150} value={filter} placeholder="Filter log message…" onChange={(event) => setFilter(event.target.value)} />
        </label>
        <label className="provider">
          Level
          <select value={level} onChange={(event) => setLevel(event.target.value)}>
            <option value="">All levels</option>
            <option>CRITICAL</option>
            <option>ERROR</option>
            <option>WARNING</option>
            <option>INFO</option>
            <option>DEBUG</option>
          </select>
        </label>
        <label className="provider auto-refresh-label">
          <input type="checkbox" checked={autoRefresh} onChange={(event) => setAutoRefresh(event.target.checked)} />
          Refresh every 5 seconds
        </label>
        {(filter || level) && (
          <Button variant="quiet" onClick={() => { setFilter(''); setLevel('') }}>Clear filters</Button>
        )}
      </div>

      {response?.data && !response.data.buffer_available && (
        <p className="muted">Live log buffer unavailable. Historical snapshots are available.</p>
      )}

      {response?.error ? (
        <p className="notice notice-error" role="alert">{response.error}</p>
      ) : !response ? (
        <Skeleton label="Loading logs" />
      ) : entries?.length ? (
        <div className="table-wrap">
          <table>
            <thead>
              <tr><th>Time</th><th>Level</th><th>Message</th><th>Source</th></tr>
            </thead>
            <tbody>
              {entries.map((log) => (
                <tr key={log.id}>
                  <td><time dateTime={log.timestamp}>{dateLabel(log.timestamp)}</time></td>
                  <td><Status state={log.level || 'info'} /></td>
                  <td className="log-message-cell">{log.message}</td>
                  <td><Pill tone={log.source === 'redis' ? 'blue' : 'neutral'}>{log.source}</Pill></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <Empty icon={List}>No matching log entries.</Empty>
      )}
    </Panel>
  )
}

function IncidentHistory({ rows }: { rows: Incident[] }) {
  return rows.length ? (
    <div className="table-wrap">
      <table>
        <thead>
          <tr><th>Incident</th><th>Severity</th><th>Status</th></tr>
        </thead>
        <tbody>
          {rows.map((incident) => (
            <tr key={incident.id}>
              <td><a href={`/incidents/${incident.id}`}>{incident.title}</a></td>
              <td><Status state={incident.severity} /></td>
              <td><Status state={incident.status} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  ) : (
    <Empty icon={CheckCircle2}>No incidents in this view.</Empty>
  )
}

function AnalyticsSection({ token, services }: { token: string; services: Service[] }) {
  const [days, setDays] = useState('7')
  const frequency = useResource<DailyCount[]>(`/analytics/incidents?days=${days}`, token)
  const resolution = useResource<Resolution[]>(`/analytics/mttr?days=${days}`, token)
  const serviceIncidents = useResource<ServiceDay[]>(`/analytics/service-incidents?days=${days}`, token)
  const slo = useResource<SloCompliance[]>(`/analytics/slo?days=${days}`, token)
  const serviceDays = new Map(serviceIncidents?.data?.map((row) => [`${row.service_id}/${row.day}`, row]))
  const max = Math.max(1, ...frequency?.data?.map((row) => row.count) ?? [])

  const totalIncidents = frequency?.data ? frequency.data.reduce((sum, row) => sum + row.count, 0) : '—'
  const resolvedSum = resolution?.data ? resolution.data.reduce((sum, row) => sum + row.resolved_incidents, 0) : null
  const avgMttrMinutes = resolution?.data?.length && resolvedSum
    ? (resolution.data.reduce((sum, row) => sum + row.mean_seconds * row.resolved_incidents, 0) / resolvedSum / 60).toFixed(1)
    : '—'
  const totalWindows = slo?.data?.reduce((sum, row) => sum + row.observed_windows, 0) ?? 0
  const compliantWindows = slo?.data?.reduce((sum, row) => sum + row.compliant_windows, 0) ?? 0
  const overallSlo = !slo?.data ? '—' : totalWindows ? `${((100 * compliantWindows) / totalWindows).toFixed(1)}%` : 'No data'

  return (
    <>
      <div className="panel-toolbar">
        <label className="provider">
          Period
          <select value={days} onChange={(event) => setDays(event.target.value)}>
            <option value="7">7 days</option>
            <option value="30">30 days</option>
            <option value="90">90 days</option>
          </select>
        </label>
        <div className="kpi-grid kpi-grid-compact">
          <MetricCard label={`Incidents (${days}d)`} value={totalIncidents} />
          <MetricCard label="Resolved" value={resolvedSum ?? '—'} tone="green" />
          <MetricCard label="Mean MTTR" value={avgMttrMinutes === '—' ? '—' : `${avgMttrMinutes} min`} tone="blue" />
          <MetricCard label="SLO compliance" value={overallSlo} tone={totalWindows && compliantWindows < totalWindows ? 'amber' : 'green'} />
        </div>
      </div>

      <Panel>
        <h2>Daily incidents in UTC</h2>
        {frequency?.error ? (
          <p className="notice notice-error" role="alert">{frequency.error}</p>
        ) : !frequency ? (
          <Skeleton label="Loading daily counts" />
        ) : (
          <ul className="analytics-bars">
            {frequency.data?.map((row) => (
              <li key={row.day}>
                <time dateTime={row.day}>{row.day}</time>
                <meter min={0} max={max} value={row.count} aria-label={`Incidents on ${row.day}`} />
                <span>{row.count}</span>
              </li>
            ))}
          </ul>
        )}
      </Panel>

      <Panel>
        <h2>Mean time to resolve</h2>
        {resolution?.error ? (
          <p className="notice notice-error" role="alert">{resolution.error}</p>
        ) : !resolution ? (
          <Skeleton label="Loading resolution times" />
        ) : resolution.data?.length ? (
          <div className="table-wrap">
            <table>
              <thead>
                <tr><th>Service</th><th>Resolved incidents</th><th>Mean time</th></tr>
              </thead>
              <tbody>
                {resolution.data.map((row) => (
                  <tr key={row.service_id}>
                    <td><a href={`/services/${row.service_id}`}>{row.service}</a></td>
                    <td>{row.resolved_incidents}</td>
                    <td><code>{(row.mean_seconds / 60).toFixed(2)} min</code></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty icon={CheckCircle2}>No resolved incidents with linked service evidence in this period.</Empty>
        )}
      </Panel>

      <Panel>
        <div className="panel-heading">
          <div><h2>Incidents by service and day</h2></div>
          <div className="heatmap-legend">
            <Pill>0</Pill>
            <Pill tone="blue">Moderate</Pill>
            <Pill tone="rose">High / Critical</Pill>
          </div>
        </div>
        {serviceIncidents?.error ? (
          <p className="notice notice-error" role="alert">{serviceIncidents.error}</p>
        ) : !frequency?.data || !serviceIncidents?.data ? (
          <Skeleton label="Loading service incident counts" />
        ) : (
          <div className="heatmap">
            <table>
              <thead>
                <tr>
                  <th scope="col">Service</th>
                  {frequency.data.map((row) => (
                    <th scope="col" key={row.day}><time dateTime={row.day}>{row.day.slice(5)}</time></th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {services.map((service) => (
                  <tr key={service.id}>
                    <th scope="row"><a href={`/services/${service.id}`}>{service.name}</a></th>
                    {frequency.data?.map(({ day }) => {
                      const row = serviceDays.get(`${service.id}/${day}`)
                      const count = row?.count ?? 0
                      return (
                        <td
                          key={day}
                          data-level={row?.high_or_critical ? 'high' : count ? 'moderate' : 'none'}
                          aria-label={`${count} incidents, ${row?.high_or_critical ?? 0} high or critical`}
                        >
                          {count}
                        </td>
                      )
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      <Panel>
        <h2>SLO compliance</h2>
        <p className="muted">Share of measured traffic windows meeting both availability and p99 latency objectives.</p>
        {slo?.error ? (
          <p className="notice notice-error" role="alert">{slo.error}</p>
        ) : !slo?.data ? (
          <Skeleton label="Loading SLO measurements" />
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr><th>Service</th><th>Success target</th><th>P99 target</th><th>Observed windows</th><th>Compliance</th></tr>
              </thead>
              <tbody>
                {slo.data.map((row) => {
                  const pct = row.observed_windows ? (100 * row.compliant_windows) / row.observed_windows : null
                  return (
                    <tr key={row.service_id}>
                      <td><a href={`/services/${row.service_id}`}>{row.service}</a></td>
                      <td>{(row.success_target * 100).toFixed(1)}%</td>
                      <td>{row.p99_target_ms} ms</td>
                      <td>{row.observed_windows}</td>
                      <td>
                        {pct === null ? (
                          <Pill>No data</Pill>
                        ) : (
                          <Pill tone={pct >= 99 ? 'green' : pct >= 90 ? 'amber' : 'rose'}>{pct.toFixed(1)}%</Pill>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
    </>
  )
}

function ExperimentsSection({ token }: { token: string }) {
  const response = useResource<ExperimentResult[]>('/experiments', token)
  if (response?.error) return <p className="notice notice-error" role="alert">{response.error}</p>
  if (!response?.data) return <Panel><Skeleton label="Loading experiment trials" /></Panel>
  if (!response.data.length) return <Panel><Empty icon={FlaskConical}>No experiment trials have been recorded.</Empty></Panel>

  const passed = response.data.filter((row) => !['blocked', 'failed'].includes(row.status.toLowerCase())).length
  return (
    <>
      <div className="kpi-grid kpi-grid-compact">
        <MetricCard label="Recorded trials" value={response.data.length} />
        <MetricCard label="Completed / detected" value={passed} tone="green" />
        <MetricCard label="Formal protocol rows" value={response.data.filter((row) => row.formal_study).length} tone="blue" />
      </div>
      <Panel>
        <div className="table-wrap">
          <table>
            <thead>
              <tr><th>Scenario</th><th>Detection mode</th><th>Run</th><th>Protocol</th><th>Outcome</th><th>Detection time</th></tr>
            </thead>
            <tbody>
              {response.data.map((row, index) => (
                <tr key={`${row.file}/${row.scenario}/${row.mode}/${row.repetition}/${index}`}>
                  <td><strong>{row.scenario}</strong></td>
                  <td><code>{row.mode}</code></td>
                  <td>{row.repetition}</td>
                  <td><Pill tone={row.formal_study ? 'blue' : 'neutral'}>{row.formal_study ? 'Formal study' : 'Pilot'}</Pill></td>
                  <td><Status state={row.status} /></td>
                  <td><code>{row.detection_ms === null ? '—' : `${row.detection_ms} ms`}</code></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>
    </>
  )
}

function AnalysesSection({ token }: { token: string }) {
  const response = useResource<SavedAnalysis[]>('/analysis', token)
  if (response?.error) return <p className="notice notice-error" role="alert">{response.error}</p>
  if (!response) return <Panel><Skeleton label="Loading diagnoses" /></Panel>
  if (!response.data?.length) return <Panel><Empty icon={Sparkles}>No saved diagnoses.</Empty></Panel>

  const liveCount = response.data.filter((row) => !row.is_mock && row.rca_mode === 'RCA_AI').length
  const mockCount = response.data.filter((row) => row.is_mock).length
  return (
    <>
      <div className="kpi-grid kpi-grid-compact">
        <MetricCard label="Saved diagnoses" value={response.data.length} />
        <MetricCard label="Offline baseline" value={response.data.length - liveCount - mockCount} tone="blue" />
        <MetricCard label="Mock / Live AI" value={`${mockCount} / ${liveCount}`} tone="green" />
      </div>
      <Panel>
        <div className="table-wrap">
          <table>
            <thead>
              <tr><th>Incident</th><th>Mode</th><th>Confidence</th><th>Duration</th><th>Saved</th></tr>
            </thead>
            <tbody>
              {response.data.map((row) => (
                <tr key={row.incident_id}>
                  <td><a href={`/incidents/${row.incident_id}`}>{row.title}</a></td>
                  <td>
                    <Pill tone={row.is_mock ? 'amber' : row.rca_mode === 'RCA_AI' ? 'green' : 'blue'}>
                      {row.is_mock
                        ? 'Mock provider'
                        : row.rca_mode === 'RCA_AI'
                          ? 'Live provider'
                          : row.rca_mode === 'RCA_BASELINE'
                            ? 'Offline baseline'
                            : row.rca_mode || 'Unknown'}
                    </Pill>
                  </td>
                  <td><code>{row.adjusted_confidence === null ? '—' : `${Math.round(row.adjusted_confidence * 100)}%`}</code></td>
                  <td><code>{row.analysis_duration_ms === null ? '—' : `${row.analysis_duration_ms} ms`}</code></td>
                  <td><time dateTime={row.saved_at}>{dateLabel(row.saved_at)}</time></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>
    </>
  )
}

export default function MonitoringPages({ token, path }: { token: string; path: string }) {
  const view = path.split('/')[1]
  const serviceId = path.split('/')[2]
  const [selection, setSelection] = useState('')
  const services = useResource<Service[]>('/services', token)
  const health = useResource<TargetHealth[]>(
    !publicDemo && ['dashboard', 'services', 'dependencies'].includes(view) ? '/metrics/summary' : null,
    token,
  )
  const targetKey = serviceId || selection
  const selected = services?.data?.find((item) => item.id === targetKey || item.name === targetKey)
    || (!serviceId ? services?.data?.find((item) => item.name === 'order-service') || services?.data?.[0] : undefined)
  const incidentPath = view === 'dashboard'
    ? '/incidents?limit=100'
    : view === 'services' && serviceId && selected
      ? `/services/${encodeURIComponent(selected.id)}/incidents?limit=50`
      : null
  const incidents = useResource<{ items: Incident[] }>(incidentPath, token)
  const topology = useResource<{ nodes: Service[]; edges: TopologyEdge[] }>((!publicDemo&&['dependencies','dashboard'].includes(view)) ? '/dependencies' : null, token)
  const dashboard=view==='dashboard'&&!publicDemo
  const samples=useResource<{items:MetricPoint[]}>(dashboard&&selected?'/services/'+selected.id+'/metrics?limit=40':null,token)
  const recent=samples?.data?.items[0]
  const saved=useResource<SavedAnalysis[]>(dashboard?'/analysis':null,token)
  const [alerts,setAlerts]=useState<Record<string,string>>({})
  useEffect(()=>{
    if(!topology?.data)return
    let active=true
    const next:Record<string,string>={}
    void Promise.all(topology.data.nodes.map(async service=>{
      const result=await request<{items:Incident[]}>('/services/'+service.id+'/incidents?limit=50',token).catch(()=>null)
      const open=result?.items.filter(i=>!['RESOLVED','FALSE_POSITIVE'].includes(i.status))
      if(open?.length)next[service.id]=(open.find(i=>['HIGH','CRITICAL'].includes(i.severity))??open[0]).severity
    })).then(()=>{if(active)setAlerts(next)})
    return ()=>{active=false}
  },[topology,token])
  const targets = health?.data || []

  const titleMap: Record<string, { title: string; section: string; desc: string }> = {
    dashboard: {
      title: 'Dashboard',
      section: 'Dashboard',
      desc: publicDemo
        ? 'Open the saved S1 checkout incident to inspect its synthetic evidence and offline diagnosis.'
        : 'Live service health, scrape target status, and active reliability posture.',
    },
    services: { title: 'Services', section: 'Services', desc: 'Registered services, Prometheus targets, and per-service telemetry drilldowns.' },
    metrics: { title: 'Metrics', section: 'Metrics', desc: 'Rolling HTTP latency trends, 5xx rates, and PostgreSQL pool headroom.' },
    logs: { title: 'Logs', section: 'Logs', desc: 'Real-time Redis stream unified with persisted snapshot logs.' },
    dependencies: { title: 'Dependencies', section: 'Dependencies', desc: 'Service mesh topology augmented with recent OpenTelemetry trace spans.' },
    analytics: { title: 'Analytics', section: 'Analytics', desc: 'Incident frequency, mean time to resolve, service heatmap, and SLOs.' },
    'ai-analysis': { title: 'Saved diagnoses', section: 'AI Analysis', desc: 'Evidence-grounded root cause diagnoses stored in PostgreSQL.' },
    experiments: { title: 'Experiments', section: 'Experiments', desc: 'Benchmark results captured across detection and ablation runs.' },
  }
  const meta = titleMap[view] ?? { title: 'Monitoring', section: 'Monitoring', desc: '' }
  const headingTitle = serviceId && selected ? selected.display_name || selected.name : meta.title
  const upTargets = targets.filter((target) => target.up).length
  const openIncidents = incidents?.data
    ? incidents.data.items.filter((item) => !['RESOLVED', 'FALSE_POSITIVE'].includes(item.status)).length
    : null

  return (
    <article className="monitoring">
      <PageHeading
        section={meta.section}
        title={headingTitle}
        description={meta.desc}
        action={
          (view === 'metrics' || view === 'logs') && services?.data ? (
            <div className="provider">
              <label htmlFor="monitor-service">Service</label>
              <select id="monitor-service" value={selected?.id ?? ''} onChange={(event) => setSelection(event.target.value)}>
                {services.data.map((service) => (
                  <option key={service.id} value={service.id}>{service.name}</option>
                ))}
              </select>
            </div>
          ) : undefined
        }
      />

      {services?.error ? (
        <p className="notice notice-error" role="alert">{services.error}</p>
      ) : !services && (
        <Skeleton label="Loading services" />
      )}
      {health?.error && <p className="notice notice-error" role="alert">{health.error}</p>}

      {view === 'dashboard' && (
        <>
          <div className="kpi-grid">
            <MetricCard
              label={publicDemo ? 'Live telemetry' : 'Service scrape targets up'}
              value={publicDemo ? 'Disabled' : health?.data ? `${upTargets} / ${targets.length}` : '—'}
              tone={targets.length && upTargets === targets.length ? 'green' : targets.length ? 'amber' : 'neutral'}
            />
            <MetricCard label="Registered services" value={services?.data?.length ?? '—'} />
            <MetricCard label="Recent incidents" value={incidents?.data?.items.length ?? '—'} />
            <MetricCard label="Active unresolved" value={openIncidents ?? '—'} tone={openIncidents ? 'rose' : 'green'} />
          </div>

          {dashboard&&<div className="overview">
            <Panel><div className="panel-heading"><h2>Request telemetry</h2>
              <select aria-label="Dashboard service" value={selected?.id??''} onChange={e=>setSelection(e.target.value)}>{services?.data?.map(s=><option key={s.id} value={s.id}>{s.name}</option>)}</select></div>
              {recent?<><p>{dateLabel(recent.collected_at)} · p99 {recent.p99_ms==null?'—':recent.p99_ms.toFixed(1)+' ms'} · Errors {recent.error_rate==null?'—':(100*recent.error_rate).toFixed(2)+'%'}</p>
              <MetricsTrendChart items={samples?.data?.items??[]} sloMs={selected?.slo_latency_p99_ms}/></>:<p>{samples?.error||(samples?'No recorded windows':'Loading telemetry…')}</p>}
              <h3>Severity · recent incidents</h3>
              {Array.from(new Set(incidents?.data?.items.map(i=>i.severity))).map(level=><div className="severity" key={level}><Status state={level}/><meter max={incidents?.data?.items.length} value={incidents?.data?.items.filter(i=>i.severity===level).length}/>{incidents?.data?.items.filter(i=>i.severity===level).length}</div>)}
              {!incidents?.data?.items.length&&<p>No incident distribution available</p>}
            </Panel>
            <Panel><div className="panel-heading"><h2>Service topology</h2><a href="/dependencies">Explore ↗</a></div>
            {topology?.data?.nodes.length?<Suspense fallback={<Skeleton/>}><TopologyGraph services={topology.data.nodes} edges={topology.data.edges} token={token} targets={targets} alerts={alerts}/></Suspense>:<p>{topology?.error||(topology?'No mapped services':'Loading network…')}</p>}</Panel>
          </div>}
          {dashboard&&<Panel><div className="panel-heading"><h2>Recent diagnoses</h2><a href="/ai-analysis">View all ↗</a></div>
            {saved?.data?.slice(0,3).map(d=><a className="saved-row" key={d.incident_id} href={'/incidents/'+d.incident_id}>{d.title}<small>{d.is_mock?'Mock':d.rca_mode} · {dateLabel(d.saved_at)}</small></a>)}
            {!saved?.data?.length&&<p>{saved?.error||(saved?'No saved diagnoses':'Loading diagnoses…')}</p>}</Panel>}
          {!publicDemo && !!services?.data?.length && (
            <div className="service-mesh-grid">
              {services.data.map((service) => (
                <a className="service-mesh-card" key={service.id} href={`/services/${service.id}`}>
                  <div className="mesh-card-top">
                    <strong>{service.display_name || service.name}</strong>
                    <HealthBadge service={service} targets={targets} />
                  </div>
                  <div className="mesh-card-meta">
                    <code>{service.service_type}</code>
                    <span>{service.slo_latency_p99_ms ? `p99 <= ${service.slo_latency_p99_ms}ms` : 'Core dependency'}</span>
                  </div>
                </a>
              ))}
            </div>
          )}

          <Panel>
            <div className="panel-heading">
              <div><h2>{publicDemo ? 'Synthetic incidents' : 'Recent incidents'}</h2>
                {!publicDemo && <p>Latest operational and synthetic incidents across services.</p>}</div>
            </div>
            {incidents?.error ? (
              <p className="notice notice-error" role="alert">{incidents.error}</p>
            ) : !incidents ? (
              <Skeleton label="Loading incidents" />
            ) : (
              <IncidentHistory rows={incidents.data?.items ?? []} />
            )}
          </Panel>

          {!publicDemo && <Panel>
            <div className="panel-heading"><div><h2>Service status</h2></div></div>
            {services?.data && <ServiceTable services={services.data} targets={targets} />}
          </Panel>}
        </>
      )}

      {view === 'services' && !serviceId && services?.data && (
        <Panel><ServiceTable services={services.data} targets={targets} /></Panel>
      )}
      {view === 'services' && serviceId && !selected && services?.data && (
        <Panel><Empty icon={AlertTriangle}>Service unavailable.</Empty></Panel>
      )}
      {view === 'services' && serviceId && selected && (
        <>
          <Panel><ServiceTable services={[selected]} targets={targets} /></Panel>
          <MetricsSection token={token} service={selected} />
          <LogsSection token={token} service={selected} />
          <Panel>
            <h2>Incident history</h2>
            {incidents?.error ? (
              <p className="notice notice-error" role="alert">{incidents.error}</p>
            ) : !incidents ? (
              <Skeleton label="Loading incidents" />
            ) : (
              <IncidentHistory rows={incidents.data?.items ?? []} />
            )}
          </Panel>
        </>
      )}

      {view === 'metrics' && selected && <MetricsSection token={token} service={selected} />}
      {view === 'logs' && selected && <LogsSection token={token} service={selected} />}
      {view === 'analytics' && <AnalyticsSection token={token} services={services?.data ?? []} />}
      {view === 'ai-analysis' && <AnalysesSection token={token} />}
      {view === 'experiments' && <ExperimentsSection token={token} />}

      {view === 'dependencies' && (
        topology?.error ? (
          <p className="notice notice-error" role="alert">{topology.error}</p>
        ) : !topology ? (
          <Panel><Skeleton label="Loading topology" /></Panel>
        ) : topology.data && topology.data.nodes.length > 0 ? (
          <>
            <Panel>
              <div className="panel-heading">
                <div>
                  <h2>Service dependency graph</h2>
                  <p>Select a service to inspect its dependencies. Red and amber mark active incident severity. Grey indicates unknown health.</p>
                </div>
                <div className="heatmap-legend">
                  <Pill tone="amber">Critical dependency</Pill>
                  <Pill tone="green">Up</Pill>
                  <Pill tone="rose">Down</Pill>
                </div>
              </div>
              <Suspense fallback={<Skeleton label="Loading dependency graph" />}>
                <TopologyGraph services={topology.data.nodes} edges={topology.data.edges} targets={targets} token={token} alerts={alerts} />
              </Suspense>
            </Panel>
            <ul className="topology">
              {topology.data.nodes
                .filter((node) => topology.data?.edges.some((edge) => edge.source_service_id === node.id))
                .map((node) => (
                  <li key={node.id}>
                    <h2>
                      <a href={`/services/${node.id}`}>{node.name}</a> <HealthBadge service={node} targets={targets} />
                    </h2>
                    <ul>
                      {topology.data?.edges
                        .filter((edge) => edge.source_service_id === node.id)
                        .map((edge) => {
                          const target = topology.data?.nodes.find((item) => item.id === edge.target_service_id)
                          return (
                            target && (
                              <li key={target.id}>
                                → <a href={`/services/${target.id}`}>{target.name}</a>
                                <small>
                                  {edge.dependency_type}
                                  {edge.is_critical && ' · Critical'} · <HealthBadge service={target} targets={targets} />
                                </small>
                                {edge.last_observed_at && <small>Traced {dateLabel(edge.last_observed_at)}</small>}
                              </li>
                            )
                          )
                        })}
                    </ul>
                  </li>
                ))}
            </ul>
          </>
        ) : (
          <Panel>
            <Empty icon={GitFork}>
              <Database size={16} aria-hidden="true" /> No mapped dependencies.
            </Empty>
          </Panel>
        )
      )}
    </article>
  )
}
