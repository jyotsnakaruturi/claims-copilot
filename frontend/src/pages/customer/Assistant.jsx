import { useEffect, useRef, useState } from 'react'
import { api } from '../../api'
import { ErrorBox } from '../../components'

const SUGGESTIONS = [
  'What is the status of my claims?',
  'Which documents do I still need to upload?',
  'Is engine damage from a flooded road covered?',
  'What is my deductible?',
]

export default function Assistant() {
  const [messages, setMessages] = useState([])
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const end = useRef(null)
  useEffect(() => { end.current?.scrollIntoView({ behavior: 'smooth' }) }, [messages, busy])

  async function send(message) {
    if (!message.trim() || busy) return
    const history = messages.map(m => ({ role: m.role, content: m.content }))
    setMessages(m => [...m, { role: 'user', content: message }])
    setText('')
    setBusy(true)
    setError('')
    try {
      const r = await api('/chat', { method: 'POST', json: { message, history } })
      setMessages(m => [...m, { role: 'assistant', content: r.answer, citations: r.citations }])
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="narrow">
      <h1>Ask the assistant</h1>
      <p className="muted">Questions about your claims and what your policy covers. The assistant can only see your own account, and it cannot approve or change anything.</p>
      <div className="chat">
        <div className="chat-log" aria-live="polite">
          {messages.length === 0 && (
            <div className="chip-row">
              {SUGGESTIONS.map(s => <button key={s} className="chip" onClick={() => send(s)}>{s}</button>)}
            </div>
          )}
          {messages.map((m, i) => (
            <div key={i} className={`bubble ${m.role}`}>
              <div className="bubble-text">{m.content}</div>
              {m.citations?.length > 0 && (
                <details className="sources"><summary>Policy clauses used</summary>
                  <ul>{m.citations.map((c, j) => <li key={j}>Clause {c.clause}: {c.section} ({c.document}, page {c.page})</li>)}</ul>
                </details>
              )}
            </div>
          ))}
          {busy && <div className="bubble assistant typing">Thinking…</div>}
          <div ref={end} />
        </div>
        <ErrorBox error={error} />
        <form className="chat-input" onSubmit={e => { e.preventDefault(); send(text) }}>
          <input value={text} onChange={e => setText(e.target.value)} placeholder="Type your question" maxLength={2000} aria-label="Your question" />
          <button className="btn btn-primary" disabled={busy || !text.trim()}>Send</button>
        </form>
      </div>
    </div>
  )
}
