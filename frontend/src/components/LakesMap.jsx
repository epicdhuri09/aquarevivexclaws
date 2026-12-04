import { useEffect, useRef, useState } from 'react'
import L from 'leaflet'
import { GeoJSON, MapContainer, TileLayer, useMap, useMapEvents } from 'react-leaflet'
import { useNavigate } from 'react-router-dom'
import { api, statusOf } from '../api.js'
import { lakeHoverExtraHtml } from '../plain.js'
import { mapState } from '../mapState.js'
import ExplorePanel from './ExplorePanel.jsx'

const BENGALURU = [12.97, 77.6]
const EXPLORE_ZOOM = 12      // from this zoom on, every mapped waterbody in view is shown

// Outlines arrive after the map mounts, so zoom once they are known.
function FitTo({ bounds }) {
  const map = useMap()
  const key = bounds ? bounds.flat().join(',') : ''
  useEffect(() => { if (bounds) map.fitBounds(bounds, { padding: [30, 30] }) }, [key])   // eslint-disable-line react-hooks/exhaustive-deps
  return null
}

// added: report the view to the chatbot, click anywhere for the nearest waterbody,
// and fly to a waterbody the chatbot talked about
function ExploreEvents({ onView, onPick }) {
  const map = useMapEvents({
    moveend: () => report(),
    click: (e) => onPick({ lat: e.latlng.lat, lon: e.latlng.lng }),
  })
  function report() {
    const b = map.getBounds()
    const bbox = [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()]
    mapState.set({ bbox, center: [map.getCenter().lat, map.getCenter().lng], zoom: map.getZoom() })
    onView(bbox, map.getZoom())
  }
  useEffect(() => {
    report()
    const fly = (e) => {
      const p = e.detail
      if (p?.lat == null) return
      // an area the chatbot talked about ('lakes in Hoskote taluk'): show it with every waterbody
      if (p.area) { map.flyTo([p.lat, p.lon], Math.max(map.getZoom(), EXPLORE_ZOOM), { duration: 0.8 }); return }
      map.flyTo([p.lat, p.lon], Math.max(map.getZoom(), 14), { duration: 0.8 })
      onPick({ osm: p.osm, name: p.name, lat: p.lat, lon: p.lon })
    }
    window.addEventListener('aquarevive:focus', fly)
    return () => window.removeEventListener('aquarevive:focus', fly)
  }, [])   // eslint-disable-line react-hooks/exhaustive-deps
  return null
}

// All OpenStreetMap lake outlines, coloured by their latest measured status.
// With `explore`, also every other waterbody in view (any watershed, outside BBMP too),
// the BBMP boundary, and a live-status panel for the one clicked.
export default function LakesMap({ data, focusId, height = 520, explore = false }) {
  const navigate = useNavigate()
  const focus = focusId && data?.features.find((f) => f.properties.id === focusId)
  const b = focus?.properties.bbox
  const bounds = b ? [[b[1], b[0]], [b[3], b[2]]] : null
  const [others, setOthers] = useState(null)
  const [viewNote, setViewNote] = useState(null)
  const [bbmp, setBbmp] = useState(null)
  const [picked, setPicked] = useState(null)       // {osm?, name?, lat, lon}
  const timer = useRef(null)
  const asked = useRef(0)

  useEffect(() => { if (explore) api.exploreBbmp().then((g) => g.geometry && setBbmp(g), () => {}) }, [explore])

  function onView(bbox, zoom) {
    if (!explore) return
    clearTimeout(timer.current)
    if (zoom < EXPLORE_ZOOM) {
      asked.current++
      setOthers(null)
      const k = EXPLORE_ZOOM - zoom
      setViewNote(`Zoom in ${k} more step${k > 1 ? 's' : ''} to see every waterbody here, in any watershed, inside or outside BBMP (dashed line).`)
      return
    }
    setViewNote('Loading every waterbody in view…')
    timer.current = setTimeout(() => {
      const n = ++asked.current
      api.exploreView(bbox).then((fc) => {
        if (n !== asked.current) return
        setOthers(fc)
        const extra = fc.features.filter((f) => !f.properties.featured).length
        setViewNote(fc.too_big ? fc.note
          : `${extra} more waterbodies in view (OpenStreetMap). Click any of them, or anywhere on the map, for its live status.`)
      }, (e) => n === asked.current && setViewNote(`Could not load waterbodies here (${e.message}).`))
    }, 400)
  }

  function pick(p) {
    if (!explore) return
    setPicked(p)
    mapState.set({ selected: p.osm ? { osm: p.osm, name: p.name, lat: p.lat, lon: p.lon } : null })
  }

  const otherData = others && { ...others, features: others.features.filter((f) => !f.properties.featured) }

  return (
    <div className="map-wrap">
      <div className="map" style={{ height }}>
        <MapContainer center={BENGALURU} zoom={10} scrollWheelZoom={explore} style={{ height: '100%' }}>
          <TileLayer
            attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
            url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
          />
          <FitTo bounds={bounds} />
          {explore && <ExploreEvents onView={onView} onPick={pick} />}
          {bbmp && (
            <GeoJSON key="bbmp" data={bbmp} interactive={false}
                     style={{ color: '#475467', weight: 2, dashArray: '6 6', fill: false }} />
          )}
          {otherData && (
            <GeoJSON
              key={`others-${otherData.features.length}-${otherData.features[0]?.properties.osm || ''}-${picked?.osm || ''}`}
              data={otherData}
              style={(f) => {
                const p = f.properties
                const s = p.status ? statusOf(p.status) : null
                const sel = picked?.osm === p.osm
                return { color: sel ? '#111' : (s ? s.color : '#2e90fa'), weight: sel ? 3 : 1, dashArray: s ? null : '3 3',
                         fillColor: s ? s.color : '#84caff', fillOpacity: s ? 0.5 : 0.25 }
              }}
              onEachFeature={(f, layer) => {
                const p = f.properties
                layer.bindTooltip(
                  `<strong>${p.name}</strong><br/>${p.area_ha} ha outline` +
                  (p.bbmp === false ? ' · outside BBMP' : p.bbmp ? ' · inside BBMP' : '') +
                  `<br/>${p.status ? statusOf(p.status).label : 'Click for its live status'}`,
                  { sticky: true },
                )
                layer.on('click', (e) => { L.DomEvent.stopPropagation(e); pick(p) })
              }}
            />
          )}
          {data && (
            <GeoJSON
              key={focusId || 'all'}
              data={data}
              style={(f) => {
                const s = statusOf(f.properties.status)
                const isFocus = f.properties.id === focusId
                return { color: isFocus ? '#111' : s.color, weight: isFocus ? 3 : 1.2, fillColor: s.color, fillOpacity: 0.55 }
              }}
              onEachFeature={(f, layer) => {
                const p = f.properties
                const s = statusOf(p.status)
                layer.bindTooltip(
                  `<strong>${p.name || 'Unnamed lake'}</strong><br/>${s.label}` +
                  (p.open_water_ha != null ? `<br/>Open water ${p.open_water_ha} ha (${p.date})` : '') +
                  `<br/>Outline ${p.outline_ha} ha` +
                  lakeHoverExtraHtml(p),
                  { sticky: true },
                )
                // added: thicken the outline of the lake under the mouse
                layer.on('mouseover', () => layer.setStyle({ weight: 3 }))
                layer.on('mouseout', () => layer.setStyle({ weight: p.id === focusId ? 3 : 1.2 }))
                if (p.id) layer.on('click', (e) => { L.DomEvent.stopPropagation(e); navigate(`/lake/${p.id}`) })
              }}
            />
          )}
        </MapContainer>
      </div>
      {explore && viewNote && <p className="muted small map-note">{viewNote}</p>}
      {explore && picked && (
        <ExplorePanel pick={picked} onResolved={pick}
                      onClose={() => { setPicked(null); mapState.set({ selected: null }) }} />
      )}
    </div>
  )
}
