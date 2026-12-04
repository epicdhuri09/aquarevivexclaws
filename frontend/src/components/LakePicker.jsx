import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api.js'

// Drop-down to pick a lake and open its page (keeps the current tab).
let cache = null

export default function LakePicker({ current, tab, dark = false }) {
  const [lakes, setLakes] = useState(cache || [])
  const navigate = useNavigate()

  useEffect(() => {
    if (cache) return
    api.waterbodies().then((list) => {
      cache = list.filter((w) => w.name).sort((a, b) => a.name.localeCompare(b.name))
      setLakes(cache)
    }, () => {})
  }, [])

  return (
    <select className={`lake-picker ${dark ? 'dark' : ''}`} value={current || ''} aria-label="Choose a lake"
            onChange={(e) => e.target.value && navigate(`/lake/${e.target.value}${tab && tab !== 'overview' ? `?tab=${tab}` : ''}`)}>
      <option value="">{lakes.length ? 'Choose a lake…' : 'Loading lakes…'}</option>
      {lakes.map((l) => <option key={l.id} value={l.id}>{l.name}</option>)}
    </select>
  )
}
