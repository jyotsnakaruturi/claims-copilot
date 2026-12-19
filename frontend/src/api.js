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

function sessionEnded() {
  session.clear()
  window.location.assign('/login?expired=1')
  throw new ApiError(401, 'Your session has ended. Please log in again.')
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
  if (res.status === 401 && session.token) sessionEnded()
  if (raw) {
    if (!res.ok) throw new ApiError(res.status, `Request failed (${res.status})`)
    return res
  }
  const text = await res.text()
  const data = text ? JSON.parse(text) : null
  if (!res.ok) throw new ApiError(res.status, messageFrom(data, res.status))
  return data
}

// Sends a form with files and reports the progress (0-100) while the files are on their way.
// fetch cannot do that, XMLHttpRequest can.
export function upload(path, form, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', `/api${path}`)
    if (session.token) xhr.setRequestHeader('Authorization', `Bearer ${session.token}`)
    xhr.upload.onprogress = e => { if (e.lengthComputable) onProgress(Math.round((e.loaded / e.total) * 100)) }
    xhr.upload.onload = () => onProgress(100)
    xhr.onerror = () => reject(new ApiError(0, 'The connection was lost. Please try again: your claim will not be created twice.'))
    xhr.onload = () => {
      try {
        if (xhr.status === 401) sessionEnded()
        let data = null
        try { data = JSON.parse(xhr.responseText) } catch { /* not JSON, e.g. an error page of the web server */ }
        if (xhr.status >= 400) throw new ApiError(xhr.status, messageFrom(data, xhr.status))
        resolve(data)
      } catch (e) { reject(e) }
    }
    xhr.send(form)
  })
}

export async function download(path, fileName) {
  const res = await api(path, { raw: true })
  const url = URL.createObjectURL(await res.blob())
  const a = Object.assign(document.createElement('a'), { href: url, download: fileName })
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 10_000)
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
