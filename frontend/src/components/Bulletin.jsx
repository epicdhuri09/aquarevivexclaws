import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, ha } from '../api.js'
import StatusPill from './StatusPill.jsx'

// "What changed in the last 15 days" for every lake, with a PDF/CSV to send to the authorities.

const WINDOWS = [7, 15, 30, 90]

export default function Bulletin() {
  const [days, setDays] = useState(15)
  const [b, setB] = useState(null)
  const [only, setOnly] = useState('flagged')
  const [error, setError] = useState(null)

  useEffect(() => {
    setB(null); setError(null)
    api.bulletin(days).then(setB, (e) => setError(e.message))
  }, [days])

  const items = (b?.items || []).filter((i) => only === 'all' || i.significant
    || ['persistent_degradation', 'below_seasonal_normal'].includes(i.status))

  return (
    <div className="card">
      <div className="row" style={{ alignItems: 'flex-start' }}>
        <div>
          <h2 style={{ marginBottom: 0 }}>Live change report</h2>
          <p className="muted small" style={{ marginTop: '0.2rem' }}>
            {b ? <>Period {b.start} to {b.end} · {b.lakes_measured} lakes with a clear image · <strong>{b.lakes_flagged} flagged</strong> · next report {b.next_bulletin}</> : 'Loading…'}
          </p>
        </div>
        <span className="spacer" />
        <label className="small muted">Period{' '}
          <select value={days} onChange={(e) => setDays(+e.target.value)}>
            {WINDOWS.map((d) => <option key={d} value={d}>Last {d} days</option>)}
          </select>
        </label>
        <select value={only} onChange={(e) => setOnly(e.target.value)} aria-label="Which lakes">
          <option value="flagged">Flagged lakes</option>
          <option value="all">All lakes</option>
        </select>
        <a className="btn" href={api.bulletinPdf(days)} download>PDF for authorities</a>
        <a className="btn secondary" href={api.bulletinCsv(days)} download>CSV</a>
      </div>
      {error && <div className="banner danger">{error}</div>}
      {b?.window_moved_to_newest_image && (
        <p className="muted small">No clear image in the last {days} days (cloud), so the period ends on the newest clear image.</p>
      )}
      {b && (
        <div className="table-wrap" style={{ maxHeight: 420, overflowY: 'auto' }}>
          <table>
            <thead><tr><th>Lake</th><th>Image</th><th className="num">Open water</th><th className="num">Change</th><th className="num">Normal</th><th>Status</th></tr></thead>
            <tbody>
              {items.map((i) => (
                <tr key={i.lake_id} title={i.previous_date ? `Compared with the image of ${i.previous_date} (${ha(i.previous_water_ha)})` : undefined}>
                  <td>{i.waterbody_id ? <Link to={`/lake/${i.waterbody_id}?tab=report`}><strong>{i.name}</strong></Link> : i.name}
                    {i.significant && <span className="pill" style={{ marginLeft: 6, background: '#b42318', color: '#fff' }}>big change</span>}</td>
                  <td className="small">{i.date}</td>
                  <td className="num">{ha(i.water_ha)}</td>
                  <td className="num" style={{ color: i.change_ha == null ? undefined : i.change_ha < 0 ? '#b42318' : '#0b6bcb' }}>
                    {i.change_ha == null ? '—' : `${i.change_ha > 0 ? '+' : ''}${i.change_ha.toFixed(1)} ha`}</td>
                  <td className="num muted">{ha(i.normal_ha)}</td>
                  <td><StatusPill status={i.status} /></td>
                </tr>
              ))}
              {items.length === 0 && <tr><td colSpan={6} className="muted">No lake flagged in this period.</td></tr>}
            </tbody>
          </table>
        </div>
      )}
      {b && <p className="muted small" style={{ marginBottom: 0 }}>{b.rule} The live updater saves this report every 15 days.</p>}
    </div>
  )
}
