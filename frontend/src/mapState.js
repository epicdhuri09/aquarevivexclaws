// Shared state between the map and the chatbot (added for "any waterbody, any watershed").
// The map reports what is in view and which waterbody was clicked; the chatbot sends
// that with each question, and can ask the map to fly to a waterbody it talked about.
const state = { bbox: null, center: null, zoom: null, selected: null }
const listeners = new Set()

export const mapState = {
  get: () => state,
  set(patch) {
    Object.assign(state, patch)
    listeners.forEach((fn) => fn(state))
  },
  subscribe(fn) {
    listeners.add(fn)
    return () => listeners.delete(fn)
  },
}

// chat -> map: show this waterbody ({osm, name, lat, lon})
export const focusWaterbody = (place) => window.dispatchEvent(new CustomEvent('aquarevive:focus', { detail: place }))
// map -> chat: open the chat and ask this question
export const askChat = (question) => window.dispatchEvent(new CustomEvent('aquarevive:ask', { detail: question }))
