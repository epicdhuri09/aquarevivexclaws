import { useRef, useState } from 'react'
import { api } from '../api.js'

// Region-by-region hover over a picture: a short label next to the mouse says what is at that spot.
//   kind="satellite": uses the picture's region map (water / plants / mud / cloud / land around)
//   kind="rings":     land-cover map; class from the picture's own colours + shoreline ring from the ring map
// `title` is a one-line summary shown at the top; `describe(info)` returns {label, detail} for a spot.
const cache = {}   // url key -> Promise<{w, h, data}>

function loadGrid(src) {
  return new Promise((resolve, reject) => {
    const img = new Image()
    img.onload = () => {
      const c = document.createElement('canvas')
      c.width = img.naturalWidth; c.height = img.naturalHeight
      const ctx = c.getContext('2d', { willReadFrequently: true })
      ctx.drawImage(img, 0, 0)
      resolve({ w: c.width, h: c.height, data: ctx.getImageData(0, 0, c.width, c.height).data })
    }
    img.onerror = () => reject(new Error('picture not available'))
    img.src = src
  })
}

function grid(key, getUrl) {
  if (!cache[key]) cache[key] = getUrl().then(loadGrid)
  cache[key].catch(() => { delete cache[key] })
  return cache[key]
}

const at = (g, fx, fy) => {
  const x = Math.min(g.w - 1, Math.max(0, Math.floor(fx * g.w)))
  const y = Math.min(g.h - 1, Math.max(0, Math.floor(fy * g.h)))
  const i = (y * g.w + x) * 4
  return [g.data[i], g.data[i + 1], g.data[i + 2]]
}

export default function RegionHover({ lakeId, itemId, kind = 'satellite', imgSrc, title, describe, children }) {
  const box = useRef(null)
  const [grids, setGrids] = useState(null)
  const [state, setState] = useState('idle')        // idle | loading | ready | failed
  const [tip, setTip] = useState(null)

  function enter() {
    if (state !== 'idle' || !itemId) return
    setState('loading')
    const regions = grid(`${kind}:${lakeId}:${itemId}`,
      () => api.regions(lakeId, itemId, kind === 'rings' ? 'rings' : undefined).then((r) => r.url))
    const own = kind === 'rings' && imgSrc ? grid(`img:${imgSrc}`, () => Promise.resolve(imgSrc)) : Promise.resolve(null)
    Promise.all([regions, own]).then(([g, pic]) => { setGrids({ g, pic }); setState('ready') }, () => setState('failed'))
  }

  function move(e) {
    const img = box.current?.querySelector('img')
    if (!img) return
    const r = img.getBoundingClientRect()
    const fx = (e.clientX - r.left) / r.width
    const fy = (e.clientY - r.top) / r.height
    if (fx < 0 || fy < 0 || fx > 1 || fy > 1) return setTip(null)
    const wrap = box.current.getBoundingClientRect()
    let info = null
    if (state === 'ready') info = describe({ code: at(grids.g, fx, fy)[0], rgb: grids.pic ? at(grids.pic, fx, fy) : null })
    // keep the label inside the picture
    const left = Math.min(e.clientX - wrap.left + 14, wrap.width - 230)
    const top = e.clientY - wrap.top + 16 > wrap.height - 70 ? e.clientY - wrap.top - 70 : e.clientY - wrap.top + 16
    setTip({ left: Math.max(4, left), top: Math.max(4, top), info })
  }

  return (
    <div className="region-hover" ref={box} onMouseEnter={enter} onMouseMove={move} onMouseLeave={() => setTip(null)}>
      {children}
      {tip && (
        <div className="region-tip" style={{ left: tip.left, top: tip.top }}>
          {tip.info ? (
            <>
              <strong>{tip.info.label}</strong>
              {tip.info.detail && <div>{tip.info.detail}</div>}
            </>
          ) : (
            <>
              <div>{title}</div>
              {state === 'loading' && <div className="region-tip-sub">Loading spot-by-spot details (first time ~1 min)…</div>}
            </>
          )}
          {tip.info && title && <div className="region-tip-sub">{title}</div>}
        </div>
      )}
    </div>
  )
}
