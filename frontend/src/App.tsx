import { useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent, MouseEvent } from 'react'
import {
  Activity, BellRing, ChartNoAxesCombined, FlaskConical, GitFork, LayoutDashboard,
  List, LogOut, Menu, Server, Sparkles, Waypoints, X,
} from 'lucide-react'
import {
  RequestError, getAccessToken, publicDemo, refreshAccessToken, request, setAuthExpiredListener, setTokenRefreshListener, storeAccessToken,
} from './api'
import { AuthScreen } from './components/AuthScreen'
import { IncidentWorkbench } from './components/IncidentWorkbench'
import MonitoringPages from './components/MonitoringPages'
import { Button, Empty, Panel, Pill, Wordmark } from './components/UI'
import type {
  Diagnosis, Evidence, Incident, IncidentEvent, Investigation, LinkedSignals,
  Recommendation, UserProfile,
} from './types'
import './App.css'
import './midnight.css'
import { Performance } from './components/Infrastructure'

const MONITORING_SECTIONS = new Set([
  'dashboard',
  'services',
  'metrics',
  'logs',
  'dependencies',
  'analytics',
  'ai-analysis',
  'experiments',
])

function isWorkbenchPath(pathname: string) {
  return pathname === '/' || pathname === '/incidents' || pathname.startsWith('/incidents/')
}

function isKnownMonitoringPath(pathname: string) {
  const section = pathname.split('/')[1] || ''
  return MONITORING_SECTIONS.has(section)
}

function parseIncidentId(pathname: string) {
  return pathname.match(/^\/incidents\/([a-f0-9-]{36})$/)?.[1]
}

const navGroups = [
  {
    group: 'Command',
    items: [
      { label: 'Dashboard', href: '/dashboard', icon: LayoutDashboard },
      { label: 'Incidents', href: '/incidents', icon: BellRing },
      { label: 'AI Analysis', href: '/ai-analysis', icon: Sparkles },
    ],
  },
  {
    group: 'Telemetry',
    items: [
      { label: 'Services', href: '/services', icon: Server },
      { label: 'Metrics', href: '/metrics', icon: Activity },
      { label: 'Logs', href: '/logs', icon: List },
      { label: 'Dependencies', href: '/dependencies', icon: GitFork },
    ],
  },
  {
    group: 'Research',
    items: [
      { label: 'Analytics', href: '/analytics', icon: ChartNoAxesCombined },
      { label: 'Experiments', href: '/experiments', icon: FlaskConical },
    ],
  },
]

const allNavItems = navGroups.flatMap((section) => section.items)

async function fetchIncidents(token: string) {
  return (await request<{ items: Incident[] }>('/incidents?limit=100', token)).items
}

async function fetchInvestigation(id: string, token: string) {
  return Promise.all([
    request<Incident>(`/incidents/${id}`, token),
    request<Investigation>(`/demo/incidents/${id}/investigation`, token).catch(async (cause: unknown) => {
      if (!(cause instanceof RequestError) || cause.status !== 404) throw cause
      const [signals, savedDiagnosis] = await Promise.all([
        request<LinkedSignals>(`/incidents/${id}/signals`, token),
        request<Diagnosis>(`/analysis/${id}`, token).catch((err: unknown) => {
          if (err instanceof RequestError && err.status === 404) return null
          throw err
        }),
      ])
      const evidence: Evidence[] = [
        ...signals.metrics.map((row) => ({
          id: row.id,
          service: row.service,
          kind: 'Metric',
          observation: row.p99_ms == null
            ? `${row.timestamp} · ${row.metric_name}: ${row.value ?? 'unavailable'}`
            : `${row.timestamp} · p99 request latency: ${row.p99_ms.toFixed(0)} ms`,
        })),
        ...signals.logs.map((row) => ({
          id: row.id,
          service: row.service,
          kind: 'Log',
          observation: `${row.timestamp} · ${row.message ?? 'No log message'}`,
        })),
      ]
      return { evidence, diagnosis: savedDiagnosis, linked_poll_count: null, latest_poll_at: null }
    }),
    request<IncidentEvent[]>(`/incidents/${id}/events`, token),
    request<Recommendation[]>(`/remediation/${id}`, token),
  ])
}

export default function App() {
  const [path, setPath] = useState(() => publicDemo && window.location.pathname === '/' ? '/dashboard' : window.location.pathname)
  const [token, setToken] = useState(() => publicDemo ? '' : getAccessToken())
  const [guestStatus, setGuestStatus] = useState<'connecting' | 'retry'>('connecting')
  const [incidents, setIncidents] = useState<Incident[]>([])
  const [selected, setSelected] = useState<Incident | null>(null)
  const [investigation, setInvestigation] = useState<Investigation | null>(null)
  const [events, setEvents] = useState<IncidentEvent[]>([])
  const [recommendations, setRecommendations] = useState<Recommendation[]>([])
  const [role, setRole] = useState('')
  const [userEmail, setUserEmail] = useState('')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [infoNotice, setInfoNotice] = useState('')
  const [register, setRegister] = useState(false)
  const [autoRefresh, setAutoRefresh] = useState(false)
  const [mobileNavOpen, setMobileNavOpen] = useState(false)
  const hydratedSessionRef = useRef(false)
  const loadedIncidentsRef = useRef(false)
  const incidentRequestSeqRef = useRef(0)

  const workbench = isWorkbenchPath(path)
  const knownMonitoring = publicDemo
    ? path === '/dashboard' || path === '/ai-analysis'
    : isKnownMonitoringPath(path)
  const requestedIncident = parseIncidentId(path)
  const invalidIncidentPath = workbench && path !== '/' && path !== '/incidents' && !requestedIncident
  const canOperate = !publicDemo && ['engineer', 'admin'].includes(role)

  const connectGuest = useCallback(async () => {
    setGuestStatus('connecting')
    const nextToken = await refreshAccessToken()
    if (nextToken) setToken(nextToken)
    else setGuestStatus('retry')
  }, [])

  const navigate = useCallback((nextPath: string) => {
    setMobileNavOpen(false)
    if (nextPath === window.location.pathname) return
    window.history.pushState({}, '', nextPath)
    setPath(nextPath)
    setError('')
    setInfoNotice('')
  }, [])

  function handleInternalLink(event: MouseEvent<HTMLElement>) {
    if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) {
      return
    }
    const anchor = (event.target as HTMLElement | null)?.closest('a')
    if (!anchor) return
    const href = anchor.getAttribute('href')
    if (!href || !href.startsWith('/') || href.startsWith('//')) return
    event.preventDefault()
    navigate(href)
  }

  const signOut = useCallback(() => {
    hydratedSessionRef.current = false
    loadedIncidentsRef.current = false
    incidentRequestSeqRef.current += 1
    storeAccessToken('')
    sessionStorage.removeItem('reliai.incident')
    setToken('')
    setIncidents([])
    setSelected(null)
    setInvestigation(null)
    setEvents([])
    setRecommendations([])
    setRole('')
    setUserEmail('')
    setAutoRefresh(false)
    setInfoNotice('')
  }, [])

  async function run(label: string, action: () => Promise<void>) {
    setError('')
    setInfoNotice('')
    setBusy(label)
    try {
      await action()
    } catch (cause) {
      if (getAccessToken() && cause instanceof RequestError && cause.status === 401) {
        await request<void>('/auth/logout', '', undefined, 'POST').catch(() => undefined)
        signOut()
        setError('Your session expired. Sign in again to reopen your investigation.')
      } else {
        setError(cause instanceof Error ? cause.message : 'Request failed')
      }
    } finally {
      setBusy('')
    }
  }

  async function loadIncidents(accessToken = token) {
    const seq = ++incidentRequestSeqRef.current
    const activeToken = getAccessToken() || accessToken
    const items = await fetchIncidents(activeToken)
    if (seq === incidentRequestSeqRef.current) {
      loadedIncidentsRef.current = true
      setIncidents(items)
    }
  }

  async function openIncident(id: string, bearer = token) {
    const seq = ++incidentRequestSeqRef.current
    const activeToken = getAccessToken() || bearer
    const [incident, details, timeline, reviews] = await fetchInvestigation(id, activeToken)
    if (seq !== incidentRequestSeqRef.current) return
    setSelected(incident)
    setInvestigation(details)
    setEvents(timeline)
    setRecommendations(reviews)
    sessionStorage.setItem('reliai.incident', id)
    setIncidents((items) => [incident, ...items.filter((item) => item.id !== id)])
    if (isWorkbenchPath(window.location.pathname) && window.location.pathname !== `/incidents/${id}`) {
      window.history.pushState({}, '', `/incidents/${id}`)
      setPath(`/incidents/${id}`)
    }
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
      storeAccessToken(session.access_token)
      const profile = await request<UserProfile>('/auth/me', session.access_token)
      setRole(profile.role)
      setUserEmail(profile.email)
      hydratedSessionRef.current = true
      if (workbench) await loadIncidents(session.access_token)
      if (requestedIncident) {
        try {
          await openIncident(requestedIncident, session.access_token)
        } catch (cause) {
          if (cause instanceof RequestError && cause.status === 404) {
            sessionStorage.removeItem('reliai.incident')
            window.history.replaceState({}, '', '/incidents')
            setPath('/incidents')
            setInfoNotice('The requested incident no longer exists.')
          } else {
            throw cause
          }
        }
      }
      if(path==='/') navigate('/dashboard')
      setToken(session.access_token)
    })
  }

  useEffect(() => {
    setTokenRefreshListener((nextToken) => setToken(nextToken))
    setAuthExpiredListener(() => {
      signOut()
      if (publicDemo) setGuestStatus('retry')
      else setError('Your session expired. Sign in again to continue.')
    })
    const onPopState = () => setPath(window.location.pathname)
    window.addEventListener('popstate', onPopState)
    return () => {
      setTokenRefreshListener(null)
      setAuthExpiredListener(null)
      window.removeEventListener('popstate', onPopState)
    }
  }, [signOut])

  useEffect(() => {
    if (publicDemo) {
      void connectGuest()
      return
    }
    if (getAccessToken()) return
    let canceled = false
    void refreshAccessToken().then((nextToken) => {
      if (!canceled && nextToken) setToken(nextToken)
    })
    return () => { canceled = true }
  }, [connectGuest])

  useEffect(() => {
    if (publicDemo && !token) return
    const activeToken = getAccessToken() || token
    if (!activeToken) return
    const needsProfile = !hydratedSessionRef.current
    const needsIncidents = workbench && !loadedIncidentsRef.current
    const targetId = workbench && !invalidIncidentPath
      ? (requestedIncident || (selected ? null : sessionStorage.getItem('reliai.incident')))
      : null
    if (!needsProfile && !needsIncidents && !targetId) return

    let canceled = false
    const restore = async () => {
      setBusy(needsProfile ? 'Restoring your investigation' : 'Loading incidents')
      try {
        const [profile, items] = await Promise.all([
          needsProfile ? request<UserProfile>('/auth/me', activeToken) : Promise.resolve(null),
          needsIncidents ? fetchIncidents(activeToken) : Promise.resolve(null),
        ])
        if (canceled) return
        if (profile) {
          hydratedSessionRef.current = true
          setRole(profile.role)
          setUserEmail(profile.email)
        }
        if (items) {
          loadedIncidentsRef.current = true
          setIncidents(items)
        }
        if (targetId && selected?.id !== targetId) {
          try {
            const [incident, details, timeline, reviews] = await fetchInvestigation(targetId, activeToken)
            if (canceled) return
            setSelected(incident)
            setInvestigation(details)
            setEvents([...timeline])
            setRecommendations([...reviews])
            sessionStorage.setItem('reliai.incident', targetId)
          } catch (cause) {
            if (canceled) return
            if (cause instanceof RequestError && cause.status === 404) {
              sessionStorage.removeItem('reliai.incident')
              if (requestedIncident) {
                window.history.replaceState({}, '', '/incidents')
                setPath('/incidents')
              }
              setInfoNotice('Previously opened incident was not found.')
            } else {
              throw cause
            }
          }
        }
      } catch (cause) {
        if (canceled) return
        if (cause instanceof RequestError && cause.status === 401) {
          signOut()
        }
        setError(cause instanceof Error ? cause.message : 'Could not restore the investigation')
      } finally {
        if (!canceled) setBusy('')
      }
    }
    void restore()
    return () => { canceled = true }
  }, [token, workbench, requestedIncident, invalidIncidentPath, selected, signOut])

  useEffect(() => {
    if (!token || !workbench || !autoRefresh) return
    const timer = window.setInterval(() => {
      const currentToken = getAccessToken() || token
      if (!currentToken) return
      const seq = ++incidentRequestSeqRef.current
      void fetchIncidents(currentToken)
        .then((items) => {
          if (seq === incidentRequestSeqRef.current) setIncidents(items)
        })
        .catch(() => undefined)
    }, 10_000)
    return () => window.clearInterval(timer)
  }, [token, workbench, autoRefresh])

  const palette=useRef<HTMLDialogElement>(null)
  const [query,search]=useState('')
  const matches=allNavItems.filter(item=>(!publicDemo||navGroups[0].items.includes(item))&&item.label.toLowerCase().includes(query.toLowerCase()))
  useEffect(()=>{
    function shortcut(e:KeyboardEvent){
      if(token&&(e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k'){
        e.preventDefault()
        search('')
        palette.current?.showModal()
      }
    }
    window.addEventListener('keydown',shortcut)
    return ()=>window.removeEventListener('keydown',shortcut)
  },[token])
  const currentSection = allNavItems.find(({ href }) => path.startsWith(href))?.label
    ?? (workbench ? 'Incidents' : 'Not found')

  const feedback = (
    <>
      {error && (
        <div className="notice notice-error" role="alert">
          <span>{error}</span>
          <button type="button" className="notice-dismiss" aria-label="Dismiss error" onClick={() => setError('')}>
            <X size={14} aria-hidden="true" />
          </button>
        </div>
      )}
      {infoNotice && (
        <div className="notice notice-success" role="status">
          <span>{infoNotice}</span>
          <button type="button" className="notice-dismiss" aria-label="Dismiss notice" onClick={() => setInfoNotice('')}>
            <X size={14} aria-hidden="true" />
          </button>
        </div>
      )}
      {busy && (
        <p className="notice notice-progress" role="status">
          <Activity size={15} aria-hidden="true" /> {busy}…
        </p>
      )}
    </>
  )

  if (!token) {
    if (publicDemo) {
      return (
        <main className="auth-layout viva-entry">
          <section className="auth-side" aria-labelledby="viva-title">
            <div className="auth-form">
              <Wordmark />
              <h1 id="viva-title">ReliAI viva demo</h1>
              <p>Read-only workbench with synthetic checkout data.</p>
              {guestStatus === 'connecting' ? (
                <p role="status">Connecting to the demo. A sleeping server can take about a minute to wake up.</p>
              ) : (
                <>
                  <p role="alert">The demo server is unavailable or still waking up.</p>
                  <Button onClick={() => void connectGuest()}>Retry connection</Button>
                </>
              )}
            </div>
          </section>
        </main>
      )
    }
    return (
      <AuthScreen
        register={register}
        busy={busy}
        feedback={feedback}
        onToggleRegister={import.meta.env.VITE_MANAGED_ACCOUNTS === 'true' ? undefined : () => setRegister((prev) => !prev)}
        onSubmit={authenticate}
      />
    )
  }

  return (
    <div className="app-shell" onClick={handleInternalLink}>
      <a className="skip-link" href="#main-content">Skip to content</a>
      <dialog ref={palette} className="palette" aria-label="Navigate">
        <input autoFocus placeholder="Find a page…" aria-label="Find a page" value={query} onChange={e=>search(e.target.value)} onKeyDown={e=>{if(e.key==='Enter'&&matches.length){navigate(matches[0].href);palette.current?.close()}}}/>
        {matches.map(({label,href,icon:Icon})=><Button key={href} onClick={()=>{navigate(href);palette.current?.close()}}><Icon size={16}/>{label}</Button>)}
        {!matches.length&&<p>No matching pages</p>}
        <Button onClick={()=>palette.current?.close()}>Close · Esc</Button>
      </dialog>
      <aside className={`sidebar ${mobileNavOpen ? 'sidebar-open' : ''}`}>
        <a className="sidebar-brand" href="/dashboard" aria-label="ReliAI dashboard">
          <Wordmark />
        </a>
        <Performance/>
        <nav className="navigation"
 aria-label="ReliAI">
          {(publicDemo ? navGroups.slice(0, 1) : navGroups).map(({ group, items }) => (
            <div className="nav-section" key={group}>
              <span className="nav-group">{group}</span>
              {items.map(({ href, label, icon: Icon }) => {
                const active = href === '/incidents' ? workbench : path === href || path.startsWith(href + '/')
                return (
                  <a key={href} href={href} aria-current={active ? 'page' : undefined}>
                    <Icon size={17} aria-hidden="true" />
                    <span>{label}</span>
                  </a>
                )
              })}
            </div>
          ))}
        </nav>
        {!publicDemo && <div className="sidebar-footer">
          {userEmail && (
            <div className="sidebar-account">
              <span className="sidebar-email" title={userEmail}>{userEmail}</span>
              <Pill tone={canOperate ? 'blue' : 'neutral'}>{role || 'user'}</Pill>
            </div>
          )}
          <Button
            variant="quiet"
            onClick={() => void run('Signing out', async () => {
              await request<void>('/auth/logout', getAccessToken() || token, undefined, 'POST').catch(() => undefined)
              signOut()
            })}
          >
            <LogOut size={16} aria-hidden="true" /> Sign out
          </Button>
        </div>}
      </aside>

      <div className="app-main">
        <header className="workspace-bar">
          <div className="workspace-title">
            <Button
              type="button"
              variant="quiet"
              className="icon-button mobile-nav-toggle"
              aria-label="Toggle navigation"
              aria-expanded={mobileNavOpen}
              onClick={() => setMobileNavOpen((open) => !open)}
            >
              {mobileNavOpen ? <X size={18} aria-hidden="true" /> : <Menu size={18} aria-hidden="true" />}
            </Button>
            <span className="workspace-label">
              <span className="workspace-icon"><Waypoints size={16} aria-hidden="true" /></span>
              Operations workspace
            </span>
          </div>
          <Button onClick={()=>{search('');palette.current?.showModal()}}>Search <kbd>Ctrl K</kbd></Button>
          {publicDemo&&<Pill>Viva demo · Synthetic data · Read-only</Pill>}
          <span className="sr-only">{currentSection}</span>
        </header>

        <main key={path} id="main-content" className="main-content">
          {feedback}
          {invalidIncidentPath || (!workbench && !knownMonitoring) ? (
            <Panel className="incident-empty">
              <Empty>
                <p>Page not found: <code>{path}</code></p>
                <a className="inline-link" href="/incidents">Return to Incidents</a>
              </Empty>
            </Panel>
          ) : !workbench ? (
            <MonitoringPages token={token} path={path} />
          ) : (
            <IncidentWorkbench
              token={token}
              busy={busy}
              canOperate={canOperate}
              incidents={incidents}
              selected={selected}
              investigation={investigation}
              events={events}
              recommendations={recommendations}
              autoRefresh={autoRefresh}
              setAutoRefresh={setAutoRefresh}
              onRun={run}
              onLoadIncidents={() => loadIncidents(token)}
              onOpenIncident={(id) => openIncident(id, token)}
              onAfterDelete={(deletedId) => {
                incidentRequestSeqRef.current += 1
                setIncidents((items) => items.filter((item) => item.id !== deletedId))
                setSelected(null)
                setInvestigation(null)
                setEvents([])
                setRecommendations([])
                sessionStorage.removeItem('reliai.incident')
                if (window.location.pathname.startsWith('/incidents/')) {
                  window.history.replaceState({}, '', '/incidents')
                  setPath('/incidents')
                }
              }}
              onNotify={(msg) => setInfoNotice(msg)}
            />
          )}
        </main>
      </div>
    </div>
  )
}
