import { useState } from 'react'
import type { FormEvent } from 'react'
import './styles.css'

type Link = { code: string; shortUrl: string }
type Day = { date: string; redirectCount: number }
type Analytics = { code: string; redirectCount: number; days?: Day[] }
type Action = 'create' | 'analytics' | 'expiration'

const shortCode = '[A-Za-z0-9]{8}'
const countFormat = new Intl.NumberFormat()

function object(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function validCount(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
}

function parseLink(value: Record<string, unknown>): Link {
  if (typeof value.code !== 'string' || !/^[A-Za-z0-9]{8}$/.test(value.code)
      || typeof value.shortUrl !== 'string') {
    throw new Error('The service returned an invalid short link.')
  }
  const parsed = new URL(value.shortUrl)
  if (!['http:', 'https:'].includes(parsed.protocol) || parsed.username || parsed.password) {
    throw new Error('The service returned an invalid short URL.')
  }
  return { code: value.code, shortUrl: value.shortUrl }
}

function parseAnalytics(value: Record<string, unknown>, code: string): Analytics {
  if (value.code !== code || !validCount(value.redirectCount)) {
    throw new Error('The service returned an invalid analytics response.')
  }
  if (value.days === undefined) return { code, redirectCount: value.redirectCount }
  if (!Array.isArray(value.days) || value.days.length !== 7) {
    throw new Error('The service returned an invalid seven-day breakdown.')
  }
  const days = value.days.map((day: unknown) => {
    if (!object(day) || typeof day.date !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(day.date)
        || !validCount(day.redirectCount)) {
      throw new Error('The service returned an invalid daily count.')
    }
    return { date: day.date, redirectCount: day.redirectCount }
  })
  return { code, redirectCount: value.redirectCount, days }
}

async function api(path: string, init?: RequestInit): Promise<Record<string, unknown>> {
  let response: Response
  try {
    response = await fetch(path, { ...init, credentials: 'omit', redirect: 'error', cache: 'no-store' })
  } catch {
    throw new Error('Could not reach the service. Check that Spring Boot and the frontend proxy are running.')
  }
  const data: unknown = await response.json().catch(() => null)
  if (!response.ok) {
    const reason = object(data) && typeof data.error === 'string' ? data.error : response.statusText
    const retry = response.headers.get('Retry-After')
    throw new Error(`HTTP ${response.status} · ${reason}.${retry && /^\d+$/.test(retry) ? ` Try again in ${retry}s.` : ''}`)
  }
  if (!object(data)) throw new Error('Expected a JSON response from the Spring Boot service.')
  return data
}

function ErrorMessage({ message }: { message: string }) {
  return message ? <p className="error-message" role="alert">{message}</p> : null
}

export default function App() {
  const [destination, setDestination] = useState('')
  const [link, setLink] = useState<Link | null>(null)
  const [code, setCode] = useState('')
  const [analytics, setAnalytics] = useState<Analytics | null>(null)
  const [working, setWorking] = useState<Action | null>(null)
  const [errors, setErrors] = useState<Partial<Record<Action, string>>>({})
  const [copyMessage, setCopyMessage] = useState('')
  const [token, setToken] = useState('')
  const [expiration, setExpiration] = useState('')
  const [expiryMessage, setExpiryMessage] = useState('')

  function selectCode(next: string) {
    setCode(next)
    setAnalytics(null)
    setExpiryMessage('')
    setErrors(previous => ({ ...previous, analytics: '', expiration: '' }))
  }

  async function request(action: Action, work: () => Promise<void>) {
    if (working) return
    setWorking(action)
    setErrors(previous => ({ ...previous, [action]: '' }))
    try {
      await work()
    } catch (error) {
      setErrors(previous => ({ ...previous, [action]: error instanceof Error ? error.message : 'Request failed.' }))
    } finally {
      setWorking(null)
    }
  }

  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setCopyMessage('')
    setLink(null)
    void request('create', async () => {
      const result = parseLink(await api('/api/urls', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url: destination }),
      }))
      setLink(result)
      selectCode(result.code)
    })
  }

  function inspect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setAnalytics(null)
    void request('analytics', async () => {
      setAnalytics(parseAnalytics(await api(`/api/urls/${encodeURIComponent(code)}/analytics`), code))
    })
  }

  async function copyLink() {
    if (!link) return
    try {
      await navigator.clipboard.writeText(link.shortUrl)
      setCopyMessage('Copied.')
    } catch {
      setCopyMessage('Select the short URL and copy it manually.')
    }
  }

  function updateExpiration(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const submitter = (event.nativeEvent as SubmitEvent).submitter
    const clear = submitter instanceof HTMLButtonElement && submitter.value === 'clear'
    setExpiryMessage('')
    void request('expiration', async () => {
      if (!code.match(/^[A-Za-z0-9]{8}$/)) throw new Error('Enter an eight-character short code.')
      if (!token.trim()) throw new Error('Enter your operator token.')
      if (!clear && !expiration) throw new Error('Choose an expiration date and time in UTC.')
      const expiresAt = clear ? null : new Date(expiration + 'Z').toISOString()
      const result = await api(`/api/urls/${encodeURIComponent(code)}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + token },
        body: JSON.stringify({ expiresAt }),
      })
      if (result.code !== code || (result.expiresAt !== null && typeof result.expiresAt !== 'string')) {
        throw new Error('The service returned an invalid expiration response.')
      }
      setToken('')
      if (clear) setExpiration('')
      setExpiryMessage(result.expiresAt === null ? 'Expiration cleared.' : `Expires at ${result.expiresAt}.`)
    })
  }

  const busy = working !== null
  return <div className="shell">
    <a className="skip-link" href="#workspace">Skip to workspace</a>
    <header className="masthead">
      <div className="masthead-inner">
        <a href="#workspace" className="brand"><span aria-hidden="true" className="brand-mark" />Shortlink</a>
        <nav aria-label="Workspace">
          <a href="#create">Create</a><a href="#analytics">Analytics</a><a href="#expiration">Expiration</a>
        </nav>
      </div>
    </header>
    <main id="workspace">
      <div className="intro">
        <h1>Link workspace</h1>
        <p>Create a short link, open it to record a redirect, then check its analytics.</p>
      </div>

      <div className="cards">
        <section className="card" id="create" aria-labelledby="create-title">
          <div className="card-heading">
            <p className="operation"><b>POST</b> /api/urls</p>
            <h2 id="create-title">Create a link</h2>
          </div>
          <form onSubmit={create}>
            <fieldset disabled={busy}>
              <label htmlFor="destination">Destination URL</label>
              <input id="destination" type="url" value={destination} onChange={e => setDestination(e.target.value)}
                placeholder="https://example.com/article" autoCapitalize="none" spellCheck={false} required />
              <button className="primary" type="submit">{working === 'create' ? 'Creating…' : 'Create short link'}</button>
            </fieldset>
          </form>
          <ErrorMessage message={errors.create ?? ''} />
          {link && <div className="result" aria-live="polite">
            <h3>Short link</h3>
            <a className="short-url" href={link.shortUrl} target="_blank" rel="noopener noreferrer">{link.shortUrl}</a>
            <div className="actions">
              <a className="secondary" href={link.shortUrl} target="_blank" rel="noopener noreferrer">Open link <span aria-hidden="true">↗</span></a>
              <button type="button" className="secondary" onClick={copyLink}>Copy URL</button>
              {copyMessage && <span role="status" className="hint">{copyMessage}</span>}
            </div>
          </div>}
        </section>

        <section className="card" id="analytics" aria-labelledby="analytics-title">
          <div className="card-heading">
            <p className="operation"><b>GET</b> /api/urls/{'{code}'}/analytics</p>
            <h2 id="analytics-title">Check analytics</h2>
          </div>
          <form onSubmit={inspect}>
            <fieldset disabled={busy}>
              <label htmlFor="analytics-code">Short code</label>
              <input id="analytics-code" value={code} onChange={e => selectCode(e.target.value)}
                placeholder="8-character code" pattern={shortCode} maxLength={8} required
                autoCapitalize="none" autoCorrect="off" spellCheck={false} />
              <button type="submit" className="primary">{working === 'analytics' ? 'Loading…' : 'Get analytics'}</button>
            </fieldset>
          </form>
          <ErrorMessage message={errors.analytics ?? ''} />
          {analytics && <div className="result analytics-result" aria-live="polite">
            <p className="metric-label">Lifetime redirects</p>
            <strong className="metric">{countFormat.format(analytics.redirectCount)}</strong>
            <h3>Last 7 days <span className="utc">UTC</span></h3>
            {analytics.days ? <table>
              <thead><tr><th scope="col">Date</th><th scope="col">Redirects</th></tr></thead>
              <tbody>{analytics.days.map(day => <tr key={day.date}>
                <td><time dateTime={day.date}>{day.date}</time></td><td>{countFormat.format(day.redirectCount)}</td>
              </tr>)}</tbody>
            </table> : <p className="hint">This service version returns the lifetime total only.</p>}
          </div>}
        </section>
      </div>

      <details className="card operator" id="expiration">
        <summary>
          <span><span className="operation"><b>PATCH</b> /api/urls/{'{code}'}</span>
          <span className="summary-title">Manage expiration</span></span>
          <span className="toggle" aria-hidden="true" />
        </summary>
        <div className="operator-body">
          <p className="hint">Use your operator token to set or clear the expiration of a short link.</p>
          <form onSubmit={updateExpiration}>
            <fieldset disabled={busy}>
              <div className="operator-fields">
                <div><label htmlFor="operator-code">Code to update</label><input id="operator-code" value={code}
                  onChange={e => selectCode(e.target.value)} placeholder="8-character code" autoCapitalize="none"
                  autoCorrect="off" spellCheck={false} pattern={shortCode} maxLength={8} required /></div>
                <div><label htmlFor="operator-token">Operator token</label><input id="operator-token" type="password"
                  value={token} onChange={e => setToken(e.target.value)} autoComplete="off" required /></div>
                <div><label htmlFor="expires-at">Expiration (UTC)</label><input id="expires-at" type="datetime-local"
                  value={expiration} onChange={e => setExpiration(e.target.value)} step="1" /></div>
              </div>
              <div className="actions"><button type="submit" value="set" className="primary">Set expiration</button>
                <button type="submit" value="clear" className="secondary">Clear expiration</button></div>
            </fieldset>
          </form>
          <ErrorMessage message={errors.expiration ?? ''} />
          {expiryMessage && <p className="success-message" role="status">{expiryMessage}</p>}
        </div>
      </details>
    </main>
  </div>
}
