import { statusOf } from '../api.js'
import { plainStatus } from '../plain.js'

export default function StatusPill({ status }) {
  const s = statusOf(status)
  return <span className="pill status" style={{ background: s.color }} title={plainStatus(status) || undefined}>{s.label}</span>
}
