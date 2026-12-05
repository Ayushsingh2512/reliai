import { useEffect, useState } from 'react'
import { Controls, MarkerType, Position, ReactFlow } from '@xyflow/react'
import type { Edge as FlowEdge, Node } from '@xyflow/react'
import { Activity, ArrowUpRight, BellRing, Clock3, Database, Flame, FlaskConical, GitFork, HardDrive, Server, ShieldCheck, Timer, Unplug, Zap } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import '@xyflow/react/dist/style.css'
import { request } from './api'
import { Empty, EvidenceViewer, PageHeading, Panel, Pill, RcaPanel, Skeleton, Status } from './UI'
import type { RcaData } from './UI'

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
type IncidentPage = { items: Incident[]; total: number }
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
  return <Status state={targetStatus(service, targets)} />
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

function Stat({ label, value, note, icon: Icon, tone = '', loading }: {
  label: string; value: string | number; note: string; icon: LucideIcon; tone?: string; loading?: boolean
}) {
  return <Panel className="kpi">
    <div className="kpi-title"><span>{label}</span><span className={`kpi-icon ${tone}`}><Icon size={19} aria-hidden="true" /></span></div>
    {loading ? <Skeleton label={`Loading ${label.toLowerCase()}`} /> : <p className="kpi-value">{value}</p>}
    <small>{note}</small>
  </Panel>
}

const asTime = (value: string) => Date.parse(/Z$|[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`)
const chartTick = (time: number) => new Date(time).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })
const formatRate = (value: number) => `${value.toFixed(value === 0 ? 0 : 1)}%`

function ErrorRate({ token, services, loading }: { token: string; services: Service[]; loading: boolean }) {
  const [selection, setSelection] = useState('')
  const candidates = services.filter((service) => service.prometheus_job)
  const selected = candidates.find((service) => service.id === selection)
    ?? candidates.find((service) => service.name === 'order-service') ?? candidates[0]
  const metrics = useResource<{ items: Metric[] }>(selected ? `/services/${selected.id}/metrics?limit=500` : null, token)
  const points = (metrics?.data?.items ?? []).map((row) => ({
    time: asTime(row.collected_at),
    rate: row.collection_status === 'ok' && row.request_count && row.error_rate != null
      ? row.error_rate * 100 : null,
  })).filter((point) => Number.isFinite(point.time)).sort((a, b) => a.time - b.time)
  const measured = points.filter((point) => point.rate !== null)
  const last = measured[measured.length - 1]
  const first = measured[0]
  // Trim leading and trailing empty polls so actual traffic remains readable.
  const visible = first && last ? points.filter((point) => point.time >= first.time && point.time <= last.time) : []
  return <Panel>
    <div className="panel-heading"><div><h2>Request error rate</h2><p>HTTP 5xx across recorded traffic windows</p></div>
      {candidates.length > 0 && <label className="chart-head-controls"><span className="sr-only">Chart service</span>
        <select value={selected?.id ?? ''} onChange={(event) => setSelection(event.target.value)}>
          {candidates.map((service) => <option key={service.id} value={service.id}>{service.name}</option>)}
        </select>
      </label>}
    </div>
    {metrics?.error ? <div className="chart-empty empty" role="alert">{metrics.error}</div>
      : loading || (selected && !metrics) ? <Skeleton label="Loading request error rate" />
      : !last || last.rate == null ? <div className="chart-empty"><Empty icon={Activity}>No request error measurements in the latest collected windows.</Empty></div>
      : <>
        <div className="chart-subtitle"><strong>{formatRate(last.rate)} latest</strong><span>{measured.length} measured {measured.length === 1 ? 'window' : 'windows'}</span>
          <span>{dateLabel(new Date(last.time).toISOString())}</span></div>
        <div className="chart-wrap" role="img" aria-label={`${selected?.name} request error rate, latest measurement ${formatRate(last.rate)}`}>
          <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={visible} margin={{ top: 12, right: 19, bottom: 7, left: 2 }}>
              <defs><linearGradient id="request-error-fill" x1="0" x2="0" y1="0" y2="1">
                <stop offset="0%" stopColor="#609bff" stopOpacity={.42} /><stop offset="100%" stopColor="#609bff" stopOpacity={.03} />
              </linearGradient></defs>
              <CartesianGrid vertical={false} stroke="#2a3b56" strokeDasharray="4 4" />
              <XAxis type="number" scale="time" dataKey="time" domain={['dataMin', 'dataMax']} tickFormatter={chartTick} tick={{ fill: '#a2b7d2', fontSize: 11 }} tickLine={false} axisLine={false} minTickGap={30} />
              <YAxis width={46} domain={[0, 'auto']} tickFormatter={(value) => `${value}%`} tick={{ fill: '#a2b7d2', fontSize: 11 }} tickLine={false} axisLine={false} />
              <Tooltip labelFormatter={(value) => dateLabel(new Date(Number(value)).toISOString())}
                formatter={(value) => [formatRate(Number(value)), 'HTTP 5xx']}
                contentStyle={{ background: '#132138', border: '1px solid #41618e', borderRadius: 8, color: '#e6eefb' }} />
              <Area type="linear" dataKey="rate" stroke="#7dafff" strokeWidth={2} fill="url(#request-error-fill)"
                connectNulls={false} isAnimationActive={false} dot={measured.length === 1} />
            </AreaChart>
          </ResponsiveContainer>
        </div>
      </>}
  </Panel>
}

function Dashboard({ token, services, loadingServices, health, incidents }: {
  token: string; services: Service[]; loadingServices: boolean;
  health?: { data?: Target[]; error?: string }; incidents?: { data?: IncidentPage; error?: string }
}) {
  const open = useResource<IncidentPage>('/incidents?limit=1&status=OPEN', token)
  const investigating = useResource<IncidentPage>('/incidents?limit=1&status=INVESTIGATING', token)
  const analysed = useResource<IncidentPage>('/incidents?limit=1&status=ANALYSED', token)
  const activeTotals = [open, investigating, analysed]
  const active = activeTotals.every((item) => item?.data) ? activeTotals.reduce((sum, item) => sum + (item?.data?.total ?? 0), 0) : null
  const targets = health?.data ?? []
  const up = targets.filter((target) => target.up).length
  return <>
    <PageHeading section="Dashboard" title="Operations overview" description="Track service health and inspect recent incident activity." />
    <div className="kpi-grid">
      <Stat label="Total incidents" value={incidents?.data?.total ?? '—'} note={incidents?.error ? 'Count unavailable' : 'All recorded incidents'} icon={BellRing} loading={!incidents} />
      <Stat label="Active incidents" value={active ?? '—'} note={activeTotals.some((item) => item?.error) ? 'Count unavailable' : 'Open, investigating or analysed'} icon={Flame} tone="rose" loading={activeTotals.some((item) => !item)} />
      <Stat label="MTTD" value="—" note="Fault start times unavailable" icon={Timer} tone="neutral" />
      <Stat label="System health" value={targets.length ? `${up} / ${targets.length}` : '—'} note={targets.length ? 'Prometheus targets up' : 'Scrape health unavailable'} icon={ShieldCheck} tone="green" loading={!health} />
    </div>
    <div className="dashboard-grid">
      <ErrorRate services={services} token={token} loading={loadingServices} />
      <Panel>
        <div className="panel-heading"><div><h2>Service health</h2><p>Latest Prometheus scrape status</p></div><Server size={18} aria-hidden="true" /></div>
        {health?.error ? <p role="alert">{health.error}</p> : !health ? <Skeleton label="Loading service health" />
          : targets.length ? <ul className="target-list">{targets.map((target, index) => <li key={`${target.job}/${index}`}>
            <span className="target-name"><Server size={15} aria-hidden="true" />{target.job}</span><Status state={target.up ? 'Up' : 'Down'} />
          </li>)}</ul> : <Empty icon={Server}>No scrape targets have reported health.</Empty>}
        <a className="inline-link" href="/services">View services <ArrowUpRight size={14} aria-hidden="true" /></a>
      </Panel>
    </div>
    <Panel className="recent-panel">
      <div className="panel-heading"><div><h2>Recent incidents</h2><p>Latest recorded activity</p></div>
        <a className="inline-link" href="/incidents">View investigations <ArrowUpRight size={14} aria-hidden="true" /></a></div>
      {incidents?.error ? <p role="alert">{incidents.error}</p> : !incidents ? <Skeleton label="Loading recent incidents" />
        : incidents.data?.items.length ? <div className="table-scroll" tabIndex={0}><table>
          <thead><tr><th>Incident</th><th>Severity</th><th>Status</th></tr></thead>
          <tbody>{incidents.data.items.map((incident) => <tr key={incident.id}>
            <td><a href={`/incidents/${incident.id}`}>{incident.title}</a></td>
            <td><Status state={incident.severity} /></td><td><Status state={incident.status} /></td>
          </tr>)}</tbody>
        </table></div> : <Empty icon={BellRing}>No incidents have been recorded.</Empty>}
    </Panel>
  </>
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

const scenarios = [
  { id: 'S1', title: 'HTTP 500 spike', description: 'Order-service returns 5xx responses during checkout.', icon: Flame },
  { id: 'S2', title: 'High request latency', description: 'Order-service introduces processing delay on requests.', icon: Clock3 },
  { id: 'S3', title: 'Database pool exhaustion', description: 'Order-service runs out of available PostgreSQL connections.', icon: Database },
  { id: 'S4', title: 'Slow database queries', description: 'PostgreSQL query latency affects order and user requests.', icon: Timer },
  { id: 'S5', title: 'Redis outage', description: 'The order-service cache dependency becomes unavailable.', icon: Zap },
  { id: 'S6', title: 'User-service outage', description: 'User-service stops responding to gateway and checkout requests.', icon: Unplug },
  { id: 'S7', title: 'Cascading failure', description: 'User-service errors propagate to order-service and the gateway.', icon: GitFork },
  { id: 'S8', title: 'Memory pressure', description: 'Order-service resident memory rises while requests slow down.', icon: HardDrive },
]

function Experiments({ token }: { token: string }) {
  const response = useResource<ExperimentResult[]>('/experiments', token)
  const results = response?.data ?? []
  return <>
    <Panel className="experiment-summary">
      <FlaskConical size={20} aria-hidden="true" /><strong>8 scenarios</strong>
      {response?.data && <Pill tone="blue">{results.length} saved {results.length === 1 ? 'result' : 'results'}</Pill>}
      <p>Read-only view of scenario definitions and saved study records.</p>
    </Panel>
    {response?.error && <p className="notice notice-error" role="alert">Saved results unavailable. {response.error}</p>}
    <div className="scenario-grid">
      {scenarios.map(({ id, title, description, icon: Icon }) => {
        const saved = results.filter((row) => row.scenario === id)
        return <Panel className="scenario-card" key={id}>
          <div className="scenario-top"><span className="scenario-icon"><Icon size={19} aria-hidden="true" /></span><span className="scenario-id">{id}</span></div>
          <div><h2>{title}</h2><p>{description}</p></div>
          <div className="scenario-result">
            {!response ? <Skeleton label={`Loading ${id} results`} /> : response.error ? <Pill>Results unavailable</Pill>
              : saved.length ? saved.slice(-3).map((row, index) => <div key={`${row.file}/${row.mode}/${row.repetition}/${index}`}>
                <Status state={row.status} /><span className="result-detail">{row.formal_study ? 'Formal' : 'Pilot'} · {row.mode === 'THRESHOLD_ONLY' ? 'Threshold' : row.mode === 'HYBRID_CORRELATION' ? 'Hybrid' : row.mode}</span>
                {row.detection_ms != null && <code>{(row.detection_ms / 1000).toFixed(2)} s</code>}
              </div>) : <Pill>No saved runs</Pill>}
          </div>
        </Panel>
      })}
    </div>
    {results.length > 0 && <Panel className="experiment-archive">
      <details><summary>All saved results</summary><div className="table-scroll">
        <table><thead><tr><th>Scenario</th><th>Detection mode</th><th>Run</th><th>Protocol</th><th>Outcome</th><th>Detection time</th></tr></thead>
          <tbody>{results.map((row, index) => (
            <tr key={`${row.file}/${row.scenario}/${row.mode}/${row.repetition}/${index}`}>
              <td>{row.scenario}</td><td>{row.mode}</td><td>{row.repetition}</td>
              <td>{row.formal_study ? 'Formal study' : 'Pilot'}</td><td><Status state={row.status} /></td>
              <td>{row.detection_ms == null ? '—' : `${row.detection_ms} ms`}</td>
            </tr>
          ))}</tbody>
        </table>
      </div></details>
    </Panel>}
  </>
}

function providerLabel(row: SavedAnalysis) {
  return row.is_mock ? 'Mock provider' : row.rca_mode === 'RCA_AI' ? 'Live provider'
    : row.rca_mode === 'RCA_BASELINE' ? 'Offline baseline' : row.rca_mode || 'Unknown provider'
}

function Analyses({ token }: { token: string }) {
  const list = useResource<SavedAnalysis[]>('/analysis', token)
  const [selection, setSelection] = useState('')
  const rows = list?.data ?? []
  const selected = rows.find((row) => row.incident_id === selection) ?? rows[0]
  const detail = useResource<RcaData>(selected ? `/analysis/${selected.incident_id}` : null, token)
  if (list?.error) return <p className="notice notice-error" role="alert">{list.error}</p>
  if (!list) return <Panel><Skeleton label="Loading saved diagnoses" /></Panel>
  if (!selected) return <Panel><Empty>No saved diagnoses.</Empty></Panel>
  return <div className="analysis-layout">
    <Panel>
      <div className="panel-heading"><div><h2>Saved diagnoses</h2><p>Most recent saved results</p></div><Pill>{rows.length} loaded</Pill></div>
      <ul className="analysis-list">{rows.map((row) => <li key={row.incident_id}>
        <button aria-current={selected.incident_id === row.incident_id} onClick={() => setSelection(row.incident_id)}>
          <strong>{row.title}</strong>
          <small>{providerLabel(row)} · {dateLabel(row.saved_at)}</small>
        </button>
      </li>)}</ul>
    </Panel>
    <div className="analysis-detail">
      <Panel><div className="panel-heading" style={{ marginBottom: 0 }}><div><h2>{selected.title}</h2>
        <p>Saved {dateLabel(selected.saved_at)}</p></div><Pill>{providerLabel(selected)}</Pill></div></Panel>
      {detail?.error ? <p className="notice notice-error" role="alert">{detail.error}</p> : detail?.data ? <>
        <RcaPanel diagnosis={detail.data} provider={providerLabel(selected)} incident={selected.incident_id} />
        <EvidenceViewer items={detail.data.evidence_used} />
      </> : <Panel><Skeleton label="Loading saved diagnosis" /></Panel>}
    </div>
  </div>
}

export default function Monitoring({ token, path }: { token: string; path: string }) {
  const view = path.split('/')[1]
  const serviceId = path.split('/')[2]
  const [selection, setSelection] = useState('')
  const services = useResource<Service[]>('/services', token)
  const health = useResource<Target[]>(['dashboard', 'services', 'dependencies'].includes(view) ? '/metrics/summary' : null, token)
  const incidentPath = view === 'dashboard' ? '/incidents?limit=20'
    : view === 'services' && serviceId ? `/services/${encodeURIComponent(serviceId)}/incidents?limit=20` : null
  const incidents = useResource<IncidentPage>(incidentPath, token)
  const topology = useResource<{ nodes: Service[]; edges: Edge[] }>(view === 'dependencies' ? '/dependencies' : null, token)
  const selected = services?.data?.find((item) => item.id === (serviceId || selection))
    || (!serviceId ? services?.data?.find((item) => item.name === 'order-service') || services?.data?.[0] : undefined)
  const targets = health?.data || []
  const title = ({ services: 'Services', metrics: 'Metrics', logs: 'Logs',
    dependencies: 'Dependencies', analytics: 'Analytics', 'ai-analysis': 'AI Analysis',
    experiments: 'Experiments' } as Record<string, string>)[view]
  if (view === 'dashboard') return <Dashboard token={token} services={services?.data ?? []}
    loadingServices={!services} health={health} incidents={incidents} />
  return <article className="monitoring">
    <PageHeading section={title} title={serviceId && selected ? selected.display_name || selected.name : title}
      description={view === 'experiments' ? 'Review the failure scenarios and their available results.'
        : view === 'ai-analysis' ? 'Review saved root causes, confidence, and the evidence behind each diagnosis.' : undefined} />
    {services?.error ? <p role="alert">{services.error}</p> : !services ? <Skeleton label="Loading services" />
      : (view === 'metrics' || view === 'logs') && (
        <div className="provider">
          <label htmlFor="monitor-service">Service</label>
          <select id="monitor-service" value={selected?.id ?? ''} onChange={(event) => setSelection(event.target.value)}>
            {services.data?.map((service) => <option key={service.id} value={service.id}>{service.name}</option>)}
          </select>
        </div>
      )}
    {health?.error && <p role="alert">{health.error}</p>}
    {view === 'services' && !serviceId && services?.data && <Panel className="monitoring-block"><ServiceTable services={services.data} targets={targets} /></Panel>}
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
