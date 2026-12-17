// Small chart components in plain HTML/SVG (no chart library: keeps the bundle small).
// Specs: bars <= 24px thick with a 4px rounded data end, square at the baseline; one hue per chart;
// hairline grid; value at the bar tip; a hover/focus tooltip; and a table view for every chart.
import { useState } from 'react'

export function ChartCard({ title, subtitle, table, children }) {
  const [asTable, setAsTable] = useState(false)
  return (
    <section className="card chart-card">
      <header className="card-head">
        <div>
          <h2>{title}</h2>
          {subtitle && <p className="muted small">{subtitle}</p>}
        </div>
        <button className="btn btn-ghost btn-sm" onClick={() => setAsTable(!asTable)} aria-pressed={asTable}>
          {asTable ? 'Chart' : 'Table'}
        </button>
      </header>
      {asTable ? (
        <table className="table table-compact">
          <thead><tr>{table.columns.map((c, i) => <th key={c} className={i ? 'num' : ''}>{c}</th>)}</tr></thead>
          <tbody>{table.rows.map((r, i) => <tr key={i}>{r.map((v, j) => <td key={j} className={j ? 'num' : ''}>{v}</td>)}</tr>)}</tbody>
        </table>
      ) : children}
    </section>
  )
}

// Ranked horizontal bars: [{label, value, tooltip}] (keep the given order)
export function BarList({ items, format = v => v }) {
  const [hover, setHover] = useState(null)
  const max = Math.max(...items.map(i => i.value), 1)
  if (!items.length) return <p className="muted small">No data yet.</p>
  return (
    <div className="barlist">
      {items.map((it, i) => (
        <div key={it.label} className="barlist-row" tabIndex={0}
             onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)}
             onFocus={() => setHover(i)} onBlur={() => setHover(null)}>
          <span className="barlist-label">{it.label}</span>
          <span className="barlist-track">
            <span className="barlist-bar" style={{ width: `${Math.max((it.value / max) * 100, 0.8)}%` }} />
            <span className="barlist-value">{format(it.value)}</span>
          </span>
          {hover === i && it.tooltip && <span className="tooltip" role="tooltip">{it.tooltip}</span>}
        </div>
      ))}
    </div>
  )
}

function niceMax(v) {
  if (v <= 0) return 1
  const p = 10 ** Math.floor(Math.log10(v))
  const steps = [1, 2, 2.5, 5, 10]
  return steps.map(s => s * p).find(s => s >= v) || 10 * p
}

// Columns over time: [{label, value, tooltip}]
export function Columns({ items, format = v => v, tick = v => v, height = 180 }) {
  const [hover, setHover] = useState(null)
  const W = 640, H = height, left = 44, bottom = 22, top = 10
  const max = niceMax(Math.max(...items.map(i => i.value), 0))
  const ticks = [0, max / 2, max]
  const band = (W - left) / Math.max(items.length, 1)
  const bw = Math.min(24, band * 0.6)
  const y = v => top + (H - top - bottom) * (1 - v / max)

  return (
    <div className="columns-wrap">
      <svg viewBox={`0 0 ${W} ${H}`} className="columns" role="img" aria-label="Column chart">
        {ticks.map(t => (
          <g key={t}>
            <line x1={left} x2={W} y1={y(t)} y2={y(t)} className={t === 0 ? 'axis' : 'grid'} />
            <text x={left - 6} y={y(t)} className="tick" textAnchor="end" dominantBaseline="middle">{tick(t)}</text>
          </g>
        ))}
        {items.map((it, i) => {
          const x = left + band * i + (band - bw) / 2
          const h = Math.max(y(0) - y(it.value), it.value > 0 ? 2 : 0)
          const r = Math.min(4, h)
          const yTop = y(0) - h
          return (
            <g key={it.label} onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)}>
              <rect x={left + band * i} y={top} width={band} height={H - top - bottom} fill="transparent" />
              {h > 0 && (
                <path className={`col ${hover === i ? 'col-hover' : ''}`}
                      d={`M${x},${y(0)} V${yTop + r} Q${x},${yTop} ${x + r},${yTop} H${x + bw - r} Q${x + bw},${yTop} ${x + bw},${yTop + r} V${y(0)} Z`} />
              )}
              {(i % Math.ceil(items.length / 6) === 0 || i === items.length - 1) && (
                <text x={x + bw / 2} y={H - 6} className="tick" textAnchor="middle">{it.label}</text>
              )}
            </g>
          )
        })}
      </svg>
      {hover !== null && (
        <div className="tooltip tooltip-col" style={{ left: `${((left + band * hover + band / 2) / W) * 100}%` }} role="tooltip">
          <strong>{items[hover].label}</strong><br />{items[hover].tooltip || format(items[hover].value)}
        </div>
      )}
    </div>
  )
}

export function StatTile({ label, value, note }) {
  return (
    <div className="stat">
      <div className="stat-label">{label}</div>
      <div className="stat-value">{value}</div>
      {note && <div className="stat-note">{note}</div>}
    </div>
  )
}
