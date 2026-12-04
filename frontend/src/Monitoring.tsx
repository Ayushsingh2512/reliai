import { useEffect, useState } from 'react'
import { Controls, MarkerType, Position, ReactFlow } from '@xyflow/react'
import type { Edge as FlowEdge, Node } from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { request } from './api'

type Service = {
  id: string
  name: string
  display_name: string | null
  service_type: string
  prometheus_job: string | null
  slo_availability: number | null
  slo_latency_p99_ms: number | null
}
type Edge = { source_service_id: string; target_service_id: string; dependency_type: string; is_critical: boolean; last_observed_at: string | null }
type Target = { job: string; up: boolean }
type Metric = {
  id: string
  collected_at: string
  request_count: number | null
  error_rate: number | null
  p95_ms: number | null
  p99_ms: number | null
  collection_status: string
}
type Log = { id: string; timestamp: string; level: string | null; message: string | null; source: string }
type Incident = { id: string; title: string; severity: string; status: string; resolved_at: string | null }
type DailyCount = { day: string; count: number }
type ServiceDay = DailyCount & { service_id: string; high_or_critical: number }
type Resolution = { service_id: string; service: string; resolved_incidents: number; mean_seconds: number }
type SavedAnalysis = { incident_id: string; title: string; saved_at: string; rca_mode: string | null;
  is_mock: boolean; adjusted_confidence: number | null; analysis_duration_ms: number | null }

function useResource<T>(path: string | null, token: string) {
  const [state, setState] = useState<{ path: string; data?: T; error?: string }>()
  useEffect(() => {
    if (!path) return
    let canceled = false
    void request<T>(path, token).then(
      (data) => { if (!canceled) setState({ path, data }) },
      (cause: unknown) => { if (!canceled) setState({ path, error: cause instanceof Error ? cause.message : 'Request failed' }) },
    )
    return () => { canceled = true }
  }, [path, token])
  return state?.path === path ? state : undefined
}

function dateLabel(value: string) {
  return new Date(/Z$|[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`).toLocaleString()
}

function targetStatus(service: Service, targets: Target[]) {
  const rows = targets.filter((target) => target.job === service.prometheus_job)
  return rows.length === 0 ? 'Unknown' : rows.every((row) => row.up) ? 'Up' : 'Down'
}

function Health({ service, targets }: { service: Service; targets: Target[] }) {
  return <span>{targetStatus(service, targets)}</span>
}

function DependencyGraph({ services, edges, targets }: { services: Service[]; edges: Edge[]; targets: Target[] }) {
  const columns = [0, 0, 0]
  const nodes: Node[] = services.map((service) => {
    const column = service.service_type === 'gateway' ? 0 : service.service_type === 'api' ? 1 : 2
    return {
      id: service.id,
      position: { x: column * 260, y: columns[column]++ * 110 },
      sourcePosition: Position.Right,
      targetPosition: Position.Left,
      className: `service-node health-${targetStatus(service, targets).toLowerCase()}`,
      ariaLabel: service.name,
      data: { label: <a href={`/services/${service.id}`} title={`${service.display_name || service.name} · ${service.service_type}`}>
        {service.name}<small><Health service={service} targets={targets} /></small>
      </a> },
    }
  })
  const connections: FlowEdge[] = edges.map((edge) => {
    const color = edge.is_critical ? '#ffc780' : '#9bb0ca'
    return {
      id: `${edge.source_service_id}-${edge.target_service_id}`,
      source: edge.source_service_id, target: edge.target_service_id,
      label: edge.dependency_type,
      ariaLabel: `${edge.is_critical ? 'Critical ' : ''}${edge.dependency_type} dependency`,
      markerEnd: { type: MarkerType.ArrowClosed, color },
      style: { stroke: color, strokeWidth: edge.is_critical ? 2.5 : 1.5 },
    }
  })
  return <div className="dependency-graph" role="region" aria-label="Service topology">
    <ReactFlow
      nodes={nodes} edges={connections} colorMode="dark" fitView
      nodesDraggable={false} nodesConnectable={false} elementsSelectable={false} deleteKeyCode={null}
    >
      <Controls showInteractive={false} />
    </ReactFlow>
  </div>
}

function ServiceTable({ services, targets }: { services: Service[]; targets: Target[] }) {
  return services.length ? (
    <table><thead><tr><th>Service</th><th>Type</th><th>Scrape health</th><th>Availability SLO</th></tr></thead>
      <tbody>{services.map((service) => (
        <tr key={service.id}>
          <td><a href={`/services/${service.id}`}>{service.display_name || service.name}</a></td>
          <td>{service.service_type}</td>
          <td><Health service={service} targets={targets} /></td>
          <td>{service.slo_availability === null ? '—' : `${service.slo_availability}%`}</td>
        </tr>
      ))}</tbody>
    </table>
  ) : <p className="muted">No registered services.</p>
}

function Metrics({ token, service }: { token: string; service: Service | undefined }) {
  const [hours, setHours] = useState('1')
  const [rangeEnd, setRangeEnd] = useState(Date.now)
  const since = new Date(rangeEnd - Number(hours) * 3_600_000).toISOString()
  const response = useResource<{ items: Metric[] }>(
    service ? `/services/${service.id}/metrics?limit=500&since=${encodeURIComponent(since)}` : null, token,
  )
  return <section>
    <h2>Metric snapshots</h2>
    <label className="provider">Time range
      <select value={hours} onChange={(event) => { setHours(event.target.value); setRangeEnd(Date.now()) }}>
        <option value="1">Last hour</option><option value="6">Last 6 hours</option><option value="24">Last 24 hours</option>
      </select>
    </label>
    <button onClick={() => setRangeEnd(Date.now())}>Refresh metrics</button>
    {response?.error ? <p role="alert">{response.error}</p> : !response ? <p>Loading metrics…</p>
      : response.data?.items.length ? (
        <table><thead><tr><th>Collected</th><th>Requests</th><th>5xx rate</th><th>p95</th><th>p99</th><th>Collection</th></tr></thead>
          <tbody>{response.data.items.map((row) => (
            <tr key={row.id}><td>{dateLabel(row.collected_at)}</td><td>{row.request_count ?? '—'}</td>
              <td>{row.error_rate === null ? '—' : `${(row.error_rate * 100).toFixed(1)}%`}</td>
              <td>{row.p95_ms === null ? '—' : `${row.p95_ms.toFixed(0)} ms`}</td>
              <td>{row.p99_ms == null ? '—' : `${row.p99_ms.toFixed(0)} ms`}</td><td>{row.collection_status}</td></tr>
          ))}</tbody>
        </table>
      ) : <p className="muted">No metrics in this range.</p>}
  </section>
}

function Logs({ token, service }: { token: string; service: Service | undefined }) {
  const [filter, setFilter] = useState('')
  const [level, setLevel] = useState('')
  const [refresh, setRefresh] = useState(0)
  const [autoRefresh, setAutoRefresh] = useState(false)
  useEffect(() => {
    if (!autoRefresh) return
    const timer = window.setInterval(() => setRefresh((count) => count + 1), 5000)
    return () => window.clearInterval(timer)
  }, [autoRefresh])
  const params = new URLSearchParams({ limit: '100', service: service?.id ?? '', level, query: filter, refresh: String(refresh) })
  const response = useResource<{ items: Log[]; buffer_available: boolean }>(service ? `/logs?${params}` : null, token)
  const entries = response?.data?.items
  return <section>
    <h2>Recent logs</h2>
    <label className="provider">Search messages <input type="search" value={filter} onChange={(event) => setFilter(event.target.value)} /></label>
    <label className="provider">Level <select value={level} onChange={(event) => setLevel(event.target.value)}>
      <option value="">All levels</option><option>ERROR</option><option>WARNING</option><option>INFO</option>
    </select></label>
    <label className="provider"><input type="checkbox" checked={autoRefresh} onChange={(event) => setAutoRefresh(event.target.checked)} /> Refresh every 5 seconds</label>
    {response?.data && !response.data.buffer_available && <p className="muted">Live log buffer unavailable. Historical snapshots are available.</p>}
    {response?.error ? <p role="alert">{response.error}</p> : !response ? <p>Loading logs…</p>
      : entries?.length ? <table><thead><tr><th>Time</th><th>Level</th><th>Message</th><th>Source</th></tr></thead>
        <tbody>{entries.map((log) => (
          <tr key={log.id}><td>{dateLabel(log.timestamp)}</td><td>{log.level || '—'}</td><td>{log.message}</td><td>{log.source}</td></tr>
        ))}</tbody>
      </table> : <p className="muted">No matching log entries.</p>}
  </section>
}

function IncidentHistory({ rows }: { rows: Incident[] }) {
  return rows.length ? <ul>{rows.map((incident) => (
    <li key={incident.id}><a href={`/incidents/${incident.id}`}>{incident.title}</a> · {incident.severity} · {incident.status}</li>
  ))}</ul> : <p className="muted">No incidents in this view.</p>
}

type SloCompliance = {
  service_id: string; service: string; observed_windows: number; compliant_windows: number;
  success_target: number; p99_target_ms: number
}

type ExperimentResult = {
  file: string; status: string; scenario: string; mode: string; repetition: number;
  formal_study: boolean; detection_ms: number | null
}

function Analytics({ token, services }: { token: string; services: Service[] }) {
  const [days, setDays] = useState('7')
  const frequency = useResource<DailyCount[]>(`/analytics/incidents?days=${days}`, token)
  const resolution = useResource<Resolution[]>(`/analytics/mttr?days=${days}`, token)
  const serviceIncidents = useResource<ServiceDay[]>(`/analytics/service-incidents?days=${days}`, token)
  const slo = useResource<SloCompliance[]>(`/analytics/slo?days=${days}`, token)
  const serviceDays = new Map(serviceIncidents?.data?.map((row) => [`${row.service_id}/${row.day}`, row]))
  const max = Math.max(1, ...frequency?.data?.map((row) => row.count) ?? [])
  return <>
    <label className="provider">Period <select value={days} onChange={(event) => setDays(event.target.value)}>
      <option value="7">7 days</option><option value="30">30 days</option><option value="90">90 days</option>
    </select></label>
    <section><h2>Daily incidents in UTC</h2>
      {frequency?.error ? <p role="alert">{frequency.error}</p> : !frequency ? <p>Loading daily counts…</p>
        : <ul className="analytics-bars">{frequency.data?.map((row) => <li key={row.day}>
          <time dateTime={row.day}>{row.day}</time><meter min={0} max={max} value={row.count} aria-label={`Incidents on ${row.day}`} />
          <span>{row.count}</span>
        </li>)}</ul>}
    </section>
    <section><h2>Mean time to resolve</h2>
      {resolution?.error ? <p role="alert">{resolution.error}</p> : !resolution ? <p>Loading resolution times…</p>
        : resolution.data?.length ? <table><thead><tr><th>Service</th><th>Resolved incidents</th><th>Mean time</th></tr></thead><tbody>
          {resolution.data.map((row) => <tr key={row.service_id}><td><a href={`/services/${row.service_id}`}>{row.service}</a></td>
            <td>{row.resolved_incidents}</td><td>{(row.mean_seconds / 60).toFixed(2)} min</td></tr>)}
        </tbody></table> : <p className="muted">No resolved incidents with linked service evidence in this period.</p>}
    </section>
    <section><h2>Incidents by service and day</h2>
      {serviceIncidents?.error ? <p role="alert">{serviceIncidents.error}</p>
        : !frequency?.data || !serviceIncidents?.data ? <p>Loading service incident counts…</p>
        : <div className="heatmap"><table>
          <thead><tr><th scope="col">Service</th>{frequency.data.map((row) =>
            <th scope="col" key={row.day}><time dateTime={row.day}>{row.day.slice(5)}</time></th>)}</tr></thead>
          <tbody>{services.map((service) => <tr key={service.id}>
            <th scope="row"><a href={`/services/${service.id}`}>{service.name}</a></th>
            {frequency.data?.map(({ day }) => {
              const row = serviceDays.get(`${service.id}/${day}`)
              const count = row?.count ?? 0
              return <td key={day} data-level={row?.high_or_critical ? 'high' : count ? 'moderate' : 'none'}
                aria-label={`${count} incidents, ${row?.high_or_critical ?? 0} high or critical`}>{count}</td>
            })}
          </tr>)}</tbody>
        </table></div>}
    </section>
    <section><h2>SLO compliance</h2>
      <p>Share of measured traffic windows that met both objectives.</p>
      {slo?.error ? <p role="alert">{slo.error}</p> : !slo?.data ? <p>Loading SLO measurements…</p>
        : <table><thead><tr><th>Service</th><th>Success target</th><th>P99 target</th><th>Observed windows</th>
          <th>Compliance</th></tr></thead>
          <tbody>{slo.data.map((row) => <tr key={row.service_id}>
            <td><a href={`/services/${row.service_id}`}>{row.service}</a></td>
            <td>{(row.success_target * 100).toFixed(1)}%</td><td>{row.p99_target_ms} ms</td>
            <td>{row.observed_windows}</td><td>{row.observed_windows
              ? `${(100 * row.compliant_windows / row.observed_windows).toFixed(1)}%` : 'No data'}</td>
          </tr>)}</tbody></table>}
    </section>
  </>
}

function Experiments({ token }: { token: string }) {
  const response = useResource<ExperimentResult[]>('/experiments', token)
  if (response?.error) return <p role="alert">{response.error}</p>
  if (!response?.data) return <p>Loading experiment trials…</p>
  if (!response.data.length) return <p className="muted">No experiment trials have been recorded.</p>
  return <table><thead><tr><th>Scenario</th><th>Detection mode</th><th>Run</th><th>Protocol</th>
    <th>Outcome</th><th>Detection time</th></tr></thead><tbody>
    {response.data.map((row, index) => <tr key={`${row.file}/${row.scenario}/${row.mode}/${row.repetition}/${index}`}>
      <td>{row.scenario}</td><td>{row.mode}</td><td>{row.repetition}</td>
      <td>{row.formal_study ? 'Formal study' : 'Pilot'}</td>
      <td>{row.status.replace(/_/g, ' ')}</td>
      <td>{row.detection_ms === null ? '—' : `${row.detection_ms} ms`}</td>
    </tr>)}
  </tbody></table>
}

function Analyses({ token }: { token: string }) {
  const response = useResource<SavedAnalysis[]>('/analysis', token)
  if (response?.error) return <p role="alert">{response.error}</p>
  if (!response) return <p>Loading diagnoses…</p>
  if (!response.data?.length) return <p className="muted">No saved diagnoses.</p>
  return <table><thead><tr><th>Incident</th><th>Mode</th><th>Confidence</th><th>Duration</th><th>Saved</th></tr></thead>
    <tbody>{response.data.map((row) => <tr key={row.incident_id}>
      <td><a href={`/incidents/${row.incident_id}`}>{row.title}</a></td>
      <td>{row.is_mock ? 'Mock provider' : row.rca_mode === 'RCA_AI' ? 'Live provider'
        : row.rca_mode === 'RCA_BASELINE' ? 'Offline baseline' : row.rca_mode || 'Unknown'}</td>
      <td>{row.adjusted_confidence === null ? '—' : `${Math.round(row.adjusted_confidence * 100)}%`}</td>
      <td>{row.analysis_duration_ms === null ? '—' : `${row.analysis_duration_ms} ms`}</td>
      <td>{dateLabel(row.saved_at)}</td>
    </tr>)}</tbody>
  </table>
}

export default function Monitoring({ token, path }: { token: string; path: string }) {
  const view = path.split('/')[1]
  const serviceId = path.split('/')[2]
  const [selection, setSelection] = useState('')
  const services = useResource<Service[]>('/services', token)
  const health = useResource<Target[]>(['dashboard', 'services', 'dependencies'].includes(view) ? '/metrics/summary' : null, token)
  const incidentPath = view === 'dashboard' ? '/incidents?limit=20'
    : view === 'services' && serviceId ? `/services/${encodeURIComponent(serviceId)}/incidents?limit=20` : null
  const incidents = useResource<{ items: Incident[] }>(incidentPath, token)
  const topology = useResource<{ nodes: Service[]; edges: Edge[] }>(view === 'dependencies' ? '/dependencies' : null, token)
  const selected = services?.data?.find((item) => item.id === (serviceId || selection))
    || (!serviceId ? services?.data?.find((item) => item.name === 'order-service') || services?.data?.[0] : undefined)
  const targets = health?.data || []
  const title = ({ dashboard: 'Dashboard', services: 'Services', metrics: 'Metrics', logs: 'Logs',
    dependencies: 'Dependencies', analytics: 'Analytics', 'ai-analysis': 'Saved diagnoses',
    experiments: 'Experiments' } as Record<string, string>)[view]
  return <article className="monitoring">
    <h1>{serviceId && selected ? selected.display_name || selected.name : title}</h1>
    {services?.error ? <p role="alert">{services.error}</p> : !services ? <p>Loading services…</p>
      : (view === 'metrics' || view === 'logs') && (
        <div className="provider">
          <label htmlFor="monitor-service">Service</label>
          <select id="monitor-service" value={selected?.id ?? ''} onChange={(event) => setSelection(event.target.value)}>
            {services.data?.map((service) => <option key={service.id} value={service.id}>{service.name}</option>)}
          </select>
        </div>
      )}
    {health?.error && <p role="alert">{health.error}</p>}
    {view === 'dashboard' && <>
      <dl><div><dt>Service scrape targets up</dt><dd>{targets.filter((target) => target.up).length} / {targets.length}</dd></div></dl>
      <h2>Recent incidents</h2>
      {incidents?.error ? <p role="alert">{incidents.error}</p> : !incidents ? <p>Loading incidents…</p>
        : <IncidentHistory rows={incidents.data?.items ?? []} />}
      <h2>Service status</h2>
    </>}
    {(view === 'dashboard' || view === 'services' && !serviceId) && services?.data && <ServiceTable services={services.data} targets={targets} />}
    {view === 'services' && serviceId && !selected && services?.data && <p>Service unavailable.</p>}
    {view === 'services' && serviceId && selected && <><ServiceTable services={[selected]} targets={targets} />
      <Metrics token={token} service={selected} /><Logs token={token} service={selected} />
      <section><h2>Incident history</h2>
        {incidents?.error ? <p role="alert">{incidents.error}</p> : !incidents ? <p>Loading incidents…</p>
          : <IncidentHistory rows={incidents.data?.items ?? []} />}
      </section></>}
    {view === 'metrics' && selected && <Metrics token={token} service={selected} />}
    {view === 'logs' && selected && <Logs token={token} service={selected} />}
    {view === 'analytics' && <Analytics token={token} services={services?.data ?? []} />}
    {view === 'ai-analysis' && <Analyses token={token} />}
    {view === 'experiments' && <Experiments token={token} />}
    {view === 'dependencies' && (topology?.error ? <p role="alert">{topology.error}</p> : !topology ? <p>Loading topology…</p>
      : topology.data && topology.data.nodes.length > 0 ? <>
      <DependencyGraph services={topology.data.nodes} edges={topology.data.edges} targets={targets} />
      <ul className="topology">{topology.data.nodes.filter((node) =>
        topology.data?.edges.some((edge) => edge.source_service_id === node.id),
      ).map((node) => <li key={node.id}>
        <h2><a href={`/services/${node.id}`}>{node.name}</a> · <Health service={node} targets={targets} /></h2>
        <ul>{topology.data?.edges.filter((edge) => edge.source_service_id === node.id).map((edge) => {
          const target = topology.data?.nodes.find((item) => item.id === edge.target_service_id)
          return target && <li key={target.id}>→ <a href={`/services/${target.id}`}>{target.name}</a>
            <small>{edge.dependency_type}{edge.is_critical && ' · Critical'} · <Health service={target} targets={targets} /></small>
            {edge.last_observed_at && <small>Traced {dateLabel(edge.last_observed_at)}</small>}
          </li>
        })}</ul>
      </li>)}</ul></> : <p className="muted">No mapped dependencies.</p>)}
  </article>
}
