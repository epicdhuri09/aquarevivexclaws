// Plain-English wording of the lake numbers, for hover labels and "in simple words" notes.
// Everything here only re-phrases values the API already returned; nothing is invented.

const r0 = (v) => Math.round(Number(v))
const pctOf = (part, whole) => (whole > 0 ? Math.min(100, Math.round((100 * part) / whole)) : null)
const SMALL_HA = 5   // below this, percentages are noise

export const STATUS_PLAIN = {
  persistent_degradation: 'Much less water than usual, for several images in a row.',
  below_seasonal_normal: 'Less water than usual for this time of year.',
  normal_for_season: 'About as much water as usual for this time of year.',
  above_seasonal_normal: 'More water than usual for this time of year.',
  normal_too_small: 'Usually holds very little open water now, so not judged.',
  insufficient_history: 'Too few past images to know what is normal.',
  stale_data: 'No recent clear image.',
  no_measurements: 'Not measured yet.',
  not_measured: 'Under 5 ha, not measured.',
}
export const plainStatus = (s) => STATUS_PLAIN[s] || ''

// "25 ha (8% of the lake); usually 115 ha, so 78% less than usual."
export function waterSentence(p) {
  if (p.open_water_ha == null) return null
  const share = pctOf(p.open_water_ha, p.outline_ha)
  let s = `${r0(p.open_water_ha)} ha of open water${share != null ? ` (${share}% of the lake)` : ''}`
  const exp = p.expected_water_ha
  if (exp != null && exp >= SMALL_HA) {
    const d = (p.open_water_ha - exp) / exp
    s += `; usually ${r0(exp)} ha, so ` +
      (Math.abs(d) < 0.15 ? 'about normal' : `${Math.round(Math.abs(d) * 100)}% ${d < 0 ? 'less' : 'more'} than usual`)
  }
  return s + '.'
}

// "323 ha of plants or weeds (all of the lake); usually 233 ha, so more than usual."
export function vegetationSentence(p) {
  if (p.vegetation_ha == null) return null
  const share = pctOf(p.vegetation_ha, p.outline_ha)
  let s = `${r0(p.vegetation_ha)} ha of plants or weeds` +
    (share != null ? ` (${share >= 100 ? 'all' : `${share}%`} of the lake)` : '')
  const exp = p.expected_vegetation_ha
  if (exp != null) {
    const diff = p.vegetation_ha - exp
    s += `; usually ${r0(exp)} ha, so ` +
      (Math.abs(diff) < 0.05 * Math.max(p.outline_ha || 0, 1) ? 'about normal' : diff > 0 ? 'more than usual' : 'less than usual')
  }
  return s + '.'
}

export function whatHappened(p) {
  if (p.interpretation) return 'Weeds or marsh are taking the place of open water.'
  if (p.status === 'persistent_degradation' || p.status === 'below_seasonal_normal') {
    return 'Water has dropped without plants replacing it: likely drained, dried up or diverted.'
  }
  if (p.status === 'above_seasonal_normal') return 'Fuller than usual (good rain, or water being held back).'
  if (p.status === 'normal_for_season') return 'Nothing unusual for the season.'
  return ''
}

// Practical precautions, chosen from what the data shows. Suggestions, not confirmed causes.
export function suggestions(p, builtUpPct) {
  const out = []
  const low = p.status === 'persistent_degradation' || p.status === 'below_seasonal_normal'
  if (p.interpretation) {
    out.push('Clear floating weeds (e.g. water hyacinth) early.')
    out.push('Stop untreated sewage entering the lake; it feeds the weeds.')
  }
  if (low) {
    out.push('Check inlet channels and storm drains are not blocked or diverted.')
    out.push('Report draining, breached bunds or works to the lake authority (BBMP / BDA / LDA).')
    if (!p.interpretation) out.push('Desilt the lake bed so it holds more water.')
  }
  if (builtUpPct != null && builtUpPct > 40) out.push(`About ${Math.round(builtUpPct)}% of the area around is built-up: keep the shore buffer free of construction and dumping.`)
  if (p.status === 'normal_too_small') out.push('Make sure the dry lake bed is not filled in, built on or used for dumping.')
  if (!out.length) {
    out.push('Keep inlet channels clean and stop dumping along the shore.')
    out.push('Keep watching for sudden drops.')
  }
  return out
}

// Extra lines under the original map tooltip (HTML string for Leaflet).
export function lakeHoverExtraHtml(p) {
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]))
  const lines = []
  const ps = plainStatus(p.status)
  if (ps) lines.push(`<div class="tip-muted">${esc(ps)}</div>`)
  const w = waterSentence(p)
  if (w) lines.push(`<div><strong>Water:</strong> ${esc(w)}</div>`)
  const v = vegetationSentence(p)
  if (v) lines.push(`<div><strong>Plants:</strong> ${esc(v)}</div>`)
  const wh = whatHappened(p)
  if (wh && p.status !== 'normal_for_season') lines.push(`<div><strong>Why:</strong> ${esc(wh)}</div>`)
  return lines.length ? `<div class="tip-extra">${lines.join('')}</div>` : ''
}

// Plain-English line for one point of the Trends "every measured date" chart.
export function pointSentence(pt, outline) {
  if (pt.open_water_ha == null) return 'Too cloudy: not measured.'
  const share = pctOf(pt.open_water_ha, outline)
  let s = `${r0(pt.open_water_ha)} ha of water${share != null ? ` (${share}% of the lake)` : ''}`
  if (pt.normal_ha != null && pt.normal_ha >= SMALL_HA) {
    const d = (pt.open_water_ha - pt.normal_ha) / pt.normal_ha
    s += Math.abs(d) < 0.15 ? ', about normal' : `, ${Math.round(Math.abs(d) * 100)}% ${d < 0 ? 'less' : 'more'} than usual`
  }
  return s + (pt.vegetation_ha != null ? `; ${r0(pt.vegetation_ha)} ha plants.` : '.')
}

// One-line summary of a satellite picture (shown with the region label).
export function satelliteImageText(view, d) {
  if (!d) return null
  const water = d.open_water_ha != null ? `${Number(d.open_water_ha).toFixed(1)} ha` : '?'
  if (view === 'truecolor') return `${d.date}: natural colour photo.`
  if (view === 'mndwi') return `${d.date}: blue = passed the water test (${water}).`
  return `${d.date}: yellow = lake edge, cyan = counted water (${water}).`
}

// What is at one spot of a satellite picture (codes from the region map).
const SPOT = {
  0: { label: 'Outside the lake', detail: null },
  1: { label: 'Open water', detail: 'Counted as water.' },
  2: { label: 'Plants or weeds', detail: 'Inside the lake, covering the water.' },
  3: { label: 'Mud, dry bed or murky water', detail: 'Inside the lake, not counted as water.' },
  4: { label: 'Cloud or haze', detail: 'Hidden, so skipped.' },
  5: { label: 'Trees or grass', detail: 'Land around the lake.' },
  6: { label: 'Buildings, roads or bare ground', detail: 'Land around the lake.' },
}
export const describeSpot = ({ code }) => SPOT[code] || SPOT[0]

// What is at one spot of a land-cover ("onion ring") map.
const RING_NAMES = [null, 'Inside the lake', '0–30 m from shore (protected buffer)', '30–75 m from shore', '75–200 m from shore']
const RING_KEYS = [null, 'inside', '0-30 m', '30-75 m', '75-200 m']
const CLASS_RGB = [['Water', [0, 100, 200]], ['Plants', [40, 160, 60]], ['Bare land', [200, 170, 100]],
  ['Buildings and roads', [220, 60, 60]], ['Cloud', [128, 128, 128]], ['Ring edge', [255, 255, 255]]]

export function describeRingSpot({ code, rgb }, year) {
  let cls = null
  if (rgb) {
    let best = Infinity
    for (const [name, c] of CLASS_RGB) {
      const d = (rgb[0] - c[0]) ** 2 + (rgb[1] - c[1]) ** 2 + (rgb[2] - c[2]) ** 2
      if (d < best) { best = d; cls = name }
    }
  }
  const zone = RING_NAMES[code] || 'Beyond 200 m'
  const r = year?.rings?.[RING_KEYS[code]]
  const detail = r ? `This ring in ${year.year}: ${r0(r.water)} ha water, ${r0(r.vegetation)} ha plants, ${r0(r.built_up)} ha buildings.` : null
  return { label: cls && cls !== 'Ring edge' ? `${cls} · ${zone}` : zone, detail }
}
