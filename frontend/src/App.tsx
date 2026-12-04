

import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { RequestError, request } from './api'
import Monitoring from './Monitoring'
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
type IncidentEvent = { id: string; actor: string; message: string; occurred_at: string }
type Recommendation = { id: string; action: string; reason: string; risk: string; status: string; reviewed_at: string | null }

const path = window.location.pathname
const workbench = path === '/' || path === '/incidents' || path.startsWith('/incidents/')
const requestedIncident = path.match(/^\/incidents\/([a-f0-9-]{36})$/)?.[1]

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
  return (
    <>
      <header className="topbar">
        <strong className="brand">ReliAI</strong>
        <span className="muted">Local investigation demo</span>
        {token && <button disabled={!!busy} onClick={() => void run('Signing out', async () => {
          await request<void>('/auth/logout', token, undefined, 'POST')
          signOut()
        })}>Sign out</button>}
      </header>
      <main>
        {token && <nav className="navigation" aria-label="ReliAI">
          {Object.entries({ '/dashboard': 'Dashboard', '/incidents': 'Incidents', '/services': 'Services',
            '/metrics': 'Metrics', '/logs': 'Logs', '/dependencies': 'Dependencies', '/ai-analysis': 'Diagnoses',
            '/analytics': 'Analytics', '/experiments': 'Experiments' }).map(([url, label]) => (
            <a key={url} href={url} aria-current={path.startsWith(url) || (url === '/incidents' && workbench) ? 'page' : undefined}>{label}</a>
          ))}
        </nav>}
        {error && <p className="error" role="alert">{error}</p>}
        {busy && <p className="progress" role="status">{busy}…</p>}
        {!token ? (
          <section className="login">
            <h1>{register ? 'Create a local account' : 'Sign in to ReliAI'}</h1>
            <form onSubmit={authenticate}>
              <label>Email <input name="email" type="email" autoComplete="username" required /></label>
              <label>Password <input name="password" type="password" minLength={8}
                autoComplete={register ? 'new-password' : 'current-password'} required /></label>
              <button className="primary" disabled={!!busy}>{register ? 'Create account' : 'Sign in'}</button>
            </form>
            <button className="link" disabled={!!busy} onClick={() => setRegister(!register)}>
              {register ? 'Use an existing account' : 'Create a local account'}
            </button>
          </section>
        ) : !workbench ? <Monitoring token={token} path={path} /> : (
          <div className="workspace">
            <aside>
              <h2>Investigations</h2>
              <button disabled={!!busy} onClick={() => void run(
                'Refreshing investigations', () => loadIncidents(token),
              )}>Refresh list</button>
              <button className="primary" disabled={!!busy} onClick={() => void run(
                'Creating sample', async () => {
                  const sample = await request<{ id: string }>('/demo/incidents', token, {})
                  await openIncident(sample.id)
                },
              )}>Create S1 sample</button>
              <ul className="incidents">
                {incidents.map((incident) => (
                  <li key={incident.id}>
                    <button disabled={!!busy} aria-current={selected?.id === incident.id}
                      onClick={() => void run('Loading incident', () => openIncident(incident.id))}>
                      {incident.title}
                      <small>{incident.status} · {incident.id.slice(0, 8)}</small>
                    </button>
                  </li>
                ))}
              </ul>
            </aside>
            <article>
              {selected && investigation ? (
                <>
                  <div className="metadata">
                    <span className="severity">{selected.severity}</span>
                    <span>{selected.status}</span>
                    {automaticallyDetected && <span>Collected demo-service signals</span>}
                    {synthetic && <span>Synthetic signals</span>}
                  </div>
                  <h1>{selected.title}</h1>
                  <p>{selected.description}</p>
                  <p className="muted">Recorded <time dateTime={selected.detected_at + 'Z'}>
                    {new Date(selected.detected_at + 'Z').toLocaleString()}
                  </time></p>
                  {selected.status !== 'RESOLVED' && (
                    <button disabled={!!busy} onClick={() => void run('Resolving incident', async () => {
                      await request<Incident>(`/incidents/${selected.id}`, token, { status: 'RESOLVED' }, 'PATCH')
                      await openIncident(selected.id)
                    })}>Resolve incident</button>
                  )}
                  <section>
                    <h2>Incident evidence</h2>
                    {investigation.latest_poll_at && (
                      <p className="muted">
                        {investigation.linked_poll_count} linked polls · Latest{' '}
                        <time dateTime={investigation.latest_poll_at + 'Z'}>
                          {new Date(investigation.latest_poll_at + 'Z').toLocaleString()}
                        </time>
                      </p>
                    )}
                    <ul className="evidence">
                      {investigation.evidence.map((item) => (
                        <li key={item.id} id={`evidence-${item.id}`}>
                          <strong>{item.kind}</strong>
                          <small>{item.service} · {item.id.slice(0, 8)}</small>
                          <p>{item.observation}</p>
                        </li>
                      ))}
                    </ul>
                    {investigation.evidence.length === 0 && <p className="muted">No linked evidence.</p>}
                  </section>
                  {(diagnosis || automaticallyDetected || synthetic) && <section>
                    <h2>Root cause analysis</h2>
                    {diagnosis ? (
                      <>
                        <p className="muted">{providerLabels[savedProvider]}</p>
                        <h3>{diagnosis.root_cause_summary}</h3>
                        <dl>
                          <div><dt>Component</dt><dd>{diagnosis.affected_component}</dd></div>
                          <div><dt>Failure type</dt><dd>{diagnosis.failure_type}</dd></div>
                          <div><dt>{savedProvider === 'offline' ? 'Rule confidence' : 'Provider confidence'}</dt>
                            <dd>{Math.round(diagnosis.adjusted_confidence * 100)}%</dd></div>
                          <div><dt>Analysis duration</dt><dd>{diagnosis.analysis_duration_ms} ms</dd></div>
                        </dl>
                        <p>Cited evidence {diagnosis.evidence_used.map((item) => (
                          <a key={item.id} href={`#evidence-${item.id}`}>{item.kind} {item.id.slice(0, 8)}</a>
                        ))}</p>
                        <h3>Suggested investigation</h3>
                        <ol>{diagnosis.suggested_investigation.map((step) => <li key={step}>{step}</li>)}</ol>
                      </>
                    ) : (
                      <>
                        <label className="provider">Diagnosis mode
                          <select value={provider} disabled={!!busy}
                            onChange={(event) => setProvider(event.target.value as ProviderMode)}>
                            {Object.entries(providerLabels).map(([mode, label]) => (
                              <option key={mode} value={mode}>{label}</option>
                            ))}
                          </select>
                        </label>
                        <button className="primary" disabled={!!busy} onClick={() => void run(
                          'Running analysis', async () => {
                            await request<Diagnosis>(`/demo/incidents/${selected.id}/analysis`, token, { mode: provider })
                            await openIncident(selected.id)
                          },
                        )}>{provider === 'offline' ? 'Run baseline analysis' : `Run ${providerLabels[provider].toLowerCase()} analysis`}</button>
                      </>
                    )}
                  </section>}
                  {recommendations.length > 0 && <section>
                    <h2>Remediation review</h2>
                    <ul className="evidence">{recommendations.map((item) => <li key={item.id}>
                      <strong>{item.action}</strong>
                      <p>{item.reason}</p>
                      <small>{item.risk} risk · {item.status}{item.reviewed_at && ` · ${new Date(item.reviewed_at).toLocaleString()}`}</small>
                      {item.status === 'PENDING' && ['engineer', 'admin'].includes(role) && (
                        <div className="provider">{(['approve', 'reject'] as const).map((decision) => (
                          <button key={decision} disabled={!!busy} onClick={() => void run('Saving review', async () => {
                            await request<Recommendation>(`/remediation/${item.id}/${decision}`, token, {})
                            await openIncident(selected.id)
                          })}>{decision === 'approve' ? 'Approve' : 'Reject'}</button>
                        ))}</div>
                      )}
                    </li>)}</ul>
                  </section>}
                  <section>
                    <h2>Timeline</h2>
                    {events.length ? <ul className="evidence">{events.map((event) => <li key={event.id}>
                      <strong>{event.message}</strong>
                      <small>{event.actor} · {new Date(event.occurred_at).toLocaleString()}</small>
                    </li>)}</ul> : <p className="muted">No recorded activity.</p>}
                    <form onSubmit={(event) => {
                      event.preventDefault()
                      const form = event.currentTarget
                      const comment = new FormData(form).get('comment')
                      void run('Saving comment', async () => {
                        await request<Incident>(`/incidents/${selected.id}`, token, { comment }, 'PATCH')
                        form.reset()
                        await openIncident(selected.id)
                      })
                    }}>
                      <label className="provider">Comment <input name="comment" required maxLength={2000} /></label>
                      <button disabled={!!busy}>Add comment</button>
                    </form>
                  </section>
                </>
              ) : (
                <><h1>Incident investigation</h1><p className="muted">Open a detected incident or create the S1 sample.</p></>
              )}
            </article>
          </div>
        )}
      </main>
    </>
  )
}
