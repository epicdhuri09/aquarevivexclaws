import { useEffect, useState } from 'react'
import { api, statusOf } from '../api.js'
import { askChat } from '../mapState.js'

const LEVEL_COLOR = { low: '#15803d', moderate: '#b54708', high: '#dc6803', 'very high': '#b42318' }
const INDICATORS = [
  ['Turbidity', 'turbidity_ndti', 'NDTI', 'How murky the water is'],
  ['Suspended sediment', 'ssc_red_reflectance', 'red reflectance', 'Mud and silt in the water'],
  ['CDOM', 'cdom_green_blue', 'green / blue', 'Dissolved organic matter: brown or yellow water, often sewage or rotting plants'],
  ['Max chlorophyll-a', 'chl_ndci_max', 'NDCI, 90th pct', 'Algae; very high suggests an algal bloom'],
]
const fmtDate = (d) => new Date(d).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' })

// Live status of ANY waterbody (clicked on the map or named in the chat), measured from
// Sentinel-2 on request: open water vs its own seasonal normal, weeds, and CLaWS-style
// water-quality indicators.
export default function ExplorePanel({ pick, onResolved, onClose }) {
  const [st, setSt] = useState(null)
  const [err, setErr] = useState(null)
  const [force, setForce] = useState(0)

  useEffect(() => {
    let live = true
    setSt(null); setErr(null)
    if (!pick.osm) {
      api.exploreAt(pick.lat, pick.lon).then(
        (f) => live && onResolved({ osm: f.properties.osm, name: f.properties.name, lat: f.properties.lat, lon: f.properties.lon }),
        (e) => live && setErr(e.status === 404 ? 'No mapped waterbody within 600 m of this point. Click on or next to a lake.' : e.message))
    } else {
      api.exploreStatus(pick.osm, force > 0).then((s) => live && setSt(s), (e) => live && setErr(e.message))
    }
    return () => { live = false }
  }, [pick.osm, pick.lat, pick.lon, force])   // eslint-disable-line react-hooks/exhaustive-deps

  const s = st && statusOf(st.status)
  const q = st?.quality
  const where = st && [st.place?.locality, st.place?.taluk].filter(Boolean).filter((v, i, a) => a.indexOf(v) === i).join(', ')

  return (
    <div className="card explore-panel stack">
      <div className="row">
        <strong>{st?.name || pick.name || 'Waterbody'}</strong>
        <span className="spacer" />
        <button className="chat-x" onClick={onClose} aria-label="Close">×</button>
      </div>
      {err && <div className="banner warn small">{err}</div>}
      {!err && !st && (
        <p className="muted small" style={{ margin: 0 }}>
          <span className="spinner" />
          {pick.osm ? 'Measuring it live on Sentinel-2 images (this year and the same season in earlier years). Up to a minute the first time…'
            : 'Finding the waterbody here…'}
        </p>
      )}
      {st && (
        <>
          <div className="row small muted" style={{ gap: '0.5rem', flexWrap: 'wrap' }}>
            <span className="pill" style={{ background: s.color, color: '#fff' }}>{s.label}</span>
            {where && <span>{where}</span>}
            {st.inside_bbmp === false && <span className="pill outline">outside BBMP</span>}
            {st.inside_bbmp === true && <span className="pill outline">inside BBMP</span>}
          </div>
          {st.status === 'no_measurements' ? <p className="small" style={{ margin: 0 }}>{st.note}</p> : (
            <>
              <div className="kpis">
                <div className="kpi"><div className="label">Open water</div><div className="value">{st.open_water_ha} ha</div>
                  <div className="sub">{fmtDate(st.date)} · outline {st.area_ha} ha</div></div>
                <div className="kpi"><div className="label">Normal for season</div>
                  <div className="value">{st.expected_water_ha != null ? `${st.expected_water_ha} ha` : '—'}</div>
                  <div className="sub">{st.deficit_fraction != null ? `${Math.abs(Math.round(st.deficit_fraction * 100))}% ${st.deficit_fraction > 0 ? 'below' : 'above'}` : `${st.baseline.length} earlier year(s)`}</div></div>
                <div className="kpi"><div className="label">Plants / weeds</div><div className="value">{st.vegetation_ha ?? '—'} ha</div>
                  <div className="sub">{st.interpretation ? 'replacing open water' : 'inside the outline'}</div></div>
              </div>
              {q ? (
                <table className="small">
                  <thead><tr><th>Water quality</th><th>Level</th><th className="num">Index</th></tr></thead>
                  <tbody>
                    {INDICATORS.filter(([, k]) => q[k] != null).map(([name, k, idx, hint]) => (
                      <tr key={k} title={hint}>
                        <td>{name}</td>
                        <td><span style={{ color: LEVEL_COLOR[q.levels[name]], fontWeight: 600 }}>{q.levels[name]}</span></td>
                        <td className="num">{q[k].toFixed(3)} <span className="muted">{idx}</span></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : <p className="muted small" style={{ margin: 0 }}>Too little open water to judge water quality.</p>}
              <p className="muted small" style={{ margin: 0 }}>
                Normal = same season in {st.baseline.map((b) => new Date(b.date).getFullYear()).join(', ') || 'no earlier year'}.
                Water quality = relative satellite indices over {q?.pixels ?? 0} open-water pixels (like CLaWS), not lab values.
                {st.reliability !== 'normal' && ' Small lake: treat numbers as rough.'}
              </p>
            </>
          )}
          <div className="row" style={{ gap: '0.5rem', flexWrap: 'wrap' }}>
            <button className="btn small" onClick={() => askChat('How is this lake?')}>Ask the chatbot</button>
            <button className="btn small secondary" onClick={() => setForce((n) => n + 1)}
                    title={`Measured ${st.measured_at || ''}`}>Re-measure</button>
          </div>
        </>
      )}
    </div>
  )
}
