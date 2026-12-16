export class RequestError extends Error {
  readonly status: number

  constructor(message: string, status: number) {
    super(message)
    this.status = status
  }
}

const demoApi = import.meta.env.VITE_PUBLIC_DEMO_API_URL?.replace(/\/+$/, '') || ''
export const publicDemo = Boolean(demoApi)
const TOKEN_STORAGE_KEY = publicDemo ? 'reliai.demoAccessToken' : 'reliai.accessToken'
const NON_REFRESH_AUTH_PATHS = new Set([
  '/auth/login',
  '/auth/register',
  '/auth/refresh',
  '/auth/logout',
  '/auth/logout-all',
])

let refreshPromise: Promise<string | null> | null = null
let tokenRefreshListener: ((nextToken: string) => void) | null = null
let authExpiredListener: (() => void) | null = null
let sessionEpoch = 0

export function setTokenRefreshListener(listener: ((nextToken: string) => void) | null) {
  tokenRefreshListener = listener
}

export function setAuthExpiredListener(listener: (() => void) | null) {
  authExpiredListener = listener
}

export function getAccessToken(): string {
  return sessionStorage.getItem(TOKEN_STORAGE_KEY) || ''
}

export function storeAccessToken(nextToken: string) {
  if (nextToken) {
    sessionStorage.setItem(TOKEN_STORAGE_KEY, nextToken)
  } else {
    sessionEpoch += 1
    refreshPromise = null
    sessionStorage.removeItem(TOKEN_STORAGE_KEY)
  }
}

export async function refreshAccessToken(): Promise<string | null> {
  if (!refreshPromise) {
    const startEpoch = sessionEpoch
    refreshPromise = fetch(publicDemo ? `${demoApi}/api/v1/auth/guest` : '/api/v1/auth/refresh', {
      method: publicDemo ? 'GET' : 'POST',
      credentials: publicDemo ? 'omit' : 'include',
      ...(publicDemo ? { signal: AbortSignal.timeout(90_000) } : {}),
    })
      .then(async (response) => {
        if (!response.ok || startEpoch !== sessionEpoch) return null
        const body = (await response.json().catch(() => null)) as { access_token?: string } | null
        const nextToken = body?.access_token ?? null
        if (nextToken && startEpoch === sessionEpoch) {
          storeAccessToken(nextToken)
          tokenRefreshListener?.(nextToken)
          return nextToken
        }
        return null
      })
      .catch(() => null)
      .finally(() => {
        refreshPromise = null
      })
  }
  return refreshPromise
}

function formatErrorDetail(detail: unknown, status: number): string {
  if (typeof detail === 'string' && detail) return detail
  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => (typeof item === 'object' && item && 'msg' in item ? String(item.msg) : ''))
      .filter(Boolean)
    if (messages.length) return messages.join('; ')
  }
  return `Request failed (${status})`
}

export async function request<T>(
  path: string,
  token = '',
  payload?: object,
  method = payload ? 'POST' : 'GET',
): Promise<T> {
  const perform = (bearer: string) => {
    const headers = new Headers()
    if (bearer) headers.set('Authorization', `Bearer ${bearer}`)
    if (payload) headers.set('Content-Type', 'application/json')
    return fetch(`${demoApi}/api/v1${path}`, {
      headers,
      method,
      credentials: publicDemo ? 'omit' : 'include',
      body: payload ? JSON.stringify(payload) : undefined,
    })
  }

  // Prefer the newest stored access token when making an authenticated call so sequential
  // requests inside one async handler never reuse an older closed-over expired JWT.
  const activeToken = token ? (getAccessToken() || token) : ''
  let response = await perform(activeToken)
  const cleanPath = path.split('?')[0]
  if (response.status === 401 && activeToken && !NON_REFRESH_AUTH_PATHS.has(cleanPath)) {
    const refreshed = await refreshAccessToken()
    if (refreshed) {
      response = await perform(refreshed)
    } else if (getAccessToken()) {
      authExpiredListener?.()
    }
  }

  if (!response.ok) {
    const body = await response.json().catch(() => null)
    throw new RequestError(formatErrorDetail(body?.detail, response.status), response.status)
  }
  return response.status === 204 ? (undefined as T) : response.json()
}
