"""Ask AquaRevive as an AI chatbot.

A local language model (Ollama, default qwen2.5:3b, free and offline) writes every answer
in its own words. It is not allowed to know facts by itself: for anything about a lake it
calls tools that read the project's data or measure the lake live from Sentinel-2:

  where a lake is            find_lake            (any waterbody in Karnataka, OpenStreetMap)
  status now                 lake_status          (35 tracked lakes from their history,
                                                   any other waterbody measured live)
  water quality              water_quality        (turbidity, sediment, CDOM, chlorophyll-a)
  lakes around a place       lakes_near           (village / town / taluk, optional live check)
  lakes on the map           lakes_in_map_view
  history, events, rain, plants, land, advice, comparison, priority, accuracy, terms

Safety: every number in the reply must appear in a tool result (or the question); if the
model answers a data question from memory it is told to look it up first. If the model is
not running, chat.py falls back to its rule-based answers.

Set CHAT_MODEL (e.g. qwen2.5:7b) and OLLAMA_URL to change the model or server.
"""

import json
import os
import re
import time

from . import chat
from . import lake_analytics as la

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")
MODEL = os.getenv("CHAT_MODEL", "qwen2.5:3b")
MAX_TOOL_ROUNDS = 4
SYSTEM = (
    "You are 'Ask AquaRevive', a friendly, knowledgeable assistant about lakes, tanks (kere) and other "
    "waterbodies in and around Bengaluru and anywhere in Karnataka, inside or outside the BBMP boundary. "
    "AquaRevive measures lakes from Sentinel-2 satellite images; 35 well-known Bengaluru lakes are tracked "
    "with full history, and any other waterbody can be measured live.\n"
    "Rules:\n"
    "- For ANY fact about a specific lake or area (where it is, its water, weeds, quality, history, rain, "
    "rank, nearby lakes) call a tool first. Never use your own memory for such facts.\n"
    "- Use only numbers, dates and names that appear in tool results. If the tools do not have it, say so.\n"
    "- 'Where is X' questions: call find_lake and describe the location (locality, taluk, district, inside "
    "or outside BBMP). Do not give status unless asked.\n"
    "- 'Tell me about X': call find_lake and lake_status, and give both.\n"
    "- Water quality: report each indicator's level as the tool gives it; never call the water good, clean "
    "or safe overall.\n"
    "- If the user says 'this lake', 'it', 'there', use the lake from the context note, or pass "
    "'selected' as the lake name for the lake clicked on the map.\n"
    "- You may explain general ideas (what desilting, a watershed or CDOM is) in plain words.\n"
    "- Politely decline topics unrelated to lakes, water, rain or the environment.\n"
    "- Answer like a helpful person: short (2-5 sentences), plain words for a non-expert, no headings, "
    "no tables. 'ha' means hectares. Satellite water-quality values are relative indices, not lab tests."
)


# ---------------------------------------------------------------- resolving a lake name
def _tracked_by_osm(osm):
    from . import anywhere as aw
    k = aw._known().get(osm) or {}
    lake = la._lake_by_id(k["lake_id"]) if k.get("featured") and k.get("lake_id") else None
    return lake


def _resolve(name, ctx):
    """-> ("tracked", lake) | ("osm", osm) | (None, message)."""
    from . import anywhere as aw
    raw = (name or "").strip()
    sel = (ctx.get("map") or {}).get("selected") or ctx.get("place")
    if not raw or re.fullmatch(r"(the )?(selected|clicked|this|that|it|this lake|that lake|here|there)( lake)?",
                               raw, re.I):
        if sel and sel.get("osm"):
            lake = _tracked_by_osm(sel["osm"])
            return ("tracked", lake) if lake else ("osm", sel["osm"])
        if ctx.get("lake_ids") and la._lake_by_id(ctx["lake_ids"][0]):
            return "tracked", la._lake_by_id(ctx["lake_ids"][0])
        return None, "No lake is selected. Ask the user which lake they mean, or to click it on the map."
    lakes = chat.find_lakes(raw)
    if lakes:
        return "tracked", lakes[0]
    found = aw.search_place(raw)
    if found is None and not re.search(chat.LAKEISH + r"\s*$", raw, re.I):
        found = aw.search_place(raw + " lake")
    if found is None:
        return None, (f"No waterbody called '{raw}' was found on OpenStreetMap in Karnataka. Ask the user for "
                      "another spelling or a nearby village, or to click it on the map.")
    p = found["properties"]
    lake = _tracked_by_osm(p["osm"])
    return ("tracked", lake) if lake else ("osm", p["osm"])


def _place_of(kind, ref):
    """{osm, name, lat, lon, lake_id, featured} for the map, or None."""
    from . import anywhere as aw
    if kind == "osm":
        st = aw._read_cache("status", ref) or {}
        rec = aw._geom_of(ref)
        if rec is None:
            return None
        from shapely.geometry import shape
        c = shape(rec["geometry"]).representative_point()
        return {"osm": ref, "name": st.get("name") or rec["name"] or "Unnamed waterbody",
                "lat": round(c.y, 6), "lon": round(c.x, 6), "lake_id": None, "featured": False}
    c = ref["geom"].representative_point()
    return {"osm": ref.get("osm"), "name": ref["name"], "lat": round(c.y, 6), "lon": round(c.x, 6),
            "lake_id": ref["id"], "featured": True}


# ---------------------------------------------------------------- tools
# each returns (text for the model, extra info for the page: lake_id / place / area / topic)
def t_find_lake(a, ctx):
    from . import anywhere as aw
    kind, ref = _resolve(a.get("lake"), ctx)
    if kind is None:
        return ref, {}
    place = _place_of(kind, ref)
    if kind == "tracked":
        area_ha = ref.get("area_ha")
        tracked = "It is one of the 35 lakes AquaRevive tracks with full satellite history."
    else:
        rec = aw._geom_of(ref) or {}
        area_ha = rec.get("area_ha")
        tracked = "AquaRevive does not track it with full history, but can measure it live now."
    if not place:
        return f"{ref if kind == 'osm' else ref['name']}: location not known.", {}
    where = aw.place_name(place["lat"], place["lon"])
    bits = [b for b in (where.get("locality"), where.get("taluk"), where.get("district")) if b]
    inside = aw.inside_bbmp(place["lat"], place["lon"])
    text = (f"{place['name']} is in {', '.join(dict.fromkeys(bits)) or 'Karnataka'}, Karnataka "
            f"(latitude {place['lat']:.4f}, longitude {place['lon']:.4f}), "
            f"{'inside' if inside else 'outside'} the BBMP (Bengaluru city) boundary.")
    if area_ha:
        text += f" Its mapped outline covers about {float(area_ha):.1f} ha."
    return text + " " + tracked, {"place": place, "lake_id": place.get("lake_id"), "topic": "explore"}


def t_lake_status(a, ctx):
    from . import anywhere as aw
    kind, ref = _resolve(a.get("lake"), ctx)
    if kind is None:
        return ref, {}
    if kind == "tracked":
        text = chat.status(ref)
        pl = chat.plants(ref)
        return text + " " + pl, {"lake_id": ref["id"], "place": _place_of(kind, ref), "topic": "status"}
    st = aw.live_status(ref)
    return st["summary"], {"place": _place_of("osm", ref), "topic": "explore"}


def t_water_quality(a, ctx):
    from . import anywhere as aw
    kind, ref = _resolve(a.get("lake"), ctx)
    if kind is None:
        return ref, {}
    st = aw.live_status_for_lake(ref) if kind == "tracked" else aw.live_status(ref)
    if st.get("status") == "no_measurements":
        return st["summary"], {}
    extra = {"place": _place_of(kind, ref), "topic": "quality"}
    if kind == "tracked":
        extra["lake_id"] = ref["id"]
    return aw.quality_text(st), extra


def _tracked_only(fn, topic, year=False):
    def run(a, ctx):
        kind, ref = _resolve(a.get("lake"), ctx)
        if kind is None:
            return ref, {}
        if kind != "tracked":
            return ("This waterbody is not one of the 35 tracked lakes, so there is no year-by-year history, "
                    "change events, rainfall, land or advice analysis for it. Use lake_status or "
                    "water_quality for its live condition."), {}
        y = a.get("year")
        try:
            y = int(y) if y else None
        except (TypeError, ValueError):
            y = None
        text = fn(ref, y) if (year and y) else fn(ref)
        return text, {"lake_id": ref["id"], "place": _place_of(kind, ref), "topic": topic}
    return run


def t_lakes_near(a, ctx):
    from . import anywhere as aw
    name = chat._area_name(a.get("place") or "")
    if len(name) < 3 or chat.CITYWIDE.match(name):
        return ("That is the whole city: use city_overview or priority_list for Bengaluru's tracked lakes, "
                "or ask about a smaller place (village, town, taluk)."), {}
    area = aw.find_area(name)
    if area is None:
        return f"No place called '{name}' was found in Karnataka.", {}
    measure = str(a.get("check_status", "")).lower() in ("true", "yes", "1")
    _, text = aw.area_overview(area["bbox"], measure=measure,
                               only="below" if str(a.get("only_below", "")).lower() in ("true", "yes", "1") else None,
                               where_name=area["name"])
    return text, {"area": area, "topic": "area", "measured": measure}


def t_lakes_in_view(a, ctx):
    from . import anywhere as aw
    bbox = (ctx.get("map") or {}).get("bbox")
    if not bbox:
        return "The map is not open. Ask the user to open the map on the main page and zoom to the area.", {}
    measure = str(a.get("check_status", "")).lower() in ("true", "yes", "1")
    _, text = aw.area_overview(bbox, measure=measure,
                               only="below" if str(a.get("only_below", "")).lower() in ("true", "yes", "1") else None)
    return text, {"topic": "area", "measured": measure}


def t_compare(a, ctx):
    k1, l1 = _resolve(a.get("lake1"), ctx)
    k2, l2 = _resolve(a.get("lake2"), ctx)
    if k1 == "tracked" and k2 == "tracked":
        return chat.compare(l1, l2), {"lake_id": l1["id"], "topic": "status"}
    # any waterbody: their two statuses side by side
    t1, _ = t_lake_status({"lake": a.get("lake1")}, ctx)
    t2, _ = t_lake_status({"lake": a.get("lake2")}, ctx)
    return t1 + "\n" + t2, {"topic": "status"}


def t_explain(a, ctx):
    term = a.get("term") or ""
    return chat.glossary(term) or chat.glossary("what is " + term) or (
        f"No project definition for '{term}'; explain it in general terms."), {"topic": "glossary"}


LAKE = {"lake": "lake / tank / reservoir name, or 'selected' for the lake clicked on the map"}
YEAR = {**LAKE, "year": "optional year, e.g. 2024"}
CHECK = {"check_status": "'true' to measure the biggest ones live from the satellite (slower, 1-2 min); "
                         "use it when the user asks how they are doing / which are below normal",
         "only_below": "'true' to list only those below their seasonal normal"}
TOOLS = {
    "find_lake": (t_find_lake, "WHERE a lake or tank is (locality, taluk, district, BBMP or not, size). "
                  "Works for any waterbody in Karnataka.", LAKE),
    "lake_status": (t_lake_status, "How a lake is doing NOW: open water vs its normal for the season, weeds. "
                    "Any waterbody (untracked ones are measured live, ~30 s).", LAKE),
    "water_quality": (t_water_quality, "Water quality of any lake from satellite colour: turbidity, suspended "
                      "sediment, CDOM, chlorophyll-a / algae.", LAKE),
    "lakes_near": (t_lakes_near, "Lakes and tanks around a named place (village, town, taluk), anywhere in "
                   "Karnataka.", {"place": "place name, e.g. Hoskote", **CHECK}),
    "lakes_in_map_view": (t_lakes_in_view, "Lakes in the area the user's map is showing now.", CHECK),
    "lake_history": (_tracked_only(chat.history, "history", year=True),
                     "How a tracked lake's water changed over the years (or within a year).", YEAR),
    "lake_events": (_tracked_only(chat.events, "events", year=True),
                    "Sudden changes in a tracked lake that rain cannot explain (drained, weeds, sewage inflow).", YEAR),
    "lake_rain": (_tracked_only(chat.rain, "rain", year=True), "Rainfall at a tracked lake in a year vs normal.", YEAR),
    "lake_plants": (_tracked_only(chat.plants, "plants"), "Plants / weeds covering a tracked lake vs usual.", LAKE),
    "lake_land": (_tracked_only(chat.land, "land"), "Construction and built-up land around a tracked lake.", LAKE),
    "lake_advice": (_tracked_only(chat.advice, "advice"), "What could help / protect a tracked lake, from its data.",
                    LAKE),
    "compare_lakes": (t_compare, "Compare two lakes.", {"lake1": "first lake", "lake2": "second lake"}),
    "priority_list": (lambda a, c: (chat.priority(), {"topic": "priority"}),
                      "Tracked Bengaluru lakes that need restoration first.", {}),
    "city_overview": (lambda a, c: (chat.overview(), {"topic": "overview"}),
                      "How many tracked Bengaluru lakes are below normal now.", {}),
    "accuracy": (lambda a, c: (chat.accuracy(), {"topic": "accuracy"}),
                 "How accurate AquaRevive's measurements and change detector are.", {}),
    "how_it_works": (lambda a, c: (chat.METHOD, {"topic": "method"}), "How AquaRevive measures water.", {}),
    "list_tracked_lakes": (lambda a, c: (chat.list_lakes({}), {}), "Names of the 35 tracked lakes.", {}),
    "explain_term": (t_explain, "The project's definition of a term (buffer, change event, CDOM, BBMP, "
                     "watershed, desilting, ...).", {"term": "the term"}),
}


def _tool_specs():
    return [{"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object",
                       "properties": {k: {"type": "string", "description": v} for k, v in params.items()},
                       "required": [k for k in params if k in ("lake", "place", "term", "lake1", "lake2")]}}}
            for name, (_, desc, params) in TOOLS.items()]


# ---------------------------------------------------------------- model
_alive = {"at": 0.0, "ok": False}
OPTIONS = {"temperature": 0.2, "num_ctx": 4096, "num_predict": 220}   # short answers come back faster
KEEP = "24h"                                                         # keep the model loaded between questions


def model_available():
    """Is Ollama running with the model? (checked at most every 30 s)"""
    if time.time() - _alive["at"] < 30:
        return _alive["ok"]
    import httpx
    try:
        tags = httpx.get(f"{OLLAMA_URL}/api/tags", timeout=2).json()
        ok = any(m["name"].startswith(MODEL) for m in tags.get("models", []))
    except Exception:                                  # noqa: BLE001 - not installed / not running
        ok = False
    _alive.update(at=time.time(), ok=ok)
    return ok


def _body(msgs, tools, stream):
    body = {"model": MODEL, "messages": msgs, "stream": stream, "keep_alive": KEEP, "options": OPTIONS}
    if tools:
        body["tools"] = _tool_specs()
    return body


def _chat(msgs, tools=True):
    import httpx
    r = httpx.post(f"{OLLAMA_URL}/api/chat", timeout=240, json=_body(msgs, tools, False))
    r.raise_for_status()
    return r.json()["message"]


def _stream(msgs, tools=False):
    """Yield {"type": "delta", "text"} events while the model writes; returns (content, tool_calls)."""
    import httpx
    content, calls = [], []
    with httpx.stream("POST", f"{OLLAMA_URL}/api/chat", timeout=240, json=_body(msgs, tools, True)) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line:
                continue
            chunk = json.loads(line)
            msg = chunk.get("message") or {}
            if msg.get("tool_calls"):
                calls += msg["tool_calls"]
            piece = msg.get("content") or ""
            if piece:
                content.append(piece)
                if not calls:
                    yield {"type": "delta", "text": piece}
            if chunk.get("done"):
                break
    return "".join(content).strip(), calls


def warm():
    """Load the model and its fixed instructions into memory at start-up, so the first question is fast."""
    try:
        if model_available():
            _chat([{"role": "system", "content": SYSTEM_FACTS}, {"role": "user", "content": "hi"}], tools=False)
    except Exception:                                  # noqa: BLE001 - only a speed-up
        pass


DATA_Q = re.compile(r"\b(where|located|location|how is|how are|status|water|level|weeds?|plants?|quality|"
                    r"polluted|dry|drain|rain|history|which|how much|how many|compare|rank|priority|near|around|"
                    r"accura)\b", re.I)


VERDICT = re.compile(r"\b(?:not |un)?safe (?:to|for) (?:drink|swim|bath|use|fish)|\bdrinkable\b|\bpotable\b|"
                     r"\b(?:quality|water) (?:is|looks|seems) (?:very |quite |generally |relatively )?"
                     r"(?:good|clean|fine|ok|okay|bad|poor|healthy|unhealthy|not good|excellent)\b|"
                     r"\b(?:good|poor|bad|excellent) (?:water )?quality\b|"
                     r"\bnot (?:considered |very |too )?(?:polluted|contaminated|clean)\b|"
                     r"\b(?:is|are|looks|seems) (?:considered )?(?:heavily |highly |very |quite |slightly )?"
                     r"(?:polluted|contaminated|clean)\b", re.I)
HEDGE = re.compile(r"\b(cannot|can't|can not|unable|does not|doesn't|do not|don't|not possible)\b", re.I)


def _verdict(text):
    """A sentence judging the water as good / safe etc. without saying the satellite cannot tell."""
    return any(VERDICT.search(s) and not HEDGE.search(s) for s in re.split(r"(?<=[.!?])\s+", text))


STATUS_Q = re.compile(r"\bhow (?:is|are|'s)\b(?!.*\b(?:reach|get|go)\b)|\bhow'?s it\b|\bdoing\b|\bstatus\b|"
                      r"\bcondition\b|\bpolluted\b|\bquality\b", re.I)


def _context_note(ctx):
    notes = []
    sel = (ctx.get("map") or {}).get("selected")
    if sel and sel.get("name"):
        notes.append(f"The user has clicked {sel['name']} on the map ('this lake' = it).")
    elif ctx.get("place") and ctx["place"].get("name"):
        notes.append(f"The user was just talking about {ctx['place']['name']}.")
    elif ctx.get("lake_ids"):
        names = [la._lake_by_id(i)["name"] for i in ctx["lake_ids"] if la._lake_by_id(i)]
        if names:
            notes.append("The user was just talking about " + " and ".join(names) + ".")
    if ctx.get("area") and ctx["area"].get("name"):
        notes.append(f"The last area discussed was {ctx['area']['name']} (use lakes_near with it for 'these').")
    if (ctx.get("map") or {}).get("bbox"):
        notes.append("The map is open (lakes_in_map_view works).")
    return ("\n\n[Context: " + " ".join(notes) + "]") if notes else ""


# ---------------------------------------------------------------- fast path: pick the lookup in code
# Asking the model which tool to use costs a full model round (3-8 s on a CPU) per tool. For the
# common, clear questions the choice is made here instead, and the model only writes the reply
# from the facts (one round, streamed). Unclear questions still go to the model's own tool use.
SYSTEM_FACTS = (
    "You are 'Ask AquaRevive', a friendly assistant about lakes, tanks (kere) and waterbodies in Bengaluru and "
    "Karnataka. Answer the user's question using ONLY the FACTS below the question (from AquaRevive's "
    "satellite data). Do not add numbers, dates or names that are not in the FACTS. If the FACTS do not "
    "answer it, say so. Local names are spelt many ways: if the FACTS name the lake differently from the "
    "user (e.g. 'Kolaramma Kere' for 'Kolar Amanikere'), it is the same lake; use the user's name and you may "
    "add the mapped name in brackets. Never mention 'the facts' or 'the data provided'. Never call the water good, clean or safe/unsafe to drink or swim: satellite indices "
    "cannot tell that; report each indicator's level. Reply in 2-4 short sentences of plain words for a "
    "non-expert, no headings or lists. 'ha' means hectares."
)
WHERE_Q = re.compile(r"\bwhere\b|\blocated\b|\blocation\b|which (?:area|place|taluk|district|village)|"
                     r"how (?:to|do i|can i) (?:reach|get|go)", re.I)
ABOUT_Q = re.compile(r"\btell me (?:about|more)\b|\babout (?:this|that|the) (?:lake|tank|kere)\b|"
                     r"\bdetails\b|\binfo(?:rmation)?\b", re.I)
COMPARE_Q = re.compile(r"compar|\bvs\b|versus|better|worse|differ", re.I)
TOPIC_TOOL = {"quality": "water_quality", "history": "lake_history", "events": "lake_events",
              "rain": "lake_rain", "plants": "lake_plants", "land": "lake_land", "advice": "lake_advice"}


def route(message, ctx):
    """-> [(tool, args), ...] for a clear question, or None to let the model choose."""
    m = message
    lakes = chat.find_lakes(m)
    topic = chat.find_topic(m)
    year = chat.find_year(m)
    check = {"check_status": "true" if chat.STATUSY.search(m) else "",
             "only_below": "true" if chat.BELOW_Q.search(m) else ""}
    if not lakes and chat.glossary(m) and not chat.PLACE_AREA.search(m):
        return [("explain_term", {"term": m})]
    if not lakes and ctx.get("area") and chat.THESE.search(m):
        return [("lakes_near", {"place": ctx["area"]["name"], **check, "check_status": "true"})]
    pa = chat.PLACE_AREA.search(m)
    if pa and not chat.CITYWIDE.match(chat._area_name(pa.group(1))):
        return [("lakes_near", {"place": chat._area_name(pa.group(1)), **check})]
    if not lakes and chat.AREA.search(m):
        return [("lakes_in_map_view", check)]
    if not lakes and topic in ("priority", "overview", "accuracy", "method"):
        return [({"priority": "priority_list", "overview": "city_overview", "accuracy": "accuracy",
                  "method": "how_it_works"}[topic], {})]
    if len(lakes) >= 2 and COMPARE_Q.search(m):
        return [("compare_lakes", {"lake1": lakes[0]["name"], "lake2": lakes[1]["name"]})]
    # which lake?
    has_ctx_lake = bool((ctx.get("map") or {}).get("selected") or ctx.get("place") or ctx.get("lake_ids"))
    if lakes:
        name = lakes[0]["name"]
    elif re.search(r"\b" + chat.LAKEISH + r"\b", m, re.I) and not chat.CLICKED.search(m) and not re.search(
            r"\b(lakes|tanks|which|all|many)\b", m, re.I):
        name = chat._place_name(m)
    elif has_ctx_lake and (chat.HERE.search(m) or chat.CLICKED.search(m)):
        name = "selected"
    else:
        return None
    if not name:
        return None
    where, about = bool(WHERE_Q.search(m)), bool(ABOUT_Q.search(m))
    calls = [("find_lake", {"lake": name})] if (where or about) else []
    tool = TOPIC_TOOL.get(topic)
    if tool:
        calls.append((tool, {"lake": name, **({"year": str(year)} if year else {})}))
    elif about or STATUS_Q.search(m) or topic == "status" or not where:
        calls.append(("lake_status", {"lake": name}))
    return calls


def _run(name, args, ctx, info, used, evidence):
    fn = TOOLS.get(name, (None,))[0]
    try:
        result, extra = fn(args, ctx) if fn else (f"Unknown tool {name}.", {})
    except Exception as err:                            # noqa: BLE001 - tell the model, let it explain
        result, extra = f"The lookup failed ({err}). Tell the user to try again shortly.", {}
    used.append(name)
    evidence.append(result)
    for k, v in extra.items():
        if v is not None:
            info.setdefault(k, v)                       # the first lake / place talked about wins
    return result


LOOKING = {"find_lake": "Finding {x} on the map", "lake_status": "Checking {x}",
           "water_quality": "Reading the water colour of {x}", "lakes_near": "Looking at the lakes around {x}",
           "lakes_in_map_view": "Looking at the lakes on the map", "compare_lakes": "Comparing the lakes"}


def _looking(name, args):
    x = args.get("lake") or args.get("place") or ""
    x = "the selected lake" if x == "selected" else (x or "it")
    text = LOOKING.get(name, "Looking it up").format(x=x)
    if name in ("lake_status", "water_quality") or args.get("check_status"):
        text += " (a lake checked for the first time is measured from the satellite: up to a minute)"
    return text + "…"


# ---------------------------------------------------------------- answer (streamed)
_cache = {}
CACHE_S = 600


def _cache_key(message, ctx, history):
    sel = ((ctx.get("map") or {}).get("selected") or {}).get("osm")
    bbox = [round(v, 2) for v in ((ctx.get("map") or {}).get("bbox") or [])]
    return json.dumps([message.lower().strip(), sel, (ctx.get("place") or {}).get("osm"), ctx.get("lake_ids"),
                       (ctx.get("area") or {}).get("name"), bbox,
                       [h.get("content", "")[:200] for h in (history or [])[-2:]]])


def answer_events(message, context=None, history=None):
    """Yield events while answering: {"type": "status"|"delta"|"reset"|"done", ...}.
    "done" carries the full result (answer, lake_ids, topic, link, place, area, mode)."""
    ctx = context or {}
    message = (message or "").strip()[:400]
    key = _cache_key(message, ctx, history)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_S:
        yield {"type": "done", "result": {**hit[1], "cached": True}}
        return
    hist = [{"role": h["role"], "content": h["content"][:800]} for h in (history or [])[-6:]
            if h.get("role") in ("user", "assistant")]
    # earlier turns were themselves checked, so their numbers are allowed too
    evidence = [message] + [h["content"] for h in hist]
    info, used = {}, []
    reply = None
    calls = route(message, ctx)
    if calls:
        # fast path: look up in code, then one streamed model round writes the reply
        for name, args in calls:
            yield {"type": "status", "text": _looking(name, args)}
            _run(name, args, ctx, info, used, evidence)
        facts = "\n".join(evidence[1 + len(hist):])
        msgs = ([{"role": "system", "content": SYSTEM_FACTS}] + hist +
                [{"role": "user", "content": f"{message}\n\nFACTS:\n{facts}"}])
        yield {"type": "status", "text": "Writing the answer…"}
        reply, _ = yield from _stream(msgs)
    else:
        # the model chooses its own lookups; every round is streamed so a direct answer shows at once
        msgs = [{"role": "system", "content": SYSTEM}] + hist + [
            {"role": "user", "content": message + _context_note(ctx)}]
        retried = nudged = False
        yield {"type": "status", "text": "Thinking…"}
        for _ in range(MAX_TOOL_ROUNDS + 1):
            content, tcalls = yield from _stream(msgs, tools=True)
            msg = {"role": "assistant", "content": content}
            if tcalls:
                msg["tool_calls"] = tcalls
            if content and tcalls:
                yield {"type": "reset"}
            if not tcalls and not used and not retried and DATA_Q.search(message):
                retried = True                          # it answered from memory: ask once more, firmly
                yield {"type": "reset"}
                msgs += [msg, {"role": "user", "content": "Do not answer from memory. Call the right tool "
                                                          "first, then answer using only its result."}]
                continue
            if (not tcalls and used and not nudged and STATUS_Q.search(message)
                    and not set(used) & {"lake_status", "water_quality", "compare_lakes", "lakes_near",
                                         "lakes_in_map_view", "city_overview", "priority_list"}):
                nudged = True                           # "where is X and how is it?" -> it only located it
                yield {"type": "reset"}
                msgs += [msg, {"role": "user", "content": "The user also asked how it is doing: call "
                                                          "lake_status too, then answer both parts."}]
                continue
            if not tcalls:
                reply = content
                break
            msgs.append(msg)
            for call in tcalls[:4]:
                name = call["function"]["name"]
                args = call["function"].get("arguments") or {}
                if isinstance(args, str):
                    args = json.loads(args or "{}")
                yield {"type": "status", "text": _looking(name, args)}
                result = _run(name, args, ctx, info, used, evidence)
                msgs.append({"role": "tool", "content": result, "tool_name": name})
    if not reply:
        yield {"type": "done", "result": None}
        return
    ev = "\n".join(evidence)
    if not chat.numbers_ok(reply, ev):
        # one chance to fix it, then the checked tool text itself
        msgs += [{"role": "assistant", "content": reply},
                 {"role": "user", "content": "Your answer has a number that is not in the facts. Rewrite it "
                                             "using only numbers from the facts."}]
        fixed = (_chat(msgs, tools=False).get("content") or "").strip()
        if fixed and chat.numbers_ok(fixed, ev):
            reply = fixed
        elif used:
            reply = evidence[-1]
        else:
            yield {"type": "done", "result": None}
            return
    if _verdict(reply):
        # satellite colour cannot say whether water is safe / good: one rewrite, then the tool text
        msgs += [{"role": "assistant", "content": reply},
                 {"role": "user", "content": "Rewrite without judging the water as good, bad, clean, poor or "
                                             "safe/unsafe to drink or swim: satellite indices cannot tell that. "
                                             "Report each indicator's level, and keep the other facts."}]
        fixed = (_chat(msgs, tools=False).get("content") or "").strip()
        if fixed and not _verdict(fixed) and chat.numbers_ok(fixed, ev):
            reply = fixed
        elif used:
            reply = evidence[-1]
    lake_id = info.get("lake_id")
    result = {"answer": reply, "lake_ids": [lake_id] if lake_id else [], "topic": info.get("topic"),
              "link": {"lake_id": lake_id, "tab": None} if lake_id else None,
              "place": info.get("place") if not info.get("area") else None, "area": info.get("area"),
              "measured": info.get("measured"), "mode": "ai", "model": MODEL, "tools": used,
              "fast_path": bool(calls)}
    if len(_cache) > 500:
        _cache.clear()
    _cache[key] = (time.time(), result)
    yield {"type": "done", "result": result}


def answer(message, context=None, history=None):
    """Non-streamed: the finished result dict, or None if the model fails."""
    result = None
    for ev in answer_events(message, context, history):
        if ev["type"] == "done":
            result = ev["result"]
    return result
