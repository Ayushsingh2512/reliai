export class RequestError extends Error {
  readonly status: number

  constructor(message: string, status: number) {
    super(message)
    this.status = status
  }
}

export async function request<T>(
  path: string, token = '', payload?: object, method = payload ? 'POST' : 'GET',
): Promise<T> {
  const headers = new Headers()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  if (payload) headers.set('Content-Type', 'application/json')
  const response = await fetch(`/api/v1${path}`, {
    headers, method, body: payload ? JSON.stringify(payload) : undefined,
  })
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    throw new RequestError(
      typeof body?.detail === 'string' ? body.detail : `Request failed (${response.status})`,
      response.status,
    )
  }
  return response.status === 204 ? undefined as T : response.json()
}
