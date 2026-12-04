import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api.js'
import { focusWaterbody, mapState } from '../mapState.js'

const STARTERS = ['How is Bellandur?', 'How is Bettakote Amani Kere?', 'Water quality of Hoskote lake',
  'Waterbodies in this map view', 'Was Hebbal drained?', 'Which lakes need attention?', 'How accurate is this?',
  // added
  'Which lakes have weeds?', 'What can help Madiwala?', 'Compare Hebbal and Jakkur', 'What is a buffer?', 'What can you do?']

// Small "Ask AquaRevive" chat bubble. Answers come only from the project's own data.
export default function ChatBot() {
  const [open, setOpen] = useState(false)
  const [msgs, setMsgs] = useState([{ from: 'bot', text: 'Hi! Ask me anything about lakes and tanks in Bengaluru or '
    + 'anywhere in Karnataka, in your own words: where a lake is, how it is doing, its water quality, the lakes '
    + 'around a village, or click one on the map and ask "How is this lake?".' }])
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [context, setContext] = useState({})
  const end = useRef(null)
  useEffect(() => { end.current?.scrollIntoView({ behavior: 'smooth' }) }, [msgs, open])
  // added: the map's "Ask the chatbot" button
  const sendRef = useRef(null)
  sendRef.current = send
  useEffect(() => {
    const ask = (e) => { setOpen(true); sendRef.current(e.detail) }
    window.addEventListener('aquarevive:ask', ask)
    return () => window.removeEventListener('aquarevive:ask', ask)
  }, [])

  async function send(text) {
    const q = (text ?? input).trim()
    if (!q || busy) return
    setInput('')
    setMsgs((m) => [...m, { from: 'you', text: q }, { from: 'bot', text: '', live: true, status: 'Thinking…' }])
    setBusy(true)
    // the answer streams into the last bubble: status lines while looking up, then the words as written
    const patch = (fn) => setMsgs((m) => [...m.slice(0, -1), { ...m.at(-1), ...fn(m.at(-1)) }])
    try {
      const history = msgs.slice(1).slice(-6).map((m) => ({ role: m.from === 'you' ? 'user' : 'assistant', content: m.text }))
      const m = mapState.get()
      let finished = false
      await api.chatStream(q, { ...context, map: { bbox: m.bbox, zoom: m.zoom, selected: m.selected } }, history, (ev) => {
        if (ev.type === 'status') patch(() => ({ status: ev.text }))
        else if (ev.type === 'delta') patch((b) => ({ text: b.text + ev.text, status: null }))
        else if (ev.type === 'reset') patch(() => ({ text: '' }))
        else if (ev.type === 'error') throw new Error(ev.text)
        else if (ev.type === 'done') {
          finished = true
          const r = ev.result
          if (r.lake_ids.length || r.place || r.area) {
            setContext({ lake_ids: r.lake_ids, topic: r.topic, place: r.place || null, area: r.area || null })
          }
          if (r.place) focusWaterbody(r.place)
          else if (r.area) focusWaterbody({ ...r.area, area: true })
          // the checked final text replaces the streamed one (they differ only if a check rewrote it)
          patch(() => ({ text: r.answer, link: r.link?.url, ai: r.mode === 'ai', next: r.follow_ups || [],
                         live: false, status: null }))
        }
      })
      if (!finished) throw new Error('the answer was cut off')
    } catch (e) {
      patch(() => ({ text: `Sorry, I can't reach the data right now (${e.message}).`, live: false, status: null }))
    } finally {
      setBusy(false)
    }
  }

  if (!open) return <button className="chat-fab" onClick={() => setOpen(true)} aria-label="Open chat">💬 Ask AquaRevive</button>

  return (
    <div className="chat-box">
      <div className="chat-head">
        <strong>Ask AquaRevive</strong>
        <button className="chat-x" onClick={() => setOpen(false)} aria-label="Close chat">×</button>
      </div>
      <div className="chat-body">
        {msgs.map((m, i) => (
          <div key={i} className={`chat-msg ${m.from}${m.live && !m.text ? ' muted' : ''}`}>
            {m.live && !m.text && <><span className="spinner" />{m.status}</>}
            {m.text}
            {m.live && m.text && <span className="chat-caret">▍</span>}
            {m.link && <div><Link to={m.link} onClick={() => setOpen(false)}>See details →</Link></div>}
            {m.ai && <div className="chat-tag">AI answer · every number checked against the data</div>}
          </div>
        ))}
        {/* added: suggested next questions under the latest answer */}
        {!busy && msgs.length > 1 && msgs.at(-1).from === 'bot' && msgs.at(-1).next?.length > 0 && (
          <div className="chat-starters">
            {msgs.at(-1).next.map((s) => <button key={s} onClick={() => send(s)}>{s}</button>)}
          </div>
        )}
        {msgs.length === 1 && (
          <div className="chat-starters">
            {STARTERS.map((s) => <button key={s} onClick={() => send(s)}>{s}</button>)}
          </div>
        )}
        <div ref={end} />
      </div>
      <form className="chat-input" onSubmit={(e) => { e.preventDefault(); send() }}>
        <input value={input} onChange={(e) => setInput(e.target.value)} placeholder="Ask about any lake or tank…" maxLength={300}
               title="Ask in plain words, e.g. 'How is Bellandur?', 'Plants at Hebbal', 'What can help Madiwala?' or 'What is a buffer?'" />
        <button className="btn small" disabled={busy || !input.trim()}>Send</button>
      </form>
    </div>
  )
}
