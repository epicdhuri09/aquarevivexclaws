import { CLASS_COLORS, CLASS_LABELS, frac, ha, pct } from '../api.js'
import { useRender } from '../renderQueue.js'
import LakesMap from './LakesMap.jsx'
import { describeSpot, satelliteImageText, suggestions, vegetationSentence, waterSentence, whatHappened } from '../plain.js'
import RegionHover from './RegionHover.jsx'

export default function Overview({ id, a, imagery, geo }) {
  const an = a.anomaly || {}
  const cp = a.change_point || {}
  const pr = a.priority
  const lc = a.segmentation?.land_cover
  // show the image the headline number was measured on, else the newest clear one
  const usable = (imagery?.years || []).filter((y) => !y.missing)
  const latestPick = usable.flatMap((y) => [y, ...(y.other_dates || [])]).find((d) => d.date === an.date && d.source === an.source) || usable.at(-1)
  const img = useRender(id, latestPick?.item_id)
  const deficit = an.deficit_fraction
  // added: plain-English facts from the same numbers
  const plainFacts = {
    status: an.change_type, open_water_ha: an.observed_water_ha, expected_water_ha: an.expected_water_ha,
    vegetation_ha: an.vegetation_ha, expected_vegetation_ha: an.expected_vegetation_ha,
    outline_ha: a.segmentation?.lake?.outline_ha, interpretation: an.interpretation,
  }
  const facts = [whatHappened(plainFacts), waterSentence(plainFacts), vegetationSentence(plainFacts)].filter(Boolean)
  const tips = suggestions(plainFacts, lc?.class_percentages?.built_up)

  return (
    <div className="stack">
      <div className="kpis">
        <Kpi label="Open water" value={ha(an.observed_water_ha)} sub={an.date ? `on ${an.date}` : an.note}
             hint="Open water seen on the newest clear image. 1 ha ≈ 1.4 football pitches." />
        <Kpi label="Normal for this season" value={ha(an.expected_water_ha)} sub={an.years_in_normal ? `median of ${an.years_in_normal} other years` : ''}
             hint="What this lake usually holds in these months." />
        <Kpi label="Shortfall" value={deficit == null ? '—' : frac(deficit, 0)}
             sub={deficit == null ? '' : deficit > 0 ? 'below normal' : 'above normal'}
             color={deficit > 0.15 ? '#b42318' : undefined}
             hint="How much less water than usual. 15%+ = below normal." />
        <Kpi label="Outline area" value={ha(a.segmentation?.lake?.outline_ha ?? null, 0)} sub="OpenStreetMap"
             hint="Full lake area: the most water it could hold." />
        <Kpi label="Change point" value={cp.change_point_year ?? 'None'} sub="pre-monsoon level shift"
             hint="Year the dry-season water level shifted for good." />
        <Kpi label="Priority" value={pr ? `#${pr.rank}` : '—'} sub={pr ? `score ${pr.priority_score} of ${a.lakes_ranked} ${pr.basis === 'land' ? 'small lakes (by land)' : 'lakes'}` : 'not ranked'}
             hint="#1 needs attention first. Based on shortfall, how long, and size." />
      </div>

      <div className="card stack" style={{ gap: '0.5rem' }}>
        <h3 style={{ margin: 0 }}>What the satellite shows</h3>
        {cp.narrative && <p style={{ margin: 0 }}>{cp.narrative}</p>}
        {an.interpretation && <p style={{ margin: 0 }}><strong>Plants over water:</strong> {an.interpretation.split(': ').slice(1).join(': ')}</p>}
        {an.note && <p className="muted small" style={{ margin: 0 }}>{an.note}</p>}
        {/* added: plain-English summary and precautions */}
        {facts.length > 0 && (
          <div>
            <strong>In simple words</strong>
            <ul style={{ margin: '0.25rem 0 0', paddingLeft: '1.2rem' }}>
              {facts.map((t) => <li key={t}>{t}</li>)}
            </ul>
          </div>
        )}
        {tips.length > 0 && (
          <div>
            <strong data-hint="Suggestions from the satellite data, not confirmed causes.">What could help this lake</strong>
            <ul style={{ margin: '0.25rem 0 0', paddingLeft: '1.2rem' }}>
              {tips.map((t) => <li key={t}>{t}</li>)}
            </ul>
          </div>
        )}
      </div>

      <div className="grid grid-3">
        <figure className="card">
          <h3>Image behind the latest number</h3>
          {!latestPick ? <div className="loading-box">No clear image of this lake yet.</div>
            : img.error ? <div className="banner danger">{img.error}</div>
            : !img.data ? <div className="loading-box"><span><span className="spinner" />Fetching {latestPick.date} from Sentinel-2…</span></div>
            : <RegionHover lakeId={id} itemId={latestPick.item_id} title={satelliteImageText('overlay', img.data)} describe={describeSpot}><img className="sat wide" src={img.data.images.overlay} alt="Latest satellite image with measured water" /></RegionHover>}
          {img.data && (
            <figcaption>
              {img.data.date} · {img.data.satellite} · {img.data.pixel_m} m pixels.
              Yellow = lake outline, cyan = measured open water ({ha(img.data.open_water_ha)}).
            </figcaption>
          )}
        </figure>

        <div className="card">
          <h3>Land cover around the lake</h3>
          {lc ? (
            <>
              {Object.entries(lc.class_percentages).map(([k, v]) => (
                <div key={k} className="small" style={{ marginBottom: 8 }} data-hint={`${CLASS_LABELS[k]}: about ${Math.round(v)} of every 100 pixels in the box around the lake (${LAND_PLAIN[k]}).`}>
                  <div className="row" style={{ gap: 6 }}>
                    <span className="swatch" style={{ background: CLASS_COLORS[k] }} />{CLASS_LABELS[k]}
                    <span className="spacer" /><span className="mono">{pct(v)}</span>
                  </div>
                  <div className="bar"><span style={{ width: `${v}%`, background: CLASS_COLORS[k] }} /></div>
                </div>
              ))}
              <p className="muted small" style={{ marginBottom: 0 }}>
                From the U-Net land-cover model on the {lc.scene_date} scene ({lc.pixels.toLocaleString()} pixels in the box
                around the lake). About 86% accurate against WorldCover; weakest for water precision and bare land.
              </p>
            </>
          ) : <p className="muted small">No land-cover prediction near this date.</p>}
        </div>

        <div className="card">
          <h3>Location</h3>
          <LakesMap data={geo} focusId={id} height={300} />
        </div>
      </div>
    </div>
  )
}

// added: what each land-cover class means, for hover text
const LAND_PLAIN = {
  water: 'open water',
  vegetation: 'trees, grass, crops, weeds or marsh',
  bare_land: 'exposed soil, dry lake bed or cleared land',
  built_up: 'buildings, roads and paved ground',
}

function Kpi({ label, value, sub, color, hint }) {
  return (
    <div className="kpi" data-hint={hint}>
      <div className="label">{label}</div>
      <div className="value" style={{ color }}>{value}</div>
      {sub && <div className="sub">{sub}</div>}
    </div>
  )
}
