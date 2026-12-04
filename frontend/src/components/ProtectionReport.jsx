import { useEffect, useState } from 'react'
import { api, ha, statusOf } from '../api.js'

// Data-validation + "how to protect this lake" report, built from the forecast,
// the change events, the land around the lake and independent datasets.

const PRIO = {
  high: { label: 'High', color: '#b42318', bg: '#fef3f2' },
  medium: { label: 'Medium', color: '#b54708', bg: '#fffaeb' },
  low: { label: 'Low', color: '#15803d', bg: '#f0fdf4' },
}

export default function ProtectionReport({ id }) {
  const [r, setR] = useState(null)
  const [error, setError] = useState(null)
  const [only, setOnly] = useState('all')

  useEffect(() => {
    setR(null); setError(null)
    api.protection(id).then(setR, (e) => setError(e.message))
  }, [id])

  if (error) return <div className="banner danger">{error}</div>
  if (!r) return <p className="muted"><span className="spinner" />Building the report (checks forecast, change events and land around the lake)…</p>

  const st = r.status
  const tips = r.suggestions.filter((t) => only === 'all' || t.priority === only)

  return (
    <div className="stack">
      <div className="card">
        <div className="row" style={{ alignItems: 'flex-start' }}>
          <div>
            <h2 style={{ marginBottom: 0 }}>Protection report</h2>
            <p className="muted small" style={{ marginTop: '0.2rem' }}>
              For the lake's custodian agency. Generated {r.generated} · next review due <strong>{r.next_review}</strong> (every 15 days).
            </p>
          </div>
          <span className="spacer" />
          <a className="btn" href={api.protectionPdf(id)} download>Download PDF report</a>
        </div>
        <div className="kpis">
          <div className="kpi"><div className="label">Latest image</div><div className="value" style={{ fontSize: '1.1rem' }}>{st.date || '—'}</div></div>
          <div className="kpi"><div className="label">Open water</div><div className="value">{ha(st.open_water_ha)}</div>
            <div className="sub">normal {ha(st.expected_water_ha)}</div></div>
          <div className="kpi"><div className="label">Green growth</div><div className="value">{ha(st.vegetation_ha)}</div></div>
          <div className="kpi"><div className="label">Status</div>
            <div className="value" style={{ fontSize: '1.05rem', color: statusOf(st.status).color }}>{statusOf(st.status).label}</div></div>
        </div>
      </div>

      <div className="card">
        <div className="row">
          <h2 style={{ margin: 0 }}>Suggested actions</h2>
          <span className="spacer" />
          <select value={only} onChange={(e) => setOnly(e.target.value)} aria-label="Filter by priority">
            <option value="all">All priorities ({r.suggestions.length})</option>
            {Object.entries(PRIO).map(([k, p]) => (
              <option key={k} value={k}>{p.label} ({r.suggestions.filter((t) => t.priority === k).length})</option>
            ))}
          </select>
        </div>
        <div className="stack" style={{ gap: '0.6rem', marginTop: '0.75rem' }}>
          {tips.map((t, i) => (
            <div key={i} className="advice" style={{ borderLeftColor: PRIO[t.priority].color, background: PRIO[t.priority].bg }}>
              <div className="row" style={{ gap: '0.5rem' }}>
                <span className="pill" style={{ background: PRIO[t.priority].color, color: '#fff' }}>{PRIO[t.priority].label}</span>
                <strong>{t.title}</strong>
              </div>
              <div style={{ marginTop: '0.35rem' }}>{t.action}</div>
              <div className="muted small" style={{ marginTop: '0.25rem' }}>Why: {t.evidence}</div>
            </div>
          ))}
          {tips.length === 0 && <p className="muted">None at this priority.</p>}
        </div>
        <p className="muted small" style={{ marginBottom: 0 }}>
          Rules use the forecast, the seasonal normal, change events the rain cannot explain, and built-up land in the 75 m buffer.
          Confirm on the ground before acting.
        </p>
      </div>

    </div>
  )
}
