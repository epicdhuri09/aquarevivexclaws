import { useEffect, useMemo, useState } from 'react'
import {
  Area, Bar, CartesianGrid, ComposedChart, Legend, Line, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts'
import { api, CLASS_COLORS, ha } from '../api.js'
import WithPlain from './PlainTooltip.jsx'

// MonthByMonth: open water + green growth per month (shown under Trends).
// Predictions (default export): the next 12 months of water + green growth.

const SEASONS = {
  all: { label: 'All months', months: null },
  pre: { label: 'Pre-monsoon (Mar–May)', months: [3, 4, 5] },
  monsoon: { label: 'Monsoon (Jun–Sep)', months: [6, 7, 8, 9] },
  post: { label: 'Post-monsoon (Oct–Feb)', months: [10, 11, 12, 1, 2] },
}
const WATER = CLASS_COLORS.water
const VEG = CLASS_COLORS.vegetation

function Segmented({ value, options, onChange }) {
  return (
    <div className="segmented">
      {Object.entries(options).map(([k, label]) => (
        <button key={k} className={value === k ? 'active' : ''} onClick={() => onChange(k)}>{label}</button>
      ))}
    </div>
  )
}

const avg = (xs) => (xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null)

export function MonthByMonth({ id }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [season, setSeason] = useState('all')
  const [from, setFrom] = useState(null)
  const [to, setTo] = useState(null)
  const [view, setView] = useState('chart')

  useEffect(() => {
    setData(null); setError(null)
    api.monthly(id).then((d) => {
      setData(d)
      setFrom(d.years[0]); setTo(d.years.at(-1))
    }, (e) => setError(e.message))
  }, [id])

  const rows = useMemo(() => {
    if (!data) return []
    const months = SEASONS[season].months
    return data.months.filter((m) => m.year >= (from ?? 0) && m.year <= (to ?? 9999)
      && (!months || months.includes(m.month_num)))
  }, [data, from, to, season])

  if (error) return <div className="banner danger">{error}</div>
  if (!data) return <div className="card"><p className="muted"><span className="spinner" />Loading monthly data…</p></div>

  const measured = rows.filter((r) => r.water_ha != null)
  const wAvg = avg(measured.map((r) => r.water_ha))
  const vAvg = avg(measured.map((r) => r.vegetation_ha))
  const wettest = measured.reduce((b, r) => (b == null || r.water_ha > b.water_ha ? r : b), null)
  const driest = measured.reduce((b, r) => (b == null || r.water_ha < b.water_ha ? r : b), null)

  return (
    <div className="card">
      <div className="row" style={{ alignItems: 'flex-start' }}>
        <div>
          <h2 style={{ marginBottom: 0 }}>Water and vegetation, month by month</h2>
          <p className="muted small" style={{ marginTop: '0.2rem' }}>
            Mean of the clear satellite images in each month, inside the lake outline ({ha(data.outline_ha)}).
            Hover a month for details.
          </p>
        </div>
        <span className="spacer" />
        <a className="btn secondary" href={api.monthlyCsv(id)} download>Download CSV</a>
      </div>

      <div className="filters">
        <label>From
          <select value={from ?? ''} onChange={(e) => { const y = +e.target.value; setFrom(y); if (to < y) setTo(y) }}>
            {data.years.map((y) => <option key={y} value={y}>{y}</option>)}
          </select>
        </label>
        <label>To
          <select value={to ?? ''} onChange={(e) => { const y = +e.target.value; setTo(y); if (from > y) setFrom(y) }}>
            {data.years.map((y) => <option key={y} value={y}>{y}</option>)}
          </select>
        </label>
        <label>Season
          <select value={season} onChange={(e) => setSeason(e.target.value)}>
            {Object.entries(SEASONS).map(([k, s]) => <option key={k} value={k}>{s.label}</option>)}
          </select>
        </label>
        <label>View<Segmented value={view} options={{ chart: 'Chart', table: 'Table' }} onChange={setView} /></label>
      </div>

      <div className="kpis" style={{ margin: '0.75rem 0' }}>
        <div className="kpi"><div className="label">Months with data</div><div className="value">{measured.length}</div>
          <div className="sub">{rows.length - measured.length} only cloudy</div></div>
        <div className="kpi"><div className="label">Average open water</div>
          <div className="value" style={{ color: WATER }}>{ha(wAvg)}</div><div className="sub">in the selected months</div></div>
        <div className="kpi"><div className="label">Average vegetation</div>
          <div className="value" style={{ color: VEG }}>{ha(vAvg)}</div><div className="sub">green growth inside outline</div></div>
        {wettest && <div className="kpi"><div className="label">Most / least water</div>
          <div className="value" style={{ fontSize: '1.05rem' }}>{wettest.label} / {driest.label}</div>
          <div className="sub">{ha(wettest.water_ha)} / {ha(driest.water_ha)}</div></div>}
      </div>

      {rows.length === 0 ? <p className="muted">No months match these filters.</p> : view === 'chart' ? (
        <ResponsiveContainer width="100%" height={360}>
          <ComposedChart data={rows} margin={{ top: 10, right: 20, left: 0, bottom: 0 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="#e3e9f0" />
            <XAxis dataKey="label" minTickGap={24} tick={{ fontSize: 11 }} />
            <YAxis unit=" ha" width={70} />
            <Tooltip formatter={(v, n) => [ha(v), n]}
                     content={(props) => <WithPlain {...props} text={(m) => m.water_ha == null
                       ? `No clear image this month (${m.cloudy_images} cloudy).`
                       : `${m.images} clear image${m.images > 1 ? 's' : ''}` + (m.cloudy_images ? `, ${m.cloudy_images} cloudy` : '') + ' this month.'} />} />
            <Legend />
            <Bar isAnimationActive={false} dataKey="water_ha" name="Open water" fill={WATER} radius={[3, 3, 0, 0]} />
            <Line isAnimationActive={false} type="monotone" dataKey="vegetation_ha" name="Vegetation (green growth)"
                  stroke={VEG} strokeWidth={2} dot={{ r: 2 }} connectNulls />
          </ComposedChart>
        </ResponsiveContainer>
      ) : (
        <div className="table-wrap" style={{ maxHeight: 420, overflowY: 'auto' }}>
          <table>
            <thead><tr><th>Month</th><th className="num">Open water</th><th className="num">Vegetation</th>
              <th className="num">Clear images</th><th className="num">Cloudy</th></tr></thead>
            <tbody>
              {[...rows].reverse().map((m) => (
                <tr key={m.month}>
                  <td>{m.label}</td>
                  <td className="num">{ha(m.water_ha)}</td>
                  <td className="num">{ha(m.vegetation_ha)}</td>
                  <td className="num">{m.images}</td><td className="num muted">{m.cloudy_images}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="muted small" style={{ marginBottom: 0 }}>{data.note} Vegetation can exceed the open-water area because it includes marsh and plants on a dry lakebed.</p>
    </div>
  )
}

export default function Predictions({ id }) {
  const [fc, setFc] = useState(null)

  useEffect(() => {
    setFc(null)
    api.forecast(id).then(setFc, (e) => setFc({ available: false, reason: e.message }))
  }, [id])

  if (!fc) return <div className="card"><p className="muted"><span className="spinner" />Building the predictions…</p></div>
  if (!fc.available) return <div className="card"><h2>Predictions for the next 12 months</h2><p className="muted">{fc.reason}</p></div>

  const chart = fc.points.map((p) => ({
    ...p,
    water_band: [p.water_low_ha, p.water_high_ha],
    veg_band: p.vegetation_low_ha != null ? [p.vegetation_low_ha, p.vegetation_high_ha] : null,
  }))
  const range = (b) => (Array.isArray(b) ? `${b[0].toFixed(1)}–${b[1].toFixed(1)} ha` : '—')

  return (
    <div className="card">
      <div className="row" style={{ alignItems: 'flex-start' }}>
        <div>
          <h2 style={{ marginBottom: 0 }}>Predictions for the next 12 months</h2>
          <p className="muted small" style={{ marginTop: '0.2rem' }}>
            Likely open water and vegetation after the last measured month ({fc.last_measured_month}).
            Shaded bands: the range the real value fell in 80% of the time on past years. Hover a month for details.
          </p>
        </div>
        <span className="spacer" />
        <a className="btn secondary" href={api.forecastCsv(id)} download>Download CSV</a>
      </div>
      <ResponsiveContainer width="100%" height={380}>
        <ComposedChart data={chart} margin={{ top: 10, right: 20, left: 0, bottom: 0 }}>
          <CartesianGrid strokeDasharray="3 3" stroke="#e3e9f0" />
          <XAxis dataKey="label" tick={{ fontSize: 11 }} />
          <YAxis unit=" ha" width={70} />
          <Tooltip formatter={(v, n) => [Array.isArray(v) ? range(v) : ha(v), n]}
                   content={(props) => <WithPlain {...props} text={(p) => `Open water likely ${ha(p.water_ha)} (${range(p.water_band)})`
                     + (p.vegetation_ha != null ? `; vegetation likely ${ha(p.vegetation_ha)} (${range(p.veg_band)}).` : '.')} />} />
          <Legend />
          <Area isAnimationActive={false} dataKey="veg_band" name="Vegetation range (80%)" stroke="none" fill={VEG} fillOpacity={0.12} />
          <Area isAnimationActive={false} dataKey="water_band" name="Open water range (80%)" stroke="none" fill={WATER} fillOpacity={0.15} />
          <Line isAnimationActive={false} type="monotone" dataKey="vegetation_ha" name="Vegetation (predicted)" stroke={VEG} strokeWidth={2} dot={{ r: 3 }} />
          <Line isAnimationActive={false} type="monotone" dataKey="water_ha" name="Open water (predicted)" stroke={WATER} strokeWidth={2} dot={{ r: 3 }} />
        </ComposedChart>
      </ResponsiveContainer>
      <div className="small" style={{ marginTop: '0.5rem' }}>
        {fc.next_dry_season_water_ha != null && (
          <div><strong>Next dry season (Mar–May):</strong> {ha(fc.next_dry_season_water_ha)} of open water predicted vs {ha(fc.past_dry_season_median_ha)} usual.</div>
        )}
        <div><strong>Recent trend:</strong> {fc.trend_ha_per_year >= 0 ? '+' : ''}{fc.trend_ha_per_year.toFixed(1)} ha of open water per year
          ({fc.trend_years[0]}–{fc.trend_years.at(-1)}).</div>
        <p className="muted" style={{ marginBottom: 0 }}>{fc.caveat}</p>
      </div>
    </div>
  )
}
