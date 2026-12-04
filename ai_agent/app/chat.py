"""Ask AquaRevive - a chatbot that answers only from the project's own data.

Two layers, both free:
  * AI mode (when a local Ollama model is running, default qwen2.5:7b): the model
    holds the conversation and calls TOOLS that fetch the real numbers (lake
    status, change events, history, rain, priority, accuracy). Its reply is then
    CHECKED: every number in it must come from the tool results or the question,
    otherwise the grounded answer below is used instead.
  * Grounded mode (always available, no model): find the lake (name, alias or a
    close spelling) and the topic (keywords), and reply in 2-3 plain sentences
    built from the real measurements.
Both add a link to the page that shows the details.
"""

import difflib
import json
import os
import re
import time

import numpy as np

from . import lake_analytics as la

ALIASES = {"halasuru": "ulsoor", "ulsur": "ulsoor", "bellanduru": "bellandur",
           "hesarghatta": "hesaraghatta", "lal bagh": "lalbagh", "muthanallur": "muthanalluru",
           "gunjur": "gunjuru"}
TOPICS = [   # first match wins
    ("method", ["how do you", "how does it work", "how is it measured", "method"]),
    ("accuracy", ["accura", "reliable", "trust", "correct"]),
    # added: advice, plants, land around the lake
    ("advice", ["suggest", "precaution", "what can be done", "what should", "how to save", "how can we",
                "how do we", "protect", "save the lake", "help the lake", "improve", "prevent", "advice",
                "can help", "what to do", "solution"]),
    # added (CLaWS-style): water-quality indicators, measured live from Sentinel-2
    ("quality", ["quality", "turbid", "chlorophyll", "algae", "algal", "bloom", "cdom", "sediment", "ssc",
                 "pollut", "murky", "dirty", "clean"]),
    ("plants", ["plant", "vegetation", "green growth", "hyacinth", "weeds", "weedy", "marsh"]),
    ("land", ["built-up", "built up", "building", "encroach", "construction", "around the lake",
              "buffer", "land cover", "land around", "urban"]),
    ("events", ["drain", "sluice", "desilt", "weed", "sewage", "happened", "event", "suddenly", "removed"]),
    ("rain", ["rain", "monsoon", "drought"]),
    ("priority", ["priority", "rank", "worst", "urgent", "attention", "top"]),
    ("history", ["trend", "history", "years", "since", "past", "before", "shrink", "decline"]),
    ("overview", ["how many", "all lakes", "overview", "summary", "which lakes", "below normal"]),
    ("status", ["how is", "status", "now", "current", "condition", "water", "level", "health"]),
]
EXAMPLES = ("Try: 'How is Bellandur?', 'Was Hebbal drained?', 'Bellandur over the years', "
            "'Which lakes need attention?', 'Rain at Ulsoor in 2022', 'How accurate is this?', "
            "'Plants at Madiwala', 'What can help Bellandur?', 'Compare Hebbal and Jakkur', 'What is a buffer?', "
            "'How is Bettakote Amani Kere?', 'Water quality of Hoskote lake', 'Waterbodies in this map view'")


def _when(d):
    from datetime import date
    d = date.fromisoformat(d) if isinstance(d, str) else d
    return f"{d.day} {d.strftime('%b %Y')}"


# ---------------------------------------------------------------- understand
def find_lakes(text):
    t = text.lower()
    for alias, name in ALIASES.items():
        t = t.replace(alias, name)
    words = re.findall(r"[a-z]{4,}", t)
    found = []
    for lake in la._load_lakes():
        key = re.sub(r"\b(lake|kere|tank)\b", "", (lake["name"] or "").lower()).strip()
        if not key:
            continue
        if key in t or any(difflib.SequenceMatcher(None, w, key).ratio() >= 0.85 for w in words):
            found.append((t.find(key.split()[0]) if key.split()[0] in t else 999, lake))
    return [lake for _, lake in sorted(found, key=lambda x: x[0])]


def find_topic(text):
    t = text.lower()
    return next((topic for topic, words in TOPICS if any(w in t for w in words)), None)


def find_year(text):
    m = re.search(r"\b(20(1[5-9]|2[0-9]))\b", text)
    return int(m.group(1)) if m else None


# ---------------------------------------------------------------- answers
def status(lake):
    a = la.anomaly(lake["id"])
    if a.get("observed_water_ha") is None:
        return f"{lake['name']} has no clear satellite measurement yet."
    text = f"{lake['name']} had {a['observed_water_ha']:.1f} ha of open water on {_when(a['date'])}."
    if a.get("deficit_fraction") is not None:
        d = a["deficit_fraction"]
        text += (f" That is {abs(d) * 100:.0f}% {'below' if d > 0 else 'above'} its usual "
                 f"{a['expected_water_ha']:.0f} ha for this season.")
    if a.get("interpretation"):
        text += " Weeds or plants are covering part of the lake."
    rank = next((i for i in la.rank()["items"] if i["lake_id"] == lake["id"]), None)
    if rank and rank["rank"] <= 5:
        text += f" It is #{rank['rank']} on the restoration priority list."
    return text


def events(lake, year=None):
    from . import events as ev
    res = ev.lake_events(lake)
    if not res.get("available"):
        return f"There are not enough clear images of {lake['name']} yet to check for sudden changes."
    found = [e for e in res["events"] if not year or str(year) in (e["start"][:4], e["end"][:4])]
    if not found:
        return (f"No sudden change that rain can't explain was found at {lake['name']}"
                + (f" in {year}." if year else "."))
    e = found[0]
    what = {"water_removed": "it was most likely drained or water was let out",
            "plants_covered_water": "weeds or plants spread over the water",
            "plants_cleared": "weeds were most likely cleared",
            "inflow_without_rain": "water flowed in without rain (sewage or treated water)"}[e["type"]]
    text = (f"Between {_when(e['start'])} and {_when(e['end'])}, {lake['name']} "
            f"{'lost' if e['change_ha'] < 0 else 'gained'} {abs(e['change_ha']):.1f} ha of water with only "
            f"{e['rain_mm']:.0f} mm of rain, so {what}.")
    if len(found) > 1:
        text += f" {len(found) - 1} other such change(s) were found" + (f" in {year}." if year else ".")
    return text


def history(lake, year=None):
    rows = la.lake_rows(lake["id"])
    if not rows:
        return f"{lake['name']} has no clear measurements yet."
    if year:
        yr = [r for r in rows if r["_date"].year == year]
        if not yr:
            return f"There is no clear image of {lake['name']} in {year}."
        lo, hi = min(yr, key=lambda r: r["_water"]), max(yr, key=lambda r: r["_water"])
        return (f"In {year}, {lake['name']} had between {lo['_water']:.1f} ha ({_when(lo['_date'])}) and "
                f"{hi['_water']:.1f} ha ({_when(hi['_date'])}) of open water.")
    cp = la.changepoint(lake["id"])
    if cp.get("change_point_year"):
        return (f"Before the monsoon, {lake['name']} used to hold about {cp['before_mean']:.0f} ha of open water; "
                f"since {cp['change_point_year']} it holds about {cp['after_mean']:.0f} ha.")
    levels = la.yearly_levels(lake["id"])
    if levels:
        first, last = list(levels.items())[0], list(levels.items())[-1]
        return (f"No big lasting change at {lake['name']}: about {first[1]:.0f} ha in {first[0]} and "
                f"{last[1]:.0f} ha in {last[0]} before the monsoon.")
    return f"{lake['name']} has {len(rows)} clear measurements since {rows[0]['_date'].year}."


def rain(lake, year=None):
    from . import rainfall
    try:
        calendar, mm = rainfall.lake_rain(lake)
    except rainfall.RainfallUnavailable:
        return "Rainfall data is not loaded yet."
    totals = {}
    for d, v in zip(calendar, mm):
        if np.isfinite(v):
            totals[d.year] = totals.get(d.year, 0.0) + float(v)
    full = [v for y, v in totals.items() if y < calendar[-1].year]
    avg = sum(full) / len(full)
    year = year or calendar[-1].year - 1
    if year not in totals:
        return f"No rainfall data for {year}."
    return (f"About {totals[year]:.0f} mm of rain fell around {lake['name']} in {year}; "
            f"an average year brings {avg:.0f} mm.")


def accuracy():
    from . import accuracy as acc, events as ev
    m = acc.measurement_accuracy()["by_reference"]
    v = ev.validation()
    return (f"Our water measurements closely match independent satellite data (correlation "
            f"{m['jrc']['pearson_r']:.2f} with JRC and {m['s1']['pearson_r']:.2f} with radar). "
            f"The change detector found {v['detected']} of {v['documented']} documented drainings, breaches or "
            f"de-weedings and stayed silent on {v['controls_correct']} of {v['controls']} rain-driven changes; "
            "the misses were hidden by thin cloud or too small to see at those lakes.")


def priority():
    top = [i["name"] for i in la.rank()["items"][:5]]
    return "The lakes that need attention first are: " + ", ".join(top) + "."


def overview():
    s = la.summary()
    below = [i["name"] for i in la.rank()["items"]
             if i["status"] in ("persistent_degradation", "below_seasonal_normal")]
    return (f"AquaRevive watches {s['lakes_total']} well-known Bengaluru lakes. {len(below)} are clearly below "
            f"their usual water level for the season: " + ", ".join(below[:6]) + ("…" if len(below) > 6 else "."))


# ---------------------------------------------------------------- added answers
def plants(lake):
    a = la.anomaly(lake["id"])
    veg = a.get("vegetation_ha")
    if veg is None:
        return f"There is no plant (green growth) measurement for {lake['name']} on its latest clear image."
    outline = float(lake.get("area_ha") or 0)
    share = min(100, round(100 * veg / outline)) if outline else None
    text = (f"On {_when(a['date'])}, plants, weeds or marsh covered about {veg:.0f} ha of {lake['name']}"
            + (f" ({'all' if share >= 100 else f'{share}%'} of the lake area)" if share is not None else "") + ".")
    exp = a.get("expected_vegetation_ha")
    if exp is not None:
        diff = veg - exp
        if abs(diff) < 0.05 * max(outline, 1):
            text += f" That is about normal for the season (usually about {exp:.0f} ha)."
        else:
            text += (f" That is {'more' if diff > 0 else 'less'} than usual for the season "
                     f"(usually about {exp:.0f} ha).")
    if a.get("interpretation"):
        text += (" Open water has shrunk while green growth grew, so floating weeds (like water hyacinth) "
                 "or marsh are most likely covering the lake.")
    return text


def _built_change(lake):
    """Built-up change (ha) within 75 m of the shore, from the cached land-cover rings, or None."""
    try:
        from . import landcover_rings as lr
        ch = lr._change(lr.lake_rings(lake["id"], cached_only=True)["years"])
    except Exception:                                  # noqa: BLE001 - optional data
        return None
    if not ch:
        return None
    vals = [ch["zones"][z]["built_up"]["change_ha"] for z in ("0-30 m", "30-75 m")
            if ch["zones"][z].get("built_up")]
    return (sum(vals), ch) if vals else None


def land(lake):
    got = _built_change(lake)
    if not got:
        return (f"The land around {lake['name']} has not been analysed yet. Open its 'Land around the lake' "
                "tab once (it takes 2-3 minutes the first time), then ask me again.")
    built, ch = got
    yrs = f"{ch['from_years'][0]}-{ch['from_years'][-1]} and {ch['to_years'][0]}-{ch['to_years'][-1]}"
    text = (f"Between {yrs}, built-up land within 75 m of {lake['name']}'s shore "
            + (f"grew by about {built:.1f} ha, a sign of construction close to the lake."
               if built >= 0.5 else f"changed by only {built:+.1f} ha, so no clear new construction near the shore."))
    w = ch["zones"]["inside"].get("water")
    if w and abs(w["change_ha"]) >= 0.5:
        text += (f" Inside the lake, water {'shrank' if w['change_ha'] < 0 else 'grew'} by about "
                 f"{abs(w['change_ha']):.1f} ha over the same period.")
    return text


def advice(lake):
    a = la.anomaly(lake["id"])
    kind = a.get("change_type")
    low = kind in ("below_seasonal_normal", "persistent_degradation")
    tips = []
    if a.get("interpretation"):
        tips += ["clear floating weeds such as water hyacinth before they spread",
                 "stop untreated sewage reaching the lake, because its nutrients feed the weeds"]
    if low:
        tips += ["check that inlet channels and storm drains are not blocked or diverted",
                 "look for draining, breached bunds or works and report them to the lake authority (BBMP / BDA / LDA)"]
        if not a.get("interpretation"):
            tips.append("consider desilting so the lake can hold more water")
    got = _built_change(lake)
    if got and got[0] >= 0.5:
        tips.append("protect the shoreline buffer from new construction and debris dumping")
    if kind == "normal_too_small":
        tips.append("make sure the dry lake bed is not filled in, built on or used for dumping")
    if not tips:
        tips = ["keep inlet channels clean", "stop garbage and debris dumping along the shore",
                "keep watching it here for sudden drops"]
    state = {"persistent_degradation": "has had much less water than usual for a while",
             "below_seasonal_normal": "has less water than usual for the season",
             "normal_for_season": "is in normal condition for the season",
             "above_seasonal_normal": "is fuller than usual for the season",
             "normal_too_small": "usually holds very little open water"}.get(kind, "has limited data")
    return (f"{lake['name']} {state}. What could help: " + "; ".join(tips[:4]) + ". "
            "These are suggestions based on the satellite data, not confirmed causes.")


def compare(l1, l2):
    def one(lake):
        a = la.anomaly(lake["id"])
        if a.get("observed_water_ha") is None:
            return f"{lake['name']}: no clear measurement yet"
        s = f"{lake['name']}: {a['observed_water_ha']:.1f} ha of open water"
        if a.get("deficit_fraction") is not None:
            d = a["deficit_fraction"]
            s += f", {abs(d) * 100:.0f}% {'below' if d > 0 else 'above'} its usual {a['expected_water_ha']:.0f} ha"
        if a.get("interpretation"):
            s += ", with weeds or plants covering part of it"
        return s
    return "Comparing the latest clear images. " + ". ".join([one(l1), one(l2)]) + "."


GLOSSARY = {
    ("hectare", " ha "): "A hectare (ha) is 10,000 square metres, roughly the size of one and a half football pitches.",
    ("normal for the season", "seasonal normal", "normal"): (
        "'Normal for the season' is how much open water a lake usually holds in the same months of other years. "
        "Each lake is compared with its own normal, so a naturally small lake is not marked as bad."),
    ("shortfall", "deficit"): "The shortfall is how much less water a lake has than its normal for the season. "
                              "15% or more less is marked 'below normal'.",
    ("persistent degradation",): "Persistent degradation means the lake was well below its normal on several "
                                 "images in a row, so it is a lasting problem, not a one-off dry spell.",
    ("change point",): "The change point is the year from which a lake's dry-season water level shifted to a "
                       "clearly different level and stayed there.",
    ("change event", "event"): "A change event is a jump or drop in a lake's water that the rain that fell cannot "
                               "explain, for example draining, a sluice being opened, weeds spreading or sewage flowing in.",
    ("sigma", "σ"): "σ (sigma) is the normal day-to-day 'noise' in a lake's measurement. A change of 3σ or more is far "
                    "outside normal and gets flagged.",
    ("buffer",): "The buffer is the protected strip of land around a lake's shore (0-30 m in Karnataka). "
                 "Buildings appearing there are a sign of encroachment.",
    ("ndwi", "mndwi", "water index"): "The water index (MNDWI) compares green and shortwave-infrared light. Water "
                                       "scores high, land and plants score low, which is how water is counted.",
    ("ndvi", "greenness"): "NDVI is a greenness score from red and near-infrared light. Living plants score high.",
    ("sentinel",): "Sentinel-2 is a free European satellite that photographs Bengaluru every few days at 10 m detail.",
    ("u-net", "unet", "land-cover model", "ai model"): (
        "The U-Net is the AI model that labels every pixel around a lake as water, vegetation, bare land or built-up."),
    ("grad-cam", "gradcam"): "Grad-CAM is a heat map showing which parts of the image the AI model looked at most.",
    ("shap",): "SHAP splits the AI model's decision into how much each satellite input pushed it up or down.",
    ("occlusion",): "Occlusion hides one satellite input at a time and counts how many pixels change label, "
                    "showing which inputs the AI model depends on.",
    ("xai", "explainab"): "XAI (explainable AI) means showing why the system gave a result, not just the result.",
    ("turbidity", "ndti"): "Turbidity is how murky the water is. From the satellite it is read as NDTI, which "
                           "compares red and green light: murky, muddy water reflects more red.",
    ("cdom",): "CDOM (coloured dissolved organic matter) is dissolved material from decaying plants or sewage that "
               "makes water look brown or yellow. The satellite reads it from the green-to-blue colour ratio.",
    ("suspended sediment", "ssc"): "Suspended sediment (SSC) is mud and silt floating in the water. More of it makes "
                                   "the water reflect more red light.",
    ("chlorophyll",): "Chlorophyll-a is the green pigment in algae. High values (read as NDCI from red-edge light) "
                      "suggest an algal bloom, usually fed by sewage nutrients.",
    ("bbmp",): "BBMP (Bruhat Bengaluru Mahanagara Palike) is Bengaluru's city corporation area, about 717 sq km. "
               "Many lakes, like those around Hoskote, lie outside it.",
    ("watershed", "catchment"): "A watershed (catchment) is the land that drains into the same stream or chain of "
                                "lakes. Bengaluru's lakes are linked in chains along such valleys.",
    ("claws",): "CLaWS is Chanakya University's Lake Watch System, which monitors the water quality of 3,500+ lakes "
                "around Hoskote from satellites. AquaRevive reports the same four indicators for any lake you ask about.",
    ("desilt",): "Desilting means digging out mud that has settled on the lake bed, so the lake can hold more water again.",
    ("sluice",): "A sluice is a gate in the lake's bund that can be opened to let water out.",
    ("hyacinth",): "Water hyacinth is a fast-spreading floating weed. It thrives on sewage and can cover a whole lake.",
    ("pre-monsoon", "dry season"): "Pre-monsoon means February to May, the driest part of the year, when lakes are lowest.",
    ("outline",): "The outline is the lake's full mapped boundary from OpenStreetMap: the most water it could hold.",
    ("priority score", "priority"): "The priority score (0-100) ranks which lakes need attention first, combining how far "
                                    "below normal a lake is, how long it has been so, and its size.",
}
DEFINE = re.compile(r"\b(what (is|are|does|do)|meaning of|mean by|define|explain|what's)\b", re.I)


def glossary(message):
    t = f" {message.lower()} "
    if not DEFINE.search(t):
        return None
    for keys, text in GLOSSARY.items():
        if any(k in t for k in keys):
            return text
    return None


HELP = ("I can look up ANY waterbody, in any watershed and outside the BBMP boundary: ask 'How is <name> "
        "lake?', click a lake on the map, or ask about 'this map view'. I measure it live from Sentinel-2: open "
        "water vs its own normal for the season, weeds, and water quality (turbidity, sediment, CDOM, chlorophyll-a). "
        "For the well-known Bengaluru lakes I can also tell you: how much water it has now, how much is covered by "
        "plants or weeds, what changed over the years, sudden changes the rain can't explain, the land around it, "
        "and what could help it. I can also compare two lakes and explain terms like 'buffer' or 'change event'. ")


METHOD = ("Every few days the Sentinel-2 satellite photographs Bengaluru. For each lake we count the pixels that "
          "look like water inside its outline, skip cloudy days, and compare with the same season in other "
          "years. If water changes in a way the rain can't explain, we flag it.")


# ---------------------------------------------------------------- added: any waterbody (beyond BBMP)
LAKEISH = r"(?:lake|kere|kerre|tank|katte|kunte|pond|reservoir|amanikere|amani kere)"
AREA = re.compile(r"\b(this|the|current|my) (area|view|map view|watershed|region|map|catchment)\b|around here|"
                  r"\bnearby\b|\bin view\b|\bvisible\b|on the map|\bhere\b.*\blakes\b|\blakes\b.*\bhere\b", re.I)
HERE = re.compile(r"\b(this|that|selected|clicked) (lake|waterbody|water body|one|tank|kere|pond)\b|"
                  r"\b(it|its|there|here)\b", re.I)
STOP = set("""how is are was the a an of in at on to for about what whats what's tell me show give status condition
    current now today water quality level health plants weeds it please and any there doing like latest live check
    turbidity chlorophyll algae cdom sediment ssc polluted pollution murky dirty clean much
    where located location find which tell more info details exactly""".split())


def _place_name(message):
    """The waterbody the user names, e.g. 'How is Bettakote Amani Kere?' -> 'Bettakote Amani Kere'."""
    m = re.search(r"((?:[A-Za-z][\w'.-]*\s+){0,3}?[A-Za-z][\w'.-]*)\s+(" + LAKEISH + r")\b", message, re.I)
    if m:
        words = [w for w in m.group(1).split() if w.lower() not in STOP]
        if words:
            return " ".join(words) + " " + m.group(2)
    words = [w for w in re.findall(r"[A-Za-z][\w'.-]+", message) if w.lower() not in STOP]
    return " ".join(words[:4]) if words else None


# "lakes in Hoskote taluk", "which tanks near Devanahalli are below normal?"
PLACE_AREA = re.compile(r"\b(?:lakes|tanks|keres|kere|ponds|waterbodies|water bodies|reservoirs)\b.*?"
                        r"\b(?:in|around|near|at)\s+(?!this\b|that\b|the map\b|my\b|view\b|here\b|general\b)"
                        r"([A-Za-z][\w .'-]{2,60})", re.I)
CITYWIDE = re.compile(r"^(?:bengaluru|bangalore|bbmp|the city|city|karnataka|india|total|all)\b", re.I)
# an area question that wants status, not just a list -> measure the biggest live
STATUSY = re.compile(r"below|normal|attention|status|condition|how are|doing|dry|drain|degrad|worst|"
                     r"health|shrink|losing|weed|quality|state of", re.I)
BELOW_Q = re.compile(r"below|attention|worst|dry|drain|degrad|shrink|losing|bad", re.I)
THESE = re.compile(r"\b(?:of|among|in) (?:these|them|those)\b|\bthese (?:lakes|tanks|waterbodies|ones)\b", re.I)
CLICKED = re.compile(r"\b(this|selected|clicked) (lake|waterbody|water body|tank|kere|pond)\b", re.I)


def _area_name(raw):
    """'Hoskote taluk are below normal?' -> 'Hoskote'."""
    name = re.split(r"\s+(?:are|is|that|which|with|below|need|needs|have|has|doing|look|now|today)\b|[,?.!]",
                    raw, flags=re.I)[0]
    name = re.sub(r"\s+(?:taluk|taluka|hobli|district|village|town|area|region|watershed|side|city)\s*$", "",
                  name.strip(), flags=re.I)
    return name.strip()


def area_answer(message):
    """Waterbodies around a named place (village / town / taluk, anywhere in Karnataka), or None."""
    from . import anywhere as aw
    m = PLACE_AREA.search(message)
    if not m:
        return None
    name = _area_name(m.group(1))
    if len(name) < 3 or CITYWIDE.match(name):
        return None
    area = aw.find_area(name)
    if area is None:
        return None
    measure = bool(STATUSY.search(message))
    _, text = aw.area_overview(area["bbox"], measure=measure,
                               only="below" if BELOW_Q.search(message) else None, where_name=area["name"])
    return {"answer": text, "lake_ids": [], "topic": "area", "link": None, "area": area, "measured": measure}


def _place_info(st):
    return {"osm": st["osm"], "name": st["name"], "lat": st["lat"], "lon": st["lon"],
            "lake_id": st.get("lake_id"), "featured": st.get("featured")}


def _explore_reply(st, topic):
    from . import anywhere as aw
    if topic == "quality" and st.get("status") != "no_measurements":
        return aw.quality_text(st)
    text = st["summary"]
    if topic in ("events", "history", "rain", "land") and not st.get("featured"):
        text += (" Year-by-year history, change events and land analysis are prepared only for the 35 "
                 "tracked lakes; for this one I measure the live status.")
    return text


def explore_answer(message, topic, context, lakes):
    """Answer for a waterbody or map area beyond the tracked lakes, or None if not applicable."""
    from . import anywhere as aw
    ctx_map = context.get("map") or {}
    # 1. "which of these are below normal?" -> the area named just before
    last_area = context.get("area")
    if not lakes and last_area and THESE.search(message):
        _, text = aw.area_overview(last_area["bbox"], measure=True,
                                   only="below" if BELOW_Q.search(message) else None, where_name=last_area["name"])
        return {"answer": text, "lake_ids": [], "topic": "area", "link": None, "area": last_area, "measured": True}
    # 2. "lakes in this area / watershed / map view"
    if not lakes and (AREA.search(message) or THESE.search(message)):
        if not ctx_map.get("bbox"):
            return {"answer": "Open the map on the Lakes page and move or zoom it to the area (any watershed, "
                              "inside or outside BBMP), then ask me again.", "lake_ids": [], "topic": "area", "link": None}
        measure = bool(STATUSY.search(message))
        _, text = aw.area_overview(ctx_map["bbox"], measure=measure,
                                   only="below" if BELOW_Q.search(message) else None)
        return {"answer": text, "lake_ids": [], "topic": "area", "link": None, "measured": measure}
    # 2. a tracked lake + water quality -> measured live as well
    if lakes and topic == "quality":
        lake = lakes[0]
        st = aw.live_status_for_lake(lake)
        return {"answer": _explore_reply(st, "quality"), "lake_ids": [lake["id"]], "topic": "quality",
                "link": {"lake_id": lake["id"], "tab": None}, "place": _place_info(st)}
    if lakes:
        return None
    # 3. the lake clicked on the map, or the one we just talked about
    target = None
    selected, last = ctx_map.get("selected"), context.get("place")
    if HERE.search(message) and (selected or last):
        target = (selected or last)["osm"]
    # 4. a named waterbody anywhere around Bengaluru
    asks_lake = bool(re.search(r"\b" + LAKEISH + r"\b", message, re.I)) and not re.search(
        r"\b(lakes|tanks|all|which|many)\b", message, re.I)
    if target is None and (asks_lake or topic in ("status", "quality", "plants")):
        name = _place_name(message)
        found = aw.search_place(name) if name else None
        if found is None and name and not re.search(LAKEISH + r"\s*$", name, re.I):
            found = aw.search_place(name + " lake")
        if found is None:
            if asks_lake and name:
                return {"answer": f"I could not find a waterbody called '{name}' on OpenStreetMap in Karnataka. "
                                  "Try another spelling, or zoom the map to it and click it.",
                        "lake_ids": [], "topic": "explore", "link": None}
            return None
        target = found["properties"]["osm"]
    if target is None:
        return None
    # one of the project's tracked lakes (clicked, or found by another spelling): answer from its
    # full history, so the numbers match its lake page; only water quality needs a live look
    known = aw._known().get(target) or {}
    if known.get("featured") and topic != "quality" and la._lake_by_id(known["lake_id"]):
        return {"_tracked": known["lake_id"]}
    st = aw.live_status(target)
    featured = bool(st.get("featured") and st.get("lake_id"))
    return {"answer": _explore_reply(st, topic), "lake_ids": [st["lake_id"]] if featured else [],
            "topic": "quality" if topic == "quality" else "explore",
            "link": {"lake_id": st["lake_id"], "tab": None} if featured else None, "place": _place_info(st)}


# ---------------------------------------------------------------- main
def grounded_answer(message, context=None):
    """Rule-based answer. -> {answer, lake_ids, topic, link}; context = {lake_ids, topic}."""
    message = (message or "").strip()[:300]
    context = context or {}
    if re.match(r"^\s*(hi|hello|hey|namaste|namaskara)\b", message, re.I):
        return {"answer": "Hello! Ask me about any lake or tank, in Bengaluru or outside it. " + EXAMPLES,
                "lake_ids": [], "topic": None, "link": None}
    # added: waterbodies around a named place, in any watershed / outside BBMP. Before lake-name
    # matching, so 'lakes in Hoskote taluk' is the taluk, not Hosakote lake.
    try:
        got = area_answer(message)
    except Exception as err:                         # noqa: BLE001 - network trouble: say so
        got = {"answer": f"I could not look up that area right now ({err}). Please try again shortly.",
               "lake_ids": [], "topic": "area", "link": None}
    if got:
        return got
    lakes = find_lakes(message)
    topic = find_topic(message)
    year = find_year(message)
    # added: thanks, help, glossary, two-lake comparison, plants/advice/land without a lake
    if re.match(r"^\s*(thanks|thank you|thx|ok|okay|great|nice|cool)\b", message, re.I) and not lakes:
        return {"answer": "You're welcome! Ask me about another lake any time. " + EXAMPLES,
                "lake_ids": [], "topic": None, "link": None}
    if re.match(r"^\s*(help|what can you (do|tell)|what do you know|who are you)\b", message, re.I) and not lakes:
        return {"answer": HELP + EXAMPLES, "lake_ids": [], "topic": None, "link": None}
    if not lakes and glossary(message):
        return {"answer": glossary(message), "lake_ids": [], "topic": "glossary", "link": None}
    if topic == "plants" and re.search(r"clear|remov|cleaned|cut", message, re.I):
        topic = "events"
    if len(lakes) >= 2 and re.search(r"compar|\bvs\b|versus|\bor\b|better|worse|differ", message, re.I):
        return {"answer": compare(lakes[0], lakes[1]), "lake_ids": [l["id"] for l in lakes[:2]],
                "topic": "status", "link": {"lake_id": lakes[0]["id"], "tab": None}}
    general = not lakes and topic in ("plants", "advice", "land") and (
        not context.get("lake_ids") or re.search(r"\blakes\b|\ball\b|\bany lake|\bwhich\b|\bin general\b", message, re.I))
    if general:
        if topic == "plants":
            weedy = [i["name"] for i in la.rank()["items"] if (la.lake_status(la._lake_by_id(i["lake_id"])) or {}).get("interpretation")]
            reply = ("Lakes where plants or weeds have replaced open water: " + ", ".join(weedy) + "."
                     if weedy else "No lake currently shows open water replaced by plants.")
        elif topic == "advice":
            reply = ("In general, lakes are protected by stopping untreated sewage, clearing floating weeds early, "
                     "keeping inlet channels open, desilting, and keeping the shoreline buffer free of construction "
                     "and dumping. Tell me a lake name (e.g. 'What can help Bellandur?') for advice based on its data.")
        else:
            reply = "Which lake? For example: 'Land around Bellandur' or 'Is there construction near Hebbal?'"
        return {"answer": reply, "lake_ids": [], "topic": topic, "link": None}
    # follow-up ("what about 2021?", "and the rain?") -> same lake, same topic
    # (a lake just clicked on the map wins over the one talked about before)
    clicked = (context.get("map") or {}).get("selected") and CLICKED.search(message)
    follow_up = (not lakes and not clicked and context.get("lake_ids") and topic not in ("priority", "overview", "accuracy", "method")
                 and (year or re.match(r"^\s*(and|what about|how about|then|also)\b", message, re.I)
                      # added: "what can help it?", "any weeds there?"
                      or re.search(r"\b(it|its|this lake|that lake|there|the lake)\b", message, re.I)))
    if follow_up:                                    # "what about 2023?" -> same lake, same topic
        lakes = [la._lake_by_id(i) for i in context["lake_ids"] if la._lake_by_id(i)]
        topic = topic or context.get("topic")
    # added: any waterbody beyond the tracked lakes (other watersheds, outside BBMP), the lake
    # clicked on the map, the current map view, and live water quality
    if (topic not in ("method", "accuracy", "priority", "overview") or AREA.search(message)
            or THESE.search(message)):
        try:
            got = explore_answer(message, topic, context, lakes)
        except Exception as err:                     # noqa: BLE001 - network trouble: say so, don't crash
            got = {"answer": f"I could not measure that waterbody live right now ({err}). Please try again shortly.",
                   "lake_ids": [], "topic": "explore", "link": None}
        if got and got.get("_tracked"):
            lakes = [la._lake_by_id(got["_tracked"])]
            topic = topic if topic in ("events", "history", "rain", "plants", "advice", "land") else "status"
        elif got:
            return got
    if topic == "method":
        reply = METHOD
    elif topic == "accuracy":
        reply = accuracy()
    elif topic == "priority" and not lakes:
        reply = priority()
    elif not lakes:
        if topic in ("overview", "events", "status"):
            reply = overview()
        else:
            return {"answer": "I can only answer questions about lakes and waterbodies around Bengaluru. " + EXAMPLES,
                    "lake_ids": [], "topic": None, "link": None}
    else:
        topic = topic if topic in ("events", "history", "rain", "plants", "advice", "land") else ("history" if year else "status")
        fn = {"status": status, "events": lambda l: events(l, year),
              "history": lambda l: history(l, year), "rain": lambda l: rain(l, year),
              "plants": plants, "advice": advice, "land": land}[topic]
        reply = " ".join(fn(lake) for lake in lakes[:2])
    tab = {"events": "events", "history": "trends", "rain": "trends", "accuracy": "accuracy", "land": "land"}.get(topic)
    link = {"lake_id": lakes[0]["id"], "tab": tab} if lakes else None
    return {"answer": reply, "lake_ids": [l["id"] for l in lakes], "topic": topic, "link": link}


# ---------------------------------------------------------------- shared with the AI chatbot (agent_chat.py)
def list_lakes(_args=None):
    return ", ".join(sorted(l["name"] for l in la._load_lakes() if l.get("name")))


NUM = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)?")


def _numbers(text):
    return {float(n.replace(",", "")) for n in NUM.findall(text)}


def numbers_ok(reply, evidence):
    """Every number in the reply must appear in the evidence (allowing rounding)."""
    allowed = _numbers(evidence)
    for n in _numbers(reply):
        if n in allowed or (n.is_integer() and n <= 10):
            continue
        if any(abs(n - a) <= 0.51 and round(a) == n for a in allowed) or \
                any(abs(n - a) < 0.051 for a in allowed):
            continue
        return False
    return True


def answer(message, context=None, history=None):
    """Main entry; adds the lake names and suggested next questions (added for the chat UI)."""
    return _decorate(_answer(message, context, history))


def answer_stream(message, context=None, history=None):
    """Streamed answer: yields {"type": "status"|"delta"|"reset"|"done"} events; "done" has the full
    result (with follow-up questions). Falls back to the rule-based answer if the model is not there."""
    from . import agent_chat
    if (message or "").strip() and agent_chat.model_available():
        try:
            for ev in agent_chat.answer_events(message, context, history):
                if ev["type"] != "done":
                    yield ev
                elif ev["result"] and ev["result"].get("answer"):
                    yield {"type": "done", "result": _decorate(ev["result"])}
                    return
                else:
                    break
            yield {"type": "reset"}
        except Exception:                              # noqa: BLE001 - never fail the user
            yield {"type": "reset"}
    yield {"type": "done", "result": _decorate({**grounded_answer(message, context), "mode": "grounded"})}


def _decorate(out):
    names = [la._lake_by_id(i)["name"] for i in out.get("lake_ids", []) if la._lake_by_id(i)]
    out["lake_names"] = names
    if out.get("place") and not out["place"].get("featured"):
        n = out["place"]["name"]
        out["follow_ups"] = [f"Water quality of {n}" if out.get("topic") != "quality" else f"How is {n}?",
                             "Waterbodies in this map view", "What is CDOM?"]
    elif out.get("topic") == "area":
        out["follow_ups"] = (["How is this lake?", "Water quality of this lake", "What is turbidity?"]
                             if out.get("measured") else
                             ["Which of these are below normal?", "How is this lake?", "What is a watershed?"])
    elif names and out.get("topic") == "quality":
        n = re.sub(r"\s+(Lake|lake|Kere|Tank)$", "", names[0])
        out["follow_ups"] = [f"How is {n}?", f"What can help {n}?", "What is chlorophyll-a?"]
    elif names:
        n = re.sub(r"\s+(Lake|lake|Kere|Tank)$", "", names[0])
        nxt = {"status": [f"Plants at {n}", f"What can help {n}?", f"{n} over the years"],
               "plants": [f"What can help {n}?", f"Was {n} drained?", f"{n} over the years"],
               "advice": [f"Land around {n}", f"Plants at {n}", f"How is {n}?"],
               "land": [f"What can help {n}?", f"How is {n}?", f"Plants at {n}"],
               "events": [f"Rain at {n}", f"What can help {n}?", f"How is {n}?"],
               "history": [f"Was {n} drained?", f"Plants at {n}", f"What can help {n}?"],
               "rain": [f"Was {n} drained?", f"{n} over the years", f"How is {n}?"]}
        out["follow_ups"] = nxt.get(out.get("topic"), [f"How is {n}?", f"What can help {n}?", f"Plants at {n}"])
    else:
        out["follow_ups"] = ["Which lakes need attention?", "What is a change event?", "How is Bellandur?"]
    return out


def _answer(message, context=None, history=None):
    """The AI chatbot (agent_chat.py, a local model that looks facts up with tools) writes the answer;
    these rule-based answers are only the fallback when the model is not running or fails."""
    from . import agent_chat
    if (message or "").strip() and agent_chat.model_available():
        try:
            out = agent_chat.answer(message, context, history)
        except Exception:                              # noqa: BLE001 - never fail the user
            out = None
        if out and out.get("answer"):
            return out
    return {**grounded_answer(message, context), "mode": "grounded"}
