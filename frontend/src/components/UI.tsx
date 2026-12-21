import { useState } from 'react'
import { Activity, ArrowDownRight, ArrowUpRight, ChevronRight, CircleHelp, Terminal } from 'lucide-react'
import type { ButtonHTMLAttributes, HTMLAttributes, ReactNode } from 'react'
import type { LucideIcon } from 'lucide-react'
import type { Diagnosis, Evidence } from '../types'

export type Tone = 'neutral' | 'blue' | 'green' | 'rose' | 'amber' | 'violet'

export function Wordmark({ compact = false }: { compact?: boolean }) {
  return (
    <div className={`wordmark ${compact ? 'wordmark-compact' : ''}`}>
      <span className="brand-mark">
        <Activity size={19} aria-hidden="true" />
      </span>
      <span className="wordmark-text">
        Reli<span className="wordmark-accent">AI</span>
      </span>
    </div>
  )
}

export function Button({
  children,
  className = '',
  type = 'button',
  variant = 'secondary',
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: 'primary' | 'secondary' | 'quiet' | 'danger'
}) {
  return (
    <button type={type} className={`button button-${variant} ${className}`.trim()} {...props}>
      {children}
    </button>
  )
}

export function Pill({ children, tone = 'neutral', pulse = false }: { children: ReactNode; tone?: Tone; pulse?: boolean }) {
  return (
    <span className={`pill pill-${tone} ${pulse ? 'pill-pulse' : ''}`}>
      <span className="pill-dot" aria-hidden="true" />
      {children}
    </span>
  )
}

function statusTone(status: string): Tone {
  switch (status.toLowerCase()) {
    case 'up':
    case 'resolved':
    case 'completed':
    case 'approved':
    case 'passed':
    case 'ok':
      return 'green'
    case 'open':
    case 'critical':
    case 'high':
    case 'failed':
    case 'down':
    case 'rejected':
    case 'error':
      return 'rose'
    case 'investigating':
    case 'blocked':
    case 'medium':
    case 'pending':
    case 'warning':
    case 'warn':
      return 'amber'
    case 'analysed':
    case 'saved':
    case 'redis':
    case 'info':
      return 'blue'
    default:
      return 'neutral'
  }
}

export function Status({ state }: { state: string }) {
  const normalized = state.toLowerCase()
  const shouldPulse = normalized === 'open' || normalized === 'critical'
  return <Pill tone={statusTone(state)} pulse={shouldPulse}>{normalized.replace(/_/g, ' ')}</Pill>
}

export function MetricCard({
  label,
  value,
  hint,
  tone = 'neutral',
}: {
  label: string
  value: ReactNode
  hint?: ReactNode
  tone?: Tone
}) {
  return (
    <div className={`kpi-card kpi-${tone}`}>
      <span className="kpi-label">{label}</span>
      <strong className="kpi-value">{value}</strong>
      {hint && <span className="kpi-hint">{hint}</span>}
    </div>
  )
}

export function Skeleton({ label = 'Loading data' }: { label?: string }) {
  return (
    <div className="skeleton" role="status" aria-label={label}>
      <span />
      <span />
      <span />
      <span className="sr-only">{label}</span>
    </div>
  )
}

export function Empty({ children, icon: Icon = CircleHelp }: { children: ReactNode; icon?: LucideIcon }) {
  return (
    <div className="empty">
      <div className="empty-icon"><Icon size={20} aria-hidden="true" /></div>
      <div>{children}</div>
    </div>
  )
}

export function PageHeading({
  section,
  title,
  description,
  action,
}: {
  section: string
  title: string
  description?: string | null
  action?: ReactNode
}) {
  return (
    <header className="page-heading">
      <div className="page-heading-copy">
        <div className="breadcrumb">
          <span>Workspace</span>
          <ChevronRight size={13} aria-hidden="true" />
          <span className="breadcrumb-active">{section}</span>
        </div>
        <h1>{title}</h1>
        {description && <p>{description}</p>}
      </div>
      {action && <div className="page-actions">{action}</div>}
    </header>
  )
}

export function Panel({ className = '', ...props }: HTMLAttributes<HTMLElement>) {
  return <section className={`panel ${className}`.trim()} {...props} />
}

export function EvidenceViewer({ items, linkedPolling }: { items: Evidence[]; linkedPolling?: ReactNode }) {
  const [kindFilter, setKindFilter] = useState<string>('ALL')
  const kinds = Array.from(new Set(items.map((item) => item.kind)))
  const visible = kindFilter === 'ALL' ? items : items.filter((item) => item.kind === kindFilter)

  return (
    <Panel className="evidence-panel">
      <div className="panel-heading">
        <div>
          <h2>Linked evidence</h2>
          {linkedPolling ? <p>{linkedPolling}</p> : <p>Telemetry snapshots attached to this investigation.</p>}
        </div>
        <Pill tone="blue">{items.length} {items.length === 1 ? 'signal' : 'signals'}</Pill>
      </div>
      {kinds.length > 1 && (
        <div className="filter-pills evidence-filter" role="group" aria-label="Evidence signal type">
          <button
            type="button"
            className={`filter-chip ${kindFilter === 'ALL' ? 'active' : ''}`}
            onClick={() => setKindFilter('ALL')}
          >
            All ({items.length})
          </button>
          {kinds.map((kind) => (
            <button
              key={kind}
              type="button"
              className={`filter-chip ${kindFilter === kind ? 'active' : ''}`}
              onClick={() => setKindFilter(kind)}
            >
              {kind}
            </button>
          ))}
        </div>
      )}
      {visible.length ? (
        <div className="terminal">
          <div className="terminal-bar">
            <span className="terminal-dots" aria-hidden="true"><i /><i /><i /></span>
            <Terminal size={14} aria-hidden="true" />
            <span>Forensic Signal Stream</span>
          </div>
          <ul>
            {visible.map((item) => (
              <li id={`evidence-${item.id}`} key={item.id}>
                <details open><summary className="terminal-meta">
                  <Pill tone={item.kind.toLowerCase() === 'log' ? 'amber' : 'blue'}>{item.kind}</Pill>
                  <span className="evidence-service">{item.service}</span>
                  <code>{item.id.slice(0, 8)}</code>
                </summary>
                <p>{item.observation}</p></details>
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <Empty icon={Terminal}>No linked evidence is available for this incident.</Empty>
      )}
    </Panel>
  )
}

export function RcaPanel({ diagnosis, provider, incident }: { diagnosis: Diagnosis; provider: string; incident?: string }) {
  const confidence = diagnosis.adjusted_confidence
  const percentage = confidence == null ? null : Math.max(0, Math.min(100, Math.round(confidence * 100)))
  const ringTone = percentage != null && percentage >= 80 ? 'var(--green)' : percentage != null && percentage >= 60 ? 'var(--blue)' : 'var(--amber)'

  return (
    <Panel className="rca-panel" id="analysis">
      <div className="panel-heading">
        <div>
          <h2>Root cause analysis</h2>
          <p>{provider}</p>
        </div>
        <Pill tone="green">Saved diagnosis</Pill>
      </div>
      <div className="rca-summary">
        <div className="rca-copy">
          <h3>{diagnosis.root_cause_summary}</h3>
          <dl className="rca-facts">
            {diagnosis.affected_component && (
              <div>
                <dt>Affected component</dt>
                <dd>{diagnosis.affected_component}</dd>
              </div>
            )}
            {diagnosis.failure_type && (
              <div>
                <dt>Failure type</dt>
                <dd>{diagnosis.failure_type.replace(/_/g, ' ')}</dd>
              </div>
            )}
            {diagnosis.analysis_duration_ms != null && (
              <div>
                <dt>Analysis time</dt>
                <dd>{diagnosis.analysis_duration_ms} ms</dd>
              </div>
            )}
          </dl>
        </div>
        {percentage != null && (
          <div className="confidence" aria-label={`${percentage}% confidence`}>
            <div className="confidence-ring">
              <svg viewBox="0 0 80 80" aria-hidden="true">
                <circle cx="40" cy="40" r="34" fill="none" stroke="var(--line)" strokeWidth="6" />
                <circle
                  cx="40"
                  cy="40"
                  r="34"
                  fill="none"
                  stroke={ringTone}
                  strokeWidth="6"
                  strokeLinecap="round"
                  pathLength="100"
                  strokeDasharray={`${percentage} 100`}
                  transform="rotate(-90 40 40)"
                />
              </svg>
              <strong>{percentage}%</strong>
            </div>
            <span>Confidence</span>
          </div>
        )}
      </div>
      {diagnosis.evidence_used.length > 0 && (
        <div className="citations">
          <h3>Cited evidence</h3>
          <div>
            {diagnosis.evidence_used.map((item) => (
              <a href={`#evidence-${item.id}`} key={item.id} onClick={e=>{
                e.preventDefault()
                document.querySelector<HTMLButtonElement>('.evidence-filter button')?.click()
                requestAnimationFrame(()=>{
                  const el=document.getElementById('evidence-'+item.id)
                  el?.querySelector('details')?.setAttribute('open','')
                  el?.scrollIntoView({block:'center'})
                  el?.querySelector('summary')?.focus()
                })
              }}>
                <span>{item.kind} · {item.id.slice(0, 8)}</span>
                <ArrowDownRight size={14} aria-hidden="true" />
              </a>
            ))}
          </div>
        </div>
      )}
      {!!diagnosis.suggested_investigation?.length && (
        <div className="rca-next">
          <h3>Suggested investigation</h3>
          <ol>
            {diagnosis.suggested_investigation.map((step) => (
              <li key={step}>{step}</li>
            ))}
          </ol>
        </div>
      )}
      {incident && (
        <a className="inline-link" href={`/incidents/${incident}`}>
          Open incident <ArrowUpRight size={14} aria-hidden="true" />
        </a>
      )}
    </Panel>
  )
}
