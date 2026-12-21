import { IncidentMap } from './Infrastructure'
import { useState } from 'react'
import {
  CircleAlert, Clock3, History, Plus, RefreshCw, Search, ShieldAlert, Sparkles, Trash2, X,
} from 'lucide-react'
import { publicDemo, request } from '../api'
import {
  type Diagnosis, type Incident, type IncidentEvent, type Investigation, type ProviderMode,
  type Recommendation, providerLabels,
} from '../types'
import { Button, Empty, EvidenceViewer, PageHeading, Panel, Pill, RcaPanel, Skeleton, Status } from './UI'

type StatusFilter = 'ALL' | 'OPEN' | 'INVESTIGATING' | 'ANALYSED' | 'RESOLVED' | 'FALSE_POSITIVE'

const DETECTED_RULES = new Set([
  'order_service_http_5xx',
  'order_service_latency_p99',
  'order_service_db_query_latency',
  'order_service_db_pool_exhaustion',
  'user_service_db_query_latency',
  'order_service_redis_unavailable',
  'user_service_unavailable',
  'user_order_gateway_cascade',
  'order_service_memory_pressure',
])

function isoUtc(value: string) {
  return /Z$|[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`
}

function formatTimeLabel(value: string) {
  return new Date(isoUtc(value)).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
}

export function IncidentWorkbench({
  token,
  busy,
  canOperate,
  incidents,
  selected,
  investigation,
  events,
  recommendations,
  autoRefresh,
  setAutoRefresh,
  onRun,
  onLoadIncidents,
  onOpenIncident,
  onAfterDelete,
  onNotify,
}: {
  token: string
  busy: string
  canOperate: boolean
  incidents: Incident[]
  selected: Incident | null
  investigation: Investigation | null
  events: IncidentEvent[]
  recommendations: Recommendation[]
  autoRefresh: boolean
  setAutoRefresh: (value: boolean) => void
  onRun: (label: string, action: () => Promise<void>) => Promise<void>
  onLoadIncidents: () => Promise<void>
  onOpenIncident: (id: string) => Promise<void>
  onAfterDelete: (deletedId: string) => void
  onNotify: (message: string) => void
}) {
  const [provider, setProvider] = useState<ProviderMode>('offline')
  const [mapOpen, setMapOpen] = useState(false)
  const [searchQuery, setSearchQuery] = useState('')
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('ALL')
  const [showCreateForm, setShowCreateForm] = useState(false)
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null)

  const diagnosis = investigation?.diagnosis
  const savedProvider = diagnosis?.is_mock ? 'mock' : diagnosis?.rca_mode === 'RCA_AI' ? 'live' : 'offline'
  const automaticallyDetected = !!selected?.created_by_rule && DETECTED_RULES.has(selected.created_by_rule)
  const synthetic = selected?.created_by_rule === 'demo_s1_http_5xx'
  const incidentSummary = selected && investigation

  const normalizedQuery = searchQuery.trim().toLowerCase()
  const filteredIncidents = incidents.filter((incident) => {
    if (statusFilter !== 'ALL' && incident.status !== statusFilter) return false
    if (!normalizedQuery) return true
    return (
      incident.title.toLowerCase().includes(normalizedQuery)
      || incident.id.toLowerCase().includes(normalizedQuery)
      || incident.severity.toLowerCase().includes(normalizedQuery)
    )
  })

  return (
    <>
      <PageHeading
        section="Incidents"
        title={selected?.title ?? 'Incidents'}
        description={selected?.description || 'Review detected reliability incidents, inspect linked signals, and run grounded RCA.'}
        action={
          <>
            {canOperate && (
              <Button variant="secondary" disabled={!!busy} onClick={() => setShowCreateForm((open) => !open)}>
                <Plus size={15} aria-hidden="true" /> New incident
              </Button>
            )}
            {selected && canOperate && selected.status !== 'RESOLVED' && (
              <Button
                variant="primary"
                disabled={!!busy}
                onClick={() => void onRun('Resolving incident', async () => {
                  await request<Incident>(`/incidents/${selected.id}`, token, { status: 'RESOLVED' }, 'PATCH')
                  await onOpenIncident(selected.id)
                })}
              >
                Resolve incident
              </Button>
            )}
            {selected && canOperate && selected.status === 'RESOLVED' && (
              <Button
                disabled={!!busy}
                onClick={() => void onRun('Reopening incident', async () => {
                  await request<Incident>(`/incidents/${selected.id}`, token, { status: 'OPEN' }, 'PATCH')
                  await onOpenIncident(selected.id)
                })}
              >
                Reopen incident
              </Button>
            )}
            {selected && canOperate && selected.status !== 'FALSE_POSITIVE' && selected.status !== 'RESOLVED' && (
              <Button
                variant="quiet"
                disabled={!!busy}
                onClick={() => void onRun('Marking false positive', async () => {
                  await request<Incident>(`/incidents/${selected.id}`, token, { status: 'FALSE_POSITIVE' }, 'PATCH')
                  await onOpenIncident(selected.id)
                })}
              >
                False positive
              </Button>
            )}
            {selected && canOperate && (
              confirmDeleteId === selected.id ? (
                <Button
                  variant="danger"
                  disabled={!!busy}
                  onClick={() => void onRun('Deleting incident', async () => {
                    const deletedId = selected.id
                    await request<void>(`/incidents/${deletedId}`, token, undefined, 'DELETE')
                    setConfirmDeleteId(null)
                    onAfterDelete(deletedId)
                  })}
                >
                  <Trash2 size={14} aria-hidden="true" /> Confirm delete
                </Button>
              ) : (
                <Button variant="quiet" disabled={!!busy} onClick={() => setConfirmDeleteId(selected.id)}>
                  <Trash2 size={14} aria-hidden="true" /> Delete
                </Button>
              )
            )}
          </>
        }
      />

      {showCreateForm && canOperate && (
        <Panel className="create-incident-panel">
          <div className="panel-heading">
            <div>
              <h2>Report manual incident</h2>
              <p>Create an incident directly for triage and timeline tracking.</p>
            </div>
            <Button
              variant="quiet"
              className="icon-button"
              aria-label="Close new incident form"
              onClick={() => setShowCreateForm(false)}
            >
              <X size={16} aria-hidden="true" />
            </Button>
          </div>
          <form
            className="create-incident-form"
            onSubmit={(event) => {
              event.preventDefault()
              const form = event.currentTarget
              const data = new FormData(form)
              void onRun('Creating incident', async () => {
                const created = await request<Incident>('/incidents', token, {
                  title: data.get('title'),
                  severity: data.get('severity'),
                  description: data.get('description') || null,
                })
                form.reset()
                setShowCreateForm(false)
                await onOpenIncident(created.id)
              })
            }}
          >
            <label>
              Title
              <input name="title" placeholder="Checkout latency degradation" required maxLength={255} />
            </label>
            <label>
              Severity
              <select name="severity" defaultValue="HIGH">
                <option value="CRITICAL">Critical</option>
                <option value="HIGH">High</option>
                <option value="MEDIUM">Medium</option>
                <option value="LOW">Low</option>
              </select>
            </label>
            <label className="create-desc">
              Description
              <input name="description" placeholder="Optional observed impact or symptoms" maxLength={2000} />
            </label>
            <Button variant="primary" disabled={!!busy} type="submit">Create incident</Button>
          </form>
        </Panel>
      )}

      {selected && (
        <div className="incident-meta">
          <Status state={selected.severity} />
          <Status state={selected.status} />
          {automaticallyDetected && <Pill>Collected signals</Pill>}
          {synthetic && <Pill tone="blue">Synthetic sample</Pill>}
          {selected.correlation_score != null && (
            <Pill tone="violet">Correlation {(selected.correlation_score * 100).toFixed(0)}%</Pill>
          )}
          {selected.blast_radius != null && (
            <Pill>Blast radius: {selected.blast_radius}</Pill>
          )}
          <span className="meta-timestamp">
            <Clock3 size={14} aria-hidden="true" />
            <time dateTime={isoUtc(selected.detected_at)}>{formatTimeLabel(selected.detected_at)}</time>
          </span>
        </div>
      )}

      <div className="workspace">
        <section className="panel incident-index" aria-labelledby="incident-index-title">
          <div className="panel-heading">
            <div className="index-title-row">
              <h2 id="incident-index-title">Investigations</h2>
              <Pill>{filteredIncidents.length}</Pill>
            </div>
            <Button
              variant="quiet"
              className="icon-button"
              aria-label="Refresh list"
              title="Refresh list"
              disabled={!!busy}
              onClick={() => void onRun('Refreshing investigations', onLoadIncidents)}
            >
              <RefreshCw size={16} aria-hidden="true" />
            </Button>
          </div>

          {!publicDemo && <Button
            className="create-sample"
            disabled={!!busy}
            onClick={() => {
              setConfirmDeleteId(null)
              void onRun('Creating sample', async () => {
                const sample = await request<{ id: string }>('/demo/incidents', token, {})
                await onOpenIncident(sample.id)
              })
            }}
          >
            <Plus size={16} aria-hidden="true" /> Create S1 sample
          </Button>}

          <div className="index-filters">
            <label className="search-field">
              <Search size={14} aria-hidden="true" />
              <input
                type="search"
                aria-label="Filter incidents"
                placeholder="Filter by title, severity, or ID"
                value={searchQuery}
                onChange={(event) => setSearchQuery(event.target.value)}
              />
            </label>
            <div className="filter-pills" role="group" aria-label="Incident status filter">
              {(['ALL', 'OPEN', 'INVESTIGATING', 'ANALYSED', 'RESOLVED', 'FALSE_POSITIVE'] as const).map((item) => (
                <button
                  key={item}
                  type="button"
                  className={`filter-chip ${statusFilter === item ? 'active' : ''}`}
                  onClick={() => setStatusFilter(item)}
                >
                  {item === 'ALL' ? 'All' : item.toLowerCase().replace(/_/g, ' ')}
                </button>
              ))}
            </div>
            <label className="auto-refresh-toggle">
              <input type="checkbox" checked={autoRefresh} onChange={(event) => setAutoRefresh(event.target.checked)} />
              Auto-refresh (10s)
            </label>
          </div>

          {busy && !incidents.length ? (
            <Skeleton label="Loading incidents" />
          ) : filteredIncidents.length ? (
            <ul className="incidents">
              {filteredIncidents.map((incident) => (
                <li key={incident.id}>
                  <button
                    disabled={!!busy}
                    aria-current={selected?.id === incident.id}
                    onClick={() => {
                      setConfirmDeleteId(null)
                      void onRun('Loading incident', () => onOpenIncident(incident.id))
                    }}
                  >
                    <strong>{incident.title}</strong>
                    <span>
                      <span className="incident-badges">
                        <Status state={incident.status} />
                        <Status state={incident.severity} />
                      </span>
                      <code>{incident.id.slice(0, 8)}</code>
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <Empty icon={Search}>No incidents match the current filter.</Empty>
          )}
        </section>

        {incidentSummary && selected && investigation ? (
          <article className="investigation-grid">
            <div className="investigation-main">
              <EvidenceViewer
                key={selected.id}
                items={investigation.evidence}
                linkedPolling={
                  investigation.latest_poll_at && (
                    <>
                      {investigation.linked_poll_count} linked polls · Latest{' '}
                      <time dateTime={isoUtc(investigation.latest_poll_at)}>
                        {formatTimeLabel(investigation.latest_poll_at)}
                      </time>
                    </>
                  )
                }
              />

              {diagnosis ? (
                <details open className="drawer"><summary>Saved analysis</summary><RcaPanel diagnosis={diagnosis} provider={providerLabels[savedProvider]} /></details>
              ) : (
                !publicDemo && (automaticallyDetected || synthetic || investigation.evidence.length > 0) && (
                  <Panel className="rca-panel">
                    <div className="panel-heading">
                      <div>
                        <h2>Root cause analysis</h2>
                        <p>Run deterministic baseline rules, mock fixtures, or live Gemini diagnostics.</p>
                      </div>
                      <Pill tone="amber">Pending</Pill>
                    </div>
                     {busy==='Running analysis'&&<p role="status"><span className="thinking"/> Waiting for {providerLabels[provider]}…</p>}
                    <div className="pending-controls">
                      <label className="provider">
                        Diagnosis mode
                        <select
                          value={provider}
                          disabled={!!busy}
                          onChange={(event) => setProvider(event.target.value as ProviderMode)}
                        >
                          {Object.entries(providerLabels).map(([mode, label]) => (
                            <option key={mode} value={mode} disabled={mode === 'live' && !canOperate}>
                              {mode === 'live' && !canOperate ? `${label} (engineer only)` : label}
                            </option>
                          ))}
                        </select>
                      </label>
                      <Button
                        variant="primary"
                        disabled={!!busy}
                        onClick={() => void onRun('Running analysis', async () => {
                          await request<Diagnosis>(`/analysis/${selected.id}`, token, { mode: provider })
                          await onOpenIncident(selected.id)
                        })}
                      >
                        <Sparkles size={15} aria-hidden="true" />
                        {provider === 'offline' ? 'Run baseline analysis' : `Run ${providerLabels[provider].toLowerCase()} analysis`}
                      </Button>
                      <Button
                        variant="secondary"
                        disabled={!!busy}
                        onClick={() => void onRun('Queueing background diagnosis', async () => {
                          const queued = await request<{ task_id: string }>(
                            `/analysis/${selected.id}/trigger?mode=${provider}`,
                            token,
                            {},
                          )
                          onNotify(`Queued Celery diagnosis task ${queued.task_id}. Refresh in a moment to view the saved result.`)
                        })}
                      >
                        Queue background job
                      </Button>
                    </div>
                  </Panel>
                )
              )}

              {!publicDemo&&<details className="drawer" onToggle={e=>setMapOpen(e.currentTarget.open)}><summary>Service dependencies · linked evidence</summary>
                {mapOpen&&<IncidentMap key={selected.id} token={token} affected={investigation.evidence.map(item=>item.service)}/>}
              </details>}
              {!!recommendations.length && (<details open className="drawer"><summary>Recommended actions</summary>
                <Panel>
                  <div className="panel-heading">
                    <div>
                      <h2>Remediation review</h2>
                      <p>Human-in-the-loop signoff before operational intervention.</p>
                    </div>
                    <ShieldAlert size={18} aria-hidden="true" className="muted" />
                  </div>
                  <ul className="recommendations">
                    {recommendations.map((item) => (
                      <li key={item.id}>
                        <div className="recommendation-heading">
                          <strong>{item.action}</strong>
                          <Status state={item.status} />
                        </div>
                        <p>{item.reason}</p>
                        <small>
                          {item.risk} risk{item.reviewed_at && ` · Reviewed ${formatTimeLabel(item.reviewed_at)}`}
                        </small>
                        {item.status === 'PENDING' && canOperate && (
                          <div className="provider">
                            {(['approve', 'reject'] as const).map((decision) => (
                              <Button
                                key={decision}
                                variant={decision === 'approve' ? 'primary' : 'quiet'}
                                disabled={!!busy}
                                onClick={() => void onRun('Saving review', async () => {
                                  await request<Recommendation>(`/remediation/${item.id}/${decision}`, token, {})
                                  await onOpenIncident(selected.id)
                                })}
                              >
                                {decision === 'approve' ? 'Approve' : 'Reject'}
                              </Button>
                            ))}
                          </div>
                        )}
                      </li>
                    ))}
                  </ul>
                </Panel></details>
              )}
            </div>

            <Panel className="timeline-panel">
              <div className="panel-heading">
                <div>
                  <h2>Incident timeline</h2>
                  <p>{events.length} {events.length === 1 ? 'recorded event' : 'recorded events'}</p>
                </div>
                <History size={18} aria-hidden="true" className="muted" />
              </div>
              {events.length ? (
                <ol className="timeline">
                  {events.map((event) => (
                    <li key={event.id}><details open><summary>{event.event_type?.replace(/_/g," ")||"Activity"}</summary>
                      <time dateTime={isoUtc(event.occurred_at)}>{formatTimeLabel(event.occurred_at)}</time>
                      <strong>{event.message || event.event_type?.replace(/_/g, ' ') || 'Incident activity'}</strong>
                      <small>{event.actor}</small></details>
                    </li>
                  ))}
                </ol>
              ) : (
                <Empty icon={History}>No recorded activity.</Empty>
              )}
              {!publicDemo && <form
                className="comment-form"
                onSubmit={(event) => {
                  event.preventDefault()
                  const form = event.currentTarget
                  const comment = String(new FormData(form).get('comment') || '').trim()
                  if (!comment) return
                  void onRun('Saving comment', async () => {
                    await request<Incident>(`/incidents/${selected.id}`, token, { comment }, 'PATCH')
                    form.reset()
                    await onOpenIncident(selected.id)
                  })
                }}
              >
                <label>
                  Comment
                  <input name="comment" placeholder="Add an investigation note" required maxLength={2000} />
                </label>
                <Button disabled={!!busy} type="submit">Add comment</Button>
              </form>}
            </Panel>
          </article>
        ) : (
          <Panel className="incident-empty">
            {busy ? (
              <Skeleton label="Loading investigation" />
            ) : (
              <Empty icon={CircleAlert}>
                <h2>Incident investigation</h2>
                <p>Select an investigation from the queue or create a synthetic S1 sample to inspect telemetry and run RCA.</p>
              </Empty>
            )}
          </Panel>
        )}
      </div>
    </>
  )
}
