import { useState, type FormEvent, type ReactNode } from 'react'
import { Activity, ArrowRight, Eye, EyeOff } from 'lucide-react'
import { Button, Wordmark } from './UI'
import { Hero, Performance } from './Infrastructure'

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
  const [visible,show]=useState(false)
  return (
    <main className="auth-layout entry">
      <header><Wordmark/><Performance/></header>
      <section className="intro">
        <div className="auth-kicker"><Activity size={16}/> Infrastructure intelligence</div>
        <h1>Trace the signal.<br/><span>Find the cause.</span></h1>
        <Hero/>
        <small>Illustrative service network</small>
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
              : 'Enter your workspace credentials to continue.'}
          </p>
          {feedback}
          <form onSubmit={onSubmit}>
            <label>
              Email
              <input name="email" type="email" autoComplete="username" placeholder="engineer@reliai.local" required />
            </label>
            <label>
              Password
              <span className="password-wrap"><input
                name="password"
                type={visible ? "text" : "password"}
                minLength={8}
                placeholder="Enter your password"
                autoComplete={register ? 'new-password' : 'current-password'}
                required
              /><button type="button" aria-label={visible?'Hide password':'Show password'} onClick={()=>show(!visible)}>{visible?<EyeOff size={18}/>:<Eye size={18}/>}</button></span>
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
                New accounts have observer access. Only engineers and admins can resolve incidents or approve actions.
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
