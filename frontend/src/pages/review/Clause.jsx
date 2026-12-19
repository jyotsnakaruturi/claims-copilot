// A policy clause with everything needed to find it again: document, version, clause number and page.
export function Clause({ c }) {
  return (
    <blockquote className="clause">
      <strong>Clause {c.clause}</strong> <span className="muted small">{c.title || c.document}{c.version && `, version ${c.version}`}, page {c.page}</span>
      {c.text && <div className="small">{c.text}</div>}
    </blockquote>
  )
}
