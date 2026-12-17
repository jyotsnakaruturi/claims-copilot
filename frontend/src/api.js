// Small wrapper around fetch: adds the login token, turns API errors into readable messages.

const TOKEN_KEY = 'claims_token'
const USER_KEY = 'claims_user'

export const session = {
  get token() { return sessionStorage.getItem(TOKEN_KEY) },
  get user() {
    const raw = sessionStorage.getItem(USER_KEY)
    return raw ? JSON.parse(raw) : null
  },
  save(token, user) {
    sessionStorage.setItem(TOKEN_KEY, token)
    sessionStorage.setItem(USER_KEY, JSON.stringify(user))
  },
  clear() {
    sessionStorage.removeItem(TOKEN_KEY)
    sessionStorage.removeItem(USER_KEY)
  },
}

export class ApiError extends Error {
  constructor(status, message) {
    super(message)
    this.status = status
  }
}

function messageFrom(body, status) {
  const detail = body && body.detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    // FastAPI validation errors: [{loc: [...], msg: "..."}]
    return detail.map(d => `${(d.loc || []).filter(x => x !== 'body').join(' ')}: ${d.msg}`).join('; ')
  }
  return `Request failed (${status})`
}

export async function api(path, { method = 'GET', json, form, raw = false } = {}) {
  const headers = {}
  if (session.token) headers.Authorization = `Bearer ${session.token}`
  let body
  if (json !== undefined) {
    headers['Content-Type'] = 'application/json'
    body = JSON.stringify(json)
  } else if (form) {
    body = form
  }
  const res = await fetch(`/api${path}`, { method, headers, body })
  if (res.status === 401 && session.token) {
    session.clear()
    window.location.assign('/login?expired=1')
    throw new ApiError(401, 'Your session has ended. Please log in again.')
  }
  if (raw) {
    if (!res.ok) throw new ApiError(res.status, `Request failed (${res.status})`)
    return res
  }
  const text = await res.text()
  const data = text ? JSON.parse(text) : null
  if (!res.ok) throw new ApiError(res.status, messageFrom(data, res.status))
  return data
}

// Documents need the login token, so they are fetched and opened as a blob URL.
export async function openDocument(id) {
  const win = window.open('', '_blank')
  try {
    const res = await api(`/documents/${id}/file`, { raw: true })
    const url = URL.createObjectURL(await res.blob())
    if (win) win.location.href = url
    else window.location.href = url
    setTimeout(() => URL.revokeObjectURL(url), 60_000)
  } catch (e) {
    if (win) win.close()
    alert(e.message)
  }
}
