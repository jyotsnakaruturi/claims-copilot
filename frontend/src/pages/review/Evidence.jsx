// What was read from each document, with proof: page and place, the line it came from, the reader's confidence,
// and the original reading when a reviewer corrected it.
import { useEffect, useRef, useState } from 'react'
import { api, openDocument } from '../../api'
import { Badge, ErrorBox, Field, Loading } from '../../components'
import { DOC_LABELS, SCAN_LABELS, dateTime, fileSize, inr, nice } from '../../format'

const EDITABLE = {
  repair_invoice: ['invoice_number', 'invoice_date', 'total', 'vehicle_reg_no', 'policy_number'],
  repair_estimate: ['estimate_number', 'estimate_date', 'total', 'vehicle_reg_no'],
  accident_report: ['accident_date', 'vehicle_reg_no', 'policy_number', 'fir_number'],
}
const INTERNAL = ['line_items', 'document_type', 'read_by', 'extracted_by', 'error', 'corrected_by']
const MONEY = ['total', 'subtotal', 'gst']
const show = (k, v) => (v === null || v === undefined || v === '' ? '—' : typeof v === 'boolean' ? (v ? 'Yes' : 'No') : MONEY.includes(k) ? inr(v) : String(v))
const percent = c => `${Math.round(c * 100)}%`

// The page as a picture with a frame around the place where the value was read
function Source({ docId, field, meta, onClose }) {
  const [image, setImage] = useState(null)
  const frame = useRef(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let url
    let gone = false
    setImage(null)
    api(`/documents/${docId}/pages/${meta.page}`, { raw: true })
      .then(r => r.blob())
      .then(b => { if (!gone) { url = URL.createObjectURL(b); setImage(url) } })
      .catch(e => setError(e.message))
    return () => { gone = true; if (url) URL.revokeObjectURL(url) }
  }, [docId, meta.page])

  const [left, top, right, bottom] = meta.box || []
  return (
    <div className="source">
      <div className="doc-head">
        <div className="small">
          <strong>{nice(field)}</strong>: page {meta.page}, read with {percent(meta.confidence)} confidence
          {meta.source_text && <div className="muted">From the line: “{meta.source_text}”</div>}
        </div>
        <button className="btn btn-link" onClick={onClose}>Close</button>
      </div>
      <ErrorBox error={error} />
      {!image && !error && <Loading label="Loading the page…" />}
      {image && (
        <div className="source-page">
          <div className="source-sheet">{/* as high as the whole page: the frame is placed in percent of it */}
            <img src={image} alt={`Page ${meta.page} with ${nice(field)} marked`} onLoad={() => frame.current?.scrollIntoView({ block: 'nearest' })} />
            {meta.box && (
              <span className="source-box" ref={frame}
                    style={{ left: `calc(${left * 100}% - 4px)`, top: `calc(${top * 100}% - 4px)`,
                             width: `calc(${(right - left) * 100}% + 8px)`, height: `calc(${(bottom - top) * 100}% + 8px)` }} />
            )}
          </div>
        </div>
      )}
    </div>
  )
}

export function DocumentFields({ doc, corrections, minConfidence, canEdit, onSaved }) {
  const [editing, setEditing] = useState(false)
  const [values, setValues] = useState({})
  const [reason, setReason] = useState('')
  const [error, setError] = useState('')
  const [source, setSource] = useState(null)
  const fields = doc.fields || {}
  const meta = doc.field_meta || {}
  const low = doc.low_confidence || []
  const mine = corrections.filter(c => c.document_id === doc.id)
  const usual = EDITABLE[doc.doc_type]
  const editable = usual ? [...new Set([...usual, ...low, ...(doc.missing_fields || [])])].filter(k => !INTERNAL.includes(k)) : []

  function startEditing() {
    setValues(Object.fromEntries(editable.map(k => [k, String(fields[k] ?? '')])))
    setReason('')
    setError('')
    setEditing(true)
  }

  async function save() {
    setError('')
    const changed = Object.fromEntries(Object.entries(values).filter(([k, v]) => String(fields[k] ?? '') !== v))
    if (Object.keys(changed).length === 0) { setEditing(false); return }
    try {
      await api(`/documents/${doc.id}/fields`, { method: 'PATCH', json: { fields: changed, reason } })
      setEditing(false)
      onSaved()
    } catch (e) { setError(e.message) }
  }

  const shown = Object.entries(fields).filter(([k, v]) => !INTERNAL.includes(k) && typeof v !== 'object')
  return (
    <div className="doc-block">
      <div className="doc-head">
        <div>
          <strong>{DOC_LABELS[doc.doc_type] || doc.doc_type}</strong> {doc.version > 1 && <span className="small">version {doc.version} </span>}
          <span className="muted small">{doc.file_name}</span>
          <div className="small muted">
            {fields.read_by ? `Read by ${{ ocr: 'OCR (scanned)', reviewer: 'a reviewer' }[fields.read_by] || 'PDF text'}` : doc.fields ? 'Values loaded with the claim' : 'Not read'}
            {doc.confidence != null && ` · average confidence ${percent(doc.confidence)}`}
            {fields.corrected_by && ` · corrected by ${fields.corrected_by}`}
            {` · ${fileSize(doc.size_bytes)} · ${SCAN_LABELS[doc.scan_status] || 'not scanned'}`}
          </div>
        </div>
        <div className="row-gap">
          <button className="btn btn-link" onClick={() => openDocument(doc.id)}>Open file</button>
          {canEdit && editable.length > 0 && !editing && (
            <button className="btn btn-link" onClick={startEditing}>{doc.fields ? 'Correct fields' : 'Type in the values'}</button>
          )}
        </div>
      </div>
      {fields.error && <div className="alert alert-warning small">{fields.error}</div>}
      {doc.missing_fields?.length > 0 && <div className="small warn-text">Could not read: {doc.missing_fields.map(nice).join(', ')}</div>}
      {low.length > 0 && (
        <div className="alert alert-warning small">
          Read with less than {percent(minConfidence)} confidence, please compare with the document: {low.map(nice).join(', ')}
        </div>
      )}
      {editing ? (
        <div className="stack">
          <div className="grid-3">
            {editable.map(k => (
              <Field key={k} label={nice(k)}><input value={values[k]} onChange={e => setValues({ ...values, [k]: e.target.value })} /></Field>
            ))}
          </div>
          <Field label="Why is it corrected?" hint="The value that was read first is kept next to your correction.">
            <input value={reason} maxLength={500} onChange={e => setReason(e.target.value)} />
          </Field>
          <ErrorBox error={error} />
          <div className="row-gap"><button className="btn btn-primary" onClick={save}>Save correction</button><button className="btn btn-ghost" onClick={() => setEditing(false)}>Cancel</button></div>
        </div>
      ) : shown.length > 0 && (
        <dl className="field-grid">
          {shown.map(([k, v]) => {
            const corrected = mine.some(c => c.field === k)
            return (
              <div key={k} className={low.includes(k) ? 'uncertain' : ''}>
                <dt>{nice(k)}</dt>
                <dd>
                  {show(k, v)}
                  {corrected && <span className="block muted small">read as: <s>{show(k, doc.original_fields?.[k])}</s></span>}
                  {meta[k] && (
                    <button className="btn btn-link small block" aria-label={`Show where ${nice(k)} was read`}
                            onClick={() => setSource(source === k ? null : k)}>
                      {low.includes(k) ? '! ' : ''}{percent(meta[k].confidence)} · page {meta[k].page}
                    </button>
                  )}
                </dd>
              </div>
            )
          })}
        </dl>
      )}
      {source && meta[source] && <Source docId={doc.id} field={source} meta={meta[source]} onClose={() => setSource(null)} />}
      {mine.length > 0 && (
        <details className="more"><summary>Corrections ({mine.length})</summary>
          <ul className="small">
            {mine.map((c, i) => (
              <li key={i}>{nice(c.field)}: {show(c.field, c.previous_value)} → <strong>{show(c.field, c.new_value)}</strong>,
                by {c.corrected_by}, {dateTime(c.created_at)}{c.reason && `. ${c.reason}`}</li>
            ))}
          </ul>
        </details>
      )}
      {fields.line_items?.length > 0 && !editing && (
        <details className="more"><summary>{fields.line_items.length} line items</summary>
          <table className="table table-compact"><tbody>
            {fields.line_items.map((li, i) => <tr key={i}><td>{li.description}</td><td className="muted">{li.type}</td><td className="num">{inr(li.amount)}</td></tr>)}
          </tbody></table>
        </details>
      )}
    </div>
  )
}

export function EarlierVersions({ documents }) {
  if (!documents.length) return null
  return (
    <details className="more"><summary>Earlier document versions ({documents.length})</summary>
      <ul className="doc-list">
        {documents.map(d => (
          <li key={d.id}>
            <span>{DOC_LABELS[d.doc_type] || d.doc_type} <Badge>version {d.version}, replaced</Badge> <span className="muted small">{d.file_name}, {dateTime(d.uploaded_at)}</span></span>
            <button className="btn btn-link" onClick={() => openDocument(d.id)}>Open file</button>
          </li>
        ))}
      </ul>
    </details>
  )
}
