

import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { Activity, ArrowRight, BellRing, ChartNoAxesCombined, CircleAlert, Clock3, FlaskConical, GitFork, LayoutDashboard, List, LogOut, Plus, RefreshCw, Server, Sparkles, History, Waypoints } from 'lucide-react'
import { RequestError, request } from './api'
import Monitoring from './Monitoring'
import { Button, Empty, EvidenceViewer, PageHeading, Panel, Pill, RcaPanel, Skeleton, Status, Wordmark } from './UI'
import './App.css'

type Incident = {
  id: string
  title: string
  description: string
  severity: string
  status: string
  detected_at: string
  created_by_rule: string | null
}
type Evidence = { id: string; kind: string; service: string; observation: string }
type Diagnosis = {
  rca_mode: string
  is_mock: boolean
  root_cause_summary: string
  affected_component: string
  failure_type: string
  adjusted_confidence: number
  analysis_duration_ms: number
  evidence_used: Evidence[]
  suggested_investigation: string[]
}
const providerLabels = {
  offline: 'Offline baseline',
  mock: 'Mock provider',
  live: 'Live Gemini provider',
} as const
type ProviderMode = keyof typeof providerLabels
type Investigation = {
  evidence: Evidence[]
  diagnosis: Diagnosis | null
  linked_poll_count: number | null
  latest_poll_at: string | null
}
type LinkedSignals = {
  metrics: { id: string; service: string; metric_name: string; value: number | null; timestamp: string; p99_ms: number | null }[]
  logs: { id: string; service: string; message: string | null; timestamp: string }[]
}
type IncidentEvent = { id: string; actor: string; message: string | null; occurred_at: string; event_type?: string }
type Recommendation = { id: string; action: string; reason: string; risk: string; status: string; reviewed_at: string | null }

const path = window.location.pathname
const workbench = path === '/' || path === '/incidents' || path.startsWith('/incidents/')
const requestedIncident = path.match(/^\/incidents\/([a-f0-9-]{36})$/)?.[1]

const navigation = [
  { label: 'Dashboard', href: '/dashboard', icon: LayoutDashboard },
  { label: 'Incidents', href: '/incidents', icon: BellRing },
  { label: 'AI Analysis', href: '/ai-analysis', icon: Sparkles },
  { label: 'Services', href: '/services', icon: Server },
  { label: 'Metrics', href: '/metrics', icon: Activity },
  { label: 'Logs', href: '/logs', icon: List },
  { label: 'Dependencies', href: '/dependencies', icon: GitFork },
  { label: 'Analytics', href: '/analytics', icon: ChartNoAxesCombined },
  { label: 'Experiments', href: '/experiments', icon: FlaskConical },
]

function timeLabel(value: string) {
  const timestamp = /Z$|[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`
  return new Date(timestamp).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
}

async function fetchIncidents(token: string) {
  return (await request<{ items: Incident[] }>('/incidents?limit=100', token)).items
}

async function fetchInvestigation(id: string, token: string) {
  return Promise.all([
    request<Incident>(`/incidents/${id}`, token),
    request<Investigation>(`/demo/incidents/${id}/investigation`, token).catch(async (cause: unknown) => {
      if (!(cause instanceof RequestError) || cause.status !== 404) throw cause
      const signals = await request<LinkedSignals>(`/incidents/${id}/signals`, token)
      const evidence: Evidence[] = [
        ...signals.metrics.map(row => ({
          id: row.id, service: row.service, kind: 'Metric',
          observation: row.p99_ms == null
            ? `${row.timestamp} · ${row.metric_name}: ${row.value ?? 'unavailable'}`
            : `${row.timestamp} · p99 request latency: ${row.p99_ms.toFixed(0)} ms`,
        })),
        ...signals.logs.map(row => ({
          id: row.id, service: row.service, kind: 'Log',
          observation: `${row.timestamp} · ${row.message ?? 'No log message'}`,
        })),
      ]
      return { evidence, diagnosis: null, linked_poll_count: null, latest_poll_at: null }
    }),
    request<IncidentEvent[]>(`/incidents/${id}/events`, token),
    request<Recommendation[]>(`/remediation/${id}`, token),
  ])
}

export default function App() {
  const [token, setToken] = useState(() => sessionStorage.getItem('reliai.accessToken') || '')
  const [incidents, setIncidents] = useState<Incident[]>([])
  const [selected, setSelected] = useState<Incident | null>(null)
  const [investigation, setInvestigation] = useState<Investigation | null>(null)
  const [events, setEvents] = useState<IncidentEvent[]>([])
  const [recommendations, setRecommendations] = useState<Recommendation[]>([])
  const [role, setRole] = useState('')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [register, setRegister] = useState(false)
  const [provider, setProvider] = useState<ProviderMode>('offline')

  function signOut() {
    sessionStorage.removeItem('reliai.accessToken')
    sessionStorage.removeItem('reliai.incident')
    setToken('')
    setIncidents([])
    setSelected(null)
    setInvestigation(null)
    setEvents([])
    setRecommendations([])
    setRole('')
  }

  async function run(label: string, action: () => Promise<void>) {
    setError('')
    setBusy(label)
    try {
      await action()
    } catch (cause) {
      if (token && cause instanceof RequestError && cause.status === 401) {
        signOut()
        setError('Your session expired. Sign in again to reopen your investigation.')
      } else {
        setError(cause instanceof Error ? cause.message : 'Request failed')
      }
    } finally {
      setBusy('')
    }
  }

  async function loadIncidents(accessToken: string) {
    setIncidents(await fetchIncidents(accessToken))
  }

  async function openIncident(id: string) {
    const [incident, details, timeline, reviews] = await fetchInvestigation(id, token)
    setSelected(incident)
    setInvestigation(details)
    setEvents(timeline)
    setRecommendations(reviews)
    sessionStorage.setItem('reliai.incident', id)
    setIncidents((items) => [incident, ...items.filter((item) => item.id !== id)])
  }

  function authenticate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const credentials = { email: form.get('email'), password: form.get('password') }
    void run(register ? 'Creating account' : 'Signing in', async () => {
      if (register) {
        await request('/auth/register', '', credentials)
        setRegister(false)
      }
      const session = await request<{ access_token: string }>('/auth/login', '', credentials)
      const profile = await request<{ role: string }>('/auth/me', session.access_token)
      setRole(profile.role)
      if (workbench) await loadIncidents(session.access_token)
      if (requestedIncident) {
        const [incident, details, timeline, reviews] = await fetchInvestigation(requestedIncident, session.access_token)
        setSelected(incident)
        setInvestigation(details)
        setEvents(timeline)
        setRecommendations(reviews)
      }
      sessionStorage.setItem('reliai.accessToken', session.access_token)
      setToken(session.access_token)
    })
  }

  useEffect(() => {
    const savedToken = sessionStorage.getItem('reliai.accessToken')
    const id = workbench && (requestedIncident || sessionStorage.getItem('reliai.incident'))
    if (!savedToken) return

    let canceled = false
    const restore = async () => {
      setBusy('Restoring your investigation')
      try {
        const [profile, items, [incident, details, timeline, reviews]] = await Promise.all([
          request<{ role: string }>('/auth/me', savedToken),
          workbench ? fetchIncidents(savedToken) : [],
          id ? fetchInvestigation(id, savedToken) : [null, null, [], []] as const,
        ])
        if (canceled) return
        setIncidents(items)
        setRole(profile.role)
        setSelected(incident)
        setInvestigation(details)
        setEvents([...timeline])
        setRecommendations([...reviews])
      } catch (cause) {
        if (canceled) return
        if (cause instanceof RequestError && cause.status === 401) signOut()
        setError(cause instanceof Error ? cause.message : 'Could not restore the investigation')
      } finally {
        if (!canceled) setBusy('')
      }
    }
    void restore()
    return () => { canceled = true }
  }, [])

  const diagnosis = investigation?.diagnosis
  const savedProvider = diagnosis?.is_mock ? 'mock' : diagnosis?.rca_mode === 'RCA_AI' ? 'live' : 'offline'
  const automaticallyDetected = selected?.created_by_rule === 'order_service_http_5xx'
    || selected?.created_by_rule === 'order_service_latency_p99'
    || selected?.created_by_rule === 'order_service_db_query_latency'
    || selected?.created_by_rule === 'order_service_db_pool_exhaustion'
    || selected?.created_by_rule === 'user_service_db_query_latency'
    || selected?.created_by_rule === 'order_service_redis_unavailable'
    || selected?.created_by_rule === 'user_service_unavailable'
    || selected?.created_by_rule === 'user_order_gateway_cascade'
    || selected?.created_by_rule === 'order_service_memory_pressure'
  const synthetic = selected?.created_by_rule === 'demo_s1_http_5xx'
  const currentSection = navigation.find(({ href }) => path.startsWith(href))?.label ?? 'Incidents'
  const incidentSummary = selected && investigation
  const signOutButton = <Button variant="quiet" disabled={!!busy} onClick={() => void run('Signing out', async () => {
    await request<void>('/auth/logout', token, undefined, 'POST')
    signOut()
  })}><LogOut size={16} aria-hidden="true" /> Sign out</Button>
  const feedback = <>{error && <p className="notice notice-error" role="alert">{error}</p>}
    {busy && <p className="notice notice-progress" role="status"><Activity size={15} aria-hidden="true" /> {busy}…</p>}</>

  if (!token) return <main className="auth-layout">
    <section className="auth-story" aria-label="About ReliAI">
      <Wordmark />
      <div className="auth-story-content">
        <div className="auth-kicker"><Activity size={15} aria-hidden="true" /> Reliability observability</div>
        <h1>From signal to<br /><span>root cause.</span></h1>
        <p>Monitor service health, investigate incidents, and review diagnoses backed by linked evidence.</p>
        <div className="signal-art" aria-hidden="true">
          <svg viewBox="0 0 600 224" preserveAspectRatio="none">
            <defs><linearGradient id="signal-fill" x2="0" y2="1">
              <stop offset="0%" stopColor="#4f91ff" stopOpacity=".32" /><stop offset="100%" stopColor="#4f91ff" stopOpacity="0" />
            </linearGradient></defs>
            <path d="M0 153H112L142 130L177 151H230L261 80L286 151H341L362 137L396 151H452L480 106L502 151H600V224H0Z" fill="url(#signal-fill)" />
            <path d="M0 153H112L142 130L177 151H230L261 80L286 151H341L362 137L396 151H452L480 106L502 151H600" fill="none" stroke="#609aff" strokeWidth="2" vectorEffect="non-scaling-stroke" />
            <circle cx="261" cy="80" r="6" fill="#73a9ff" /><circle cx="480" cy="106" r="4" fill="#5dd5ad" />
          </svg>
        </div>
      </div>
      <span className="auth-foot"><Waypoints size={16} aria-hidden="true" /> Service health · Incident response · Evidence</span>
    </section>
    <section className="auth-side" aria-labelledby="auth-title">
      <div className="auth-form">
        <div className="auth-lock"><Activity size={23} aria-hidden="true" /></div>
        <h2 id="auth-title">{register ? 'Create a local account' : 'Sign in to ReliAI'}</h2>
        <p>{register ? 'Create an account for this local workspace.' : 'Use your account to open the operations workspace.'}</p>
        {feedback}
        <form onSubmit={authenticate}>
          <label>Email <input name="email" type="email" autoComplete="username" placeholder="you@example.com" required /></label>
          <label>Password <input name="password" type="password" minLength={8} placeholder="Enter your password"
            autoComplete={register ? 'new-password' : 'current-password'} required /></label>
          <Button variant="primary" disabled={!!busy} type="submit">{register ? 'Create account' : 'Sign in'}<ArrowRight size={17} aria-hidden="true" /></Button>
        </form>
        <Button className="auth-switch" variant="quiet" disabled={!!busy} onClick={() => setRegister(!register)}>
          {register ? 'Use an existing account' : 'Create a local account'}
        </Button>
      </div>
    </section>
  </main>

  return <div className="app-shell">
    <a className="skip-link" href="#main-content">Skip to content</a>
    <aside className="sidebar">
      <a className="sidebar-brand" href="/dashboard" aria-label="ReliAI dashboard"><Wordmark /></a>
      <nav className="navigation" aria-label="ReliAI">
        <span className="nav-group">Operations</span>
        {navigation.map(({ href, label, icon: Icon }) => {
          const active = href === '/incidents' ? workbench : path === href || path.startsWith(href + '/')
          return <a key={href} href={href} aria-current={active ? 'page' : undefined}>
            <Icon size={18} aria-hidden="true" /><span>{label}</span>
          </a>
        })}
      </nav>
      <div className="sidebar-footer">{signOutButton}</div>
    </aside>
    <div className="app-main">
      <header className="workspace-bar"><span><span className="workspace-icon"><Waypoints size={17} aria-hidden="true" /></span> Operations workspace</span>
        <Pill>Local demo</Pill>
      </header>
      <main id="main-content" className="main-content">
        {feedback}
        {!workbench ? <Monitoring token={token} path={path} /> : <>
          <PageHeading section={currentSection} title={selected?.title ?? 'Incidents'}
            description={selected?.description || 'Review detected incidents and inspect their linked signals.'}
            action={selected && selected.status !== 'RESOLVED' ? (
              <Button disabled={!!busy} onClick={() => void run('Resolving incident', async () => {
                await request<Incident>(`/incidents/${selected.id}`, token, { status: 'RESOLVED' }, 'PATCH')
                await openIncident(selected.id)
              })}>Resolve incident</Button>
            ) : undefined} />
          {selected && <div className="incident-meta">
            <Status state={selected.severity} /><Status state={selected.status} />
            {automaticallyDetected && <Pill>Collected signals</Pill>}
            {synthetic && <Pill tone="blue">Synthetic sample</Pill>}
            <span><Clock3 size={14} aria-hidden="true" /> <time dateTime={selected.detected_at}>{timeLabel(selected.detected_at)}</time></span>
          </div>}
          <div className="workspace">
            <section className="panel incident-index" aria-labelledby="incident-index-title">
              <div className="panel-heading"><h2 id="incident-index-title">Investigations</h2>
                <Button variant="quiet" className="icon-button" aria-label="Refresh list" title="Refresh list" disabled={!!busy}
                  onClick={() => void run('Refreshing investigations', () => loadIncidents(token))}><RefreshCw size={16} aria-hidden="true" /></Button>
              </div>
              <Button className="create-sample" disabled={!!busy} onClick={() => void run('Creating sample', async () => {
                const sample = await request<{ id: string }>('/demo/incidents', token, {})
                await openIncident(sample.id)
              })}><Plus size={16} aria-hidden="true" /> Create S1 sample</Button>
              {busy && !incidents.length ? <Skeleton label="Loading incidents" /> : <ul className="incidents">
                {incidents.map((incident) => <li key={incident.id}>
                  <button disabled={!!busy} aria-current={selected?.id === incident.id}
                    onClick={() => void run('Loading incident', () => openIncident(incident.id))}>
                    <strong>{incident.title}</strong><span><Status state={incident.status} /><code>{incident.id.slice(0, 8)}</code></span>
                  </button>
                </li>)}
              </ul>}
            </section>
            {incidentSummary && selected && investigation ? <article className="investigation-grid">
              <div className="investigation-main">
                <EvidenceViewer items={investigation.evidence} linkedPolling={investigation.latest_poll_at && <>
                  {investigation.linked_poll_count} linked polls · Latest {timeLabel(investigation.latest_poll_at)}
                </>} />
                {diagnosis ? <RcaPanel diagnosis={diagnosis} provider={providerLabels[savedProvider]} />
                  : (automaticallyDetected || synthetic) && <Panel className="rca-panel">
                    <div className="panel-heading"><div><h2>Root cause analysis</h2><p>Choose a mode to analyze the linked evidence.</p></div><Pill tone="amber">Pending</Pill></div>
                    <div className="pending-controls">
                      <label className="provider">Diagnosis mode
                        <select value={provider} disabled={!!busy} onChange={(event) => setProvider(event.target.value as ProviderMode)}>
                          {Object.entries(providerLabels).map(([mode, label]) => <option key={mode} value={mode}>{label}</option>)}
                        </select>
                      </label>
                      <Button variant="primary" disabled={!!busy} onClick={() => void run('Running analysis', async () => {
                        await request<Diagnosis>(`/demo/incidents/${selected.id}/analysis`, token, { mode: provider })
                        await openIncident(selected.id)
                      })}>{provider === 'offline' ? 'Run baseline analysis' : `Run ${providerLabels[provider].toLowerCase()} analysis`}</Button>
                    </div>
                  </Panel>}
                {!!recommendations.length && <Panel>
                  <div className="panel-heading"><h2>Remediation review</h2></div>
                  <ul className="recommendations">{recommendations.map((item) => <li key={item.id}>
                    <div className="recommendation-heading"><strong>{item.action}</strong><Status state={item.status} /></div>
                    <p>{item.reason}</p>
                    <small>{item.risk} risk{item.reviewed_at && ` · ${timeLabel(item.reviewed_at)}`}</small>
                    {item.status === 'PENDING' && ['engineer', 'admin'].includes(role) && (
                      <div className="provider">{(['approve', 'reject'] as const).map((decision) => (
                        <Button key={decision} disabled={!!busy} onClick={() => void run('Saving review', async () => {
                          await request<Recommendation>(`/remediation/${item.id}/${decision}`, token, {})
                          await openIncident(selected.id)
                        })}>{decision === 'approve' ? 'Approve' : 'Reject'}</Button>
                      ))}</div>)}
                  </li>)}</ul>
                </Panel>}
              </div>
              <Panel className="timeline-panel">
                <div className="panel-heading"><div><h2>Incident timeline</h2><p>{events.length} {events.length === 1 ? 'recorded event' : 'recorded events'}</p></div><History size={19} aria-hidden="true" /></div>
                {events.length ? <ol className="timeline">{events.map((event) => <li key={event.id}>
                  <time dateTime={event.occurred_at}>{timeLabel(event.occurred_at)}</time>
                  <strong>{event.message || event.event_type?.replace(/_/g, ' ') || 'Incident activity'}</strong>
                  <small>{event.actor}</small>
                </li>)}</ol> : <Empty icon={History}>No recorded activity.</Empty>}
                <form className="comment-form" onSubmit={(event) => {
                  event.preventDefault()
                  const form = event.currentTarget
                  const comment = new FormData(form).get('comment')
                  void run('Saving comment', async () => {
                    await request<Incident>(`/incidents/${selected.id}`, token, { comment }, 'PATCH')
                    form.reset()
                    await openIncident(selected.id)
                  })
                }}>
                  <label>Comment <input name="comment" placeholder="Add an investigation note" required maxLength={2000} /></label>
                  <Button disabled={!!busy} type="submit">Add comment</Button>
                </form>
              </Panel>
            </article> : <Panel className="incident-empty">{busy ? <Skeleton label="Loading investigation" /> :
              <Empty icon={CircleAlert}><h2>Incident investigation</h2><p>Select an incident to review its evidence and timeline.</p></Empty>}</Panel>}
          </div>
        </>}
      </main>
    </div>
  </div>
}
