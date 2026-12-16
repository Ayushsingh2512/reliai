import type { FormEvent, ReactNode } from 'react'
import { Activity, ArrowRight, ShieldCheck, Sparkles, Waypoints } from 'lucide-react'
import { Button, Pill, Wordmark } from './UI'

export function AuthScreen({
  register,
  busy,
  feedback,
  onToggleRegister,
  onSubmit,
}: {
  register: boolean
  busy: string
  feedback: ReactNode
  onToggleRegister?: () => void
  onSubmit: (event: FormEvent<HTMLFormElement>) => void
}) {
  return (
    <main className="auth-layout">
      <section className="auth-story" aria-label="About ReliAI">
        <div className="auth-header-row">
          <Wordmark />
          <Pill tone="blue" pulse>Telemetry Engine</Pill>
        </div>
        <div className="auth-story-content">
          <div className="auth-kicker">
            <Activity size={15} aria-hidden="true" /> Automated SRE Command Center
          </div>
          <h1>
            From signal to<br />
            <span>verified root cause.</span>
          </h1>
          <p>
            Correlate microservice errors, latency spikes, dependency graphs, and logs into
            evidence-cited diagnoses with human-reviewed remediation.
          </p>

          <div className="signal-showcase" aria-hidden="true">
            <div className="showcase-top">
              <span>Live Topology Pulse</span>
              <span className="showcase-badge">S1–S8 Verified Rules</span>
            </div>
            <div className="topology-mini">
              <div className="mini-node">api-gateway</div>
              <span className="mini-edge" />
              <div className="mini-node mini-node-active">order-service</div>
              <span className="mini-edge" />
              <div className="mini-node">postgres / redis</div>
            </div>
            <svg viewBox="0 0 600 150" preserveAspectRatio="none" className="showcase-wave">
              <defs>
                <linearGradient id="signal-fill" x2="0" y2="1">
                  <stop offset="0%" stopColor="#5b9bff" stopOpacity=".36" />
                  <stop offset="100%" stopColor="#5b9bff" stopOpacity="0" />
                </linearGradient>
              </defs>
              <path
                d="M0 112H102L134 96L172 110H226L262 34L290 110H348L374 88L408 110H462L488 58L516 110H600V150H0Z"
                fill="url(#signal-fill)"
              />
              <path
                d="M0 112H102L134 96L172 110H226L262 34L290 110H348L374 88L408 110H462L488 58L516 110H600"
                fill="none"
                stroke="#6ea8ff"
                strokeWidth="2.4"
                vectorEffect="non-scaling-stroke"
              />
              <circle cx="262" cy="34" r="5.5" fill="#fb7185" />
              <circle cx="488" cy="58" r="4.5" fill="#34d399" />
            </svg>
          </div>

          <div className="auth-pillars">
            <div>
              <Waypoints size={16} aria-hidden="true" />
              <span>Multi-signal graph correlation across gateway, API, DB &amp; cache</span>
            </div>
            <div>
              <Sparkles size={16} aria-hidden="true" />
              <span>Citation-enforced LLM &amp; deterministic baseline RCA</span>
            </div>
            <div>
              <ShieldCheck size={16} aria-hidden="true" />
              <span>Role-gated remediation review and incident resolution audit</span>
            </div>
          </div>
        </div>
        <span className="auth-foot">
          <Waypoints size={15} aria-hidden="true" /> Service Health · Incident Response · Grounded RCA
        </span>
      </section>

      <section className="auth-side" aria-labelledby="auth-title">
        <div className="auth-form">
          <div className="auth-lock">
            <Activity size={22} aria-hidden="true" />
          </div>
          <h2 id="auth-title">{register ? 'Create a local account' : 'Sign in to ReliAI'}</h2>
          <p>
            {register
              ? 'Create a standard observer account for this workspace.'
              : 'Use your workspace credentials or bootstrapped engineer account.'}
          </p>
          {feedback}
          <form onSubmit={onSubmit}>
            <label>
              Email
              <input name="email" type="email" autoComplete="username" placeholder="engineer@reliai.local" required />
            </label>
            <label>
              Password
              <input
                name="password"
                type="password"
                minLength={8}
                placeholder="Enter your password"
                autoComplete={register ? 'new-password' : 'current-password'}
                required
              />
            </label>
            <Button variant="primary" disabled={!!busy} type="submit">
              {register ? 'Create account' : 'Sign in'}
              <ArrowRight size={17} aria-hidden="true" />
            </Button>
          </form>
          {onToggleRegister && (
            <Button className="auth-switch" variant="quiet" disabled={!!busy} onClick={onToggleRegister}>
              {register ? 'Use an existing account' : 'Create a local account'}
            </Button>
          )}
          <div className="auth-hint">
            {onToggleRegister ? (
              <small>
                Self-registered accounts receive the <code>user</code> role. Engineer resolution &amp;
                remediation approval require an <code>engineer</code> or <code>admin</code> account.
              </small>
            ) : (
              <small>Use the account provided by your ReliAI administrator.</small>
            )}
          </div>
        </div>
      </section>
    </main>
  )
}
