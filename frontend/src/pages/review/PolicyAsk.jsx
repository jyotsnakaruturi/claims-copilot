import { useState } from 'react'
import { api } from '../../api'
import { Card, ErrorBox, Field } from '../../components'

export default function PolicyAsk() {
  const [question, setQuestion] = useState('')
  const [policyType, setPolicyType] = useState('comprehensive')
  const [answer, setAnswer] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function ask(e) {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      setAnswer(await api('/policy/ask', { method: 'POST', json: { question, policy_type: policyType } }))
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="narrow">
      <h1>Policy wording</h1>
      <p className="muted">Ask a question about the policy wording. Answers quote the clauses they are based on.</p>
      <Card>
        <form onSubmit={ask} className="stack">
          <div className="grid-3-1">
            <Field label="Question"><input required minLength={3} value={question} onChange={e => setQuestion(e.target.value)} placeholder="Are tyres covered if only the tyre is damaged?" /></Field>
            <Field label="Policy">
              <select value={policyType} onChange={e => setPolicyType(e.target.value)}>
                <option value="comprehensive">Package (comprehensive)</option>
                <option value="own_damage">Standalone own damage</option>
                <option value="third_party">Liability only</option>
              </select>
            </Field>
          </div>
          <div><button className="btn btn-primary" disabled={busy}>{busy ? 'Looking it up…' : 'Ask'}</button></div>
        </form>
        <ErrorBox error={error} />
      </Card>
      {answer && (
        <Card title="Answer" actions={answer.provider && <span className="muted small">{answer.provider}{answer.cached ? ' (cached)' : ''}</span>}>
          <p className="lead">{answer.answer}</p>
          <h3>Clauses searched</h3>
          <ul className="small">{answer.citations.map((c, i) => <li key={i}>Clause {c.clause}: {c.section} ({c.document}, page {c.page})</li>)}</ul>
        </Card>
      )}
    </div>
  )
}
