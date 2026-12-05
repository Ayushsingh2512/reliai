import { Activity, ArrowDownRight, ArrowUpRight, ChevronRight, CircleHelp, Terminal } from 'lucide-react'
import type { ButtonHTMLAttributes, HTMLAttributes, ReactNode } from 'react'
import type { LucideIcon } from 'lucide-react'

export function Wordmark() {
  return <div className="wordmark"><span className="brand-mark"><Activity size={21} aria-hidden="true" /></span><span>Reli<span>AI</span></span></div>
}

export function Button({ children, className = '', variant = 'secondary', ...props }: ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: 'primary' | 'secondary' | 'quiet'
}) {
  return <button className={`button button-${variant} ${className}`} {...props}>{children}</button>
}

export function Pill({ children, tone = 'neutral' }: { children: ReactNode; tone?: 'neutral' | 'blue' | 'green' | 'rose' | 'amber' }) {
  return <span className={`pill pill-${tone}`}><span aria-hidden="true" />{children}</span>
}

export function statusTone(status: string) {
  switch (status.toLowerCase()) {
    case 'up': case 'resolved': case 'completed': return 'green'
    case 'open': case 'critical': case 'high': case 'failed': case 'down': return 'rose'
    case 'investigating': case 'blocked': case 'medium': case 'pending': return 'amber'
    case 'analysed': case 'saved': return 'blue'
    default: return 'neutral'
  }
}

export function Status({ state }: { state: string }) {
  return <Pill tone={statusTone(state)}>{state.toLowerCase().replace(/_/g, ' ')}</Pill>
}

export function Skeleton({ label = 'Loading data' }: { label?: string }) {
  return <div className="skeleton" role="status" aria-label={label}>
    <span /><span /><span /><span className="sr-only">{label}</span>
  </div>
}

export function Empty({ children, icon: Icon = CircleHelp }: { children: ReactNode; icon?: LucideIcon }) {
  return <div className="empty"><Icon size={22} aria-hidden="true" /><div>{children}</div></div>
}

export function PageHeading({ section, title, description, action }: {
  section: string; title: string; description?: string; action?: ReactNode
}) {
  return <div className="page-heading"><div><div className="breadcrumb">Workspace <ChevronRight size={13} aria-hidden="true" /> {section}</div>
    <h1>{title}</h1>{description && <p>{description}</p>}
  </div>{action}</div>
}

export function Panel({ className = '', ...props }: HTMLAttributes<HTMLElement>) {
  return <section className={`panel ${className}`} {...props} />
}

export type EvidenceItem = { id: string; kind: string; service: string; observation: string }
export type RcaData = {
  root_cause_summary: string
  affected_component: string | null
  failure_type: string | null
  adjusted_confidence: number | null
  analysis_duration_ms: number | null
  evidence_used: EvidenceItem[]
  suggested_investigation: string[] | null
}

export function EvidenceViewer({ items, linkedPolling }: { items: EvidenceItem[]; linkedPolling?: ReactNode }) {
  return <Panel className="evidence-panel">
    <div className="panel-heading"><div><h2>Linked evidence</h2>{linkedPolling && <p>{linkedPolling}</p>}</div><Pill>{items.length} {items.length === 1 ? 'signal' : 'signals'}</Pill></div>
    {items.length ? <div className="terminal">
      <div className="terminal-bar"><Terminal size={15} aria-hidden="true" /> Evidence viewer</div>
      <ul>{items.map((item) => <li id={`evidence-${item.id}`} key={item.id}>
        <div className="terminal-meta"><span>{item.kind}</span><span>{item.service}</span><code>{item.id.slice(0, 8)}</code></div>
        <p>{item.observation}</p>
      </li>)}</ul>
    </div> : <Empty icon={Terminal}>No linked evidence is available for this incident.</Empty>}
  </Panel>
}

export function RcaPanel({ diagnosis, provider, incident }: { diagnosis: RcaData; provider: string; incident?: string }) {
  const confidence = diagnosis.adjusted_confidence
  const percentage = confidence == null ? null : Math.round(confidence * 100)
  return <Panel className="rca-panel" id="analysis">
    <div className="panel-heading"><div><h2>Root cause analysis</h2><p>{provider}</p></div><Pill tone="green">Saved diagnosis</Pill></div>
    <div className="rca-summary">
      <div><h3>{diagnosis.root_cause_summary}</h3>
        <dl className="rca-facts">
          {diagnosis.affected_component && <div><dt>Affected component</dt><dd>{diagnosis.affected_component}</dd></div>}
          {diagnosis.failure_type && <div><dt>Failure type</dt><dd>{diagnosis.failure_type.replace(/_/g, ' ')}</dd></div>}
          {diagnosis.analysis_duration_ms != null && <div><dt>Analysis time</dt><dd>{diagnosis.analysis_duration_ms} ms</dd></div>}
        </dl>
      </div>
      {percentage != null && <div className="confidence" aria-label={`${percentage}% confidence`}>
        <div className="confidence-ring">
          <svg viewBox="0 0 80 80" aria-hidden="true">
            <circle cx="40" cy="40" r="34" fill="none" stroke="var(--line)" strokeWidth="6" />
            <circle cx="40" cy="40" r="34" fill="none" stroke="var(--blue)" strokeWidth="6" strokeLinecap="round"
              pathLength="100" strokeDasharray={`${percentage} 100`} transform="rotate(-90 40 40)" />
          </svg><strong>{percentage}%</strong>
        </div><span>Confidence</span>
      </div>}
    </div>
    {diagnosis.evidence_used.length > 0 && <div className="citations">
      <h3>Cited evidence</h3><div>{diagnosis.evidence_used.map((item) => (
        <a href={`#evidence-${item.id}`} key={item.id}><span>{item.kind} · {item.id.slice(0, 8)}</span><ArrowDownRight size={14} aria-hidden="true" /></a>
      ))}</div>
    </div>}
    {!!diagnosis.suggested_investigation?.length && <div className="rca-next"><h3>Suggested investigation</h3>
      <ol>{diagnosis.suggested_investigation.map((step) => <li key={step}>{step}</li>)}</ol>
    </div>}
    {incident && <a className="inline-link" href={`/incidents/${incident}`}>Open incident <ArrowUpRight size={14} aria-hidden="true" /></a>}
  </Panel>
}
