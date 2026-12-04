"""Any waterbody, anywhere: live status for lakes the project has not measured yet.

The rest of AquaRevive follows 35 well-known lakes inside Bengaluru, measured in
advance. This module lets the map and the chatbot go beyond that, to any watershed
and outside the BBMP boundary (for example the peri-urban Hoskote watersheds that
Chanakya University's CLaWS covers):

  1. FIND - waterbody outlines come live from OpenStreetMap (Overpass) for the
     map view, a clicked point, or a place name (Nominatim). Cached on disk.
  2. MEASURE - the same open-water method as the rest of the project
     (scripts/lakewater.py: MNDWI + Otsu threshold inside the outline, clouds
     skipped) on the newest clear Sentinel-2 image (AWS Earth Search archive).
  3. STATUS - the same image season in up to 4 earlier years gives the lake's own
     normal; 15% or more below it = below normal (same rule as lake_analytics).
  4. WATER QUALITY - the four indicators CLaWS reports, as satellite indices over
     the open-water pixels (shoreline pixel removed):
       turbidity           NDTI = (red - green) / (red + green)
       suspended sediment  red reflectance (B04)
       CDOM                green / blue ratio (B03 / B02)
       max chlorophyll-a   NDCI = (rededge1 - red) / (rededge1 + red), 90th percentile
     These are RELATIVE indices, not calibrated concentrations (no field samples).

Everything is computed on request (20-60 s the first time) and cached.
"""

import datetime as dt
import json
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import lake_analytics as la

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "reports" / "anywhere"
OVERPASS = ["https://overpass-api.de/api/interpreter",          # mirrors, tried in turn
            "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
            "https://overpass.kumi.systems/api/interpreter",
            "https://overpass.private.coffee/api/interpreter"]
BBMP_PATH = la.LAKES_PATH.parent / "bbmp_boundary.geojson"   # OSM relation 7902476 (717 km2)
REGION_PATH = la.LAKES_PATH.parent / "region_waterbodies.geojson"   # scripts/fetch_region_waterbodies.py
NOMINATIM = "https://nominatim.openstreetmap.org"
AGENT = "AquaRevive-lake-explorer/1.0"
# Greater Bengaluru region (urban + rural districts, Hoskote, Anekal, ...) for name search
REGION_VIEWBOX = (77.0, 13.6, 78.4, 12.4)            # west, north, east, south
KARNATAKA_VIEWBOX = (74.0, 18.5, 78.6, 11.5)         # fallback: anywhere in the state
AREA_HALF_DEG = 0.07         # a named place (village, town, taluk) -> this box around it (~15 km)
MEASURE_TOP = 6              # an area question measures this many of its biggest waterbodies live
MAX_VIEW_DEG = 0.30          # bigger map views: ask to zoom in (Overpass load)
MIN_HA = 0.5                 # smaller water shapes are too small for 10 m pixels
STATUS_TTL_H = 24            # re-measure after this many hours
RECENT_DAYS = 150            # look this far back for the newest clear image
BASE_YEARS = 4               # earlier years used for the lake's own normal
SEASON_DAYS = 45             # +- days around the same date in earlier years
MAX_CLOUD = 40.0
BELOW = la.BELOW_FRACTION    # 0.15, same rule as the featured lakes
MIN_NORMAL_HA = 1.0          # under this the lake is too small/dry to judge
SMALL_PX = 100

_lock = threading.Lock()
_mem = {}


# ------------------------------------------------------------------ helpers
def _lw():
    from .imagery import _lw as lw
    return lw()


def _get_json(url, data=None, timeout=60):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _cache_path(kind, key):
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in key)
    path = CACHE / kind / f"{safe}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _read_cache(kind, key, max_age_h=None):
    path = _cache_path(kind, key)
    if not path.exists():
        return None
    if max_age_h is not None and time.time() - path.stat().st_mtime > max_age_h * 3600:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return None


def _write_cache(kind, key, data):
    _cache_path(kind, key).write_text(json.dumps(data), encoding="utf-8")


def _when(d):
    d = dt.date.fromisoformat(d)
    return f"{d.day} {d.strftime('%b %Y')}"


# ------------------------------------------------------------------ 1. find
def _overpass(bbox):
    """OSM water polygons in (south, west, north, east). Cached per rounded box."""
    s, w, n, e = (round(v, 3) for v in bbox)
    key = f"{s}_{w}_{n}_{e}"
    cached = _read_cache("osm", key, max_age_h=24 * 30)
    if cached is not None:
        return cached
    area = f"({s},{w},{n},{e})"
    query = ("[out:json][timeout:60];(" + "".join(
        f'{t}["{k}"="{v}"]{area};' for t in ("way", "relation")
        for k, v in (("natural", "water"), ("landuse", "reservoir"))) + ");out geom;")
    body = urllib.parse.urlencode({"data": query}).encode()
    last = None
    for url in OVERPASS:
        try:
            data = _get_json(url, body, timeout=45)
            break
        except Exception as err:                        # noqa: BLE001 - try the mirror
            last = err
    else:
        raise RuntimeError(f"OpenStreetMap (Overpass) is not reachable: {last}")
    _lw()                                               # puts scripts/ on sys.path
    from fetch_lake_outlines import build_records       # same parsing as the project's outlines
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        records = build_records(data, MIN_HA)
    out = [{"osm": r["osm"], "name": r["name"], "area_ha": round(r["area_ha"], 2),
            "geometry": r["ll"].__geo_interface__} for r in records]
    _write_cache("osm", key, out)
    return out


def _region():
    """(snwe box, records, STRtree) of the saved region file, or None."""
    if "region" not in _mem:
        _mem["region"] = None
        if REGION_PATH.exists():
            from shapely.geometry import shape
            from shapely.strtree import STRtree
            data = json.loads(REGION_PATH.read_text(encoding="utf-8"))
            recs = [{"osm": f["properties"]["osm"], "name": f["properties"]["name"],
                     "area_ha": f["properties"]["area_ha"], "geometry": f["geometry"]} for f in data["features"]]
            geoms = [shape(r["geometry"]) for r in recs]
            _mem["region"] = (data["bbox_snwe"], recs, geoms, STRtree(geoms))
    return _mem["region"]


def _records(snwe):
    """Waterbody records in a (south, west, north, east) box: saved region file, else OpenStreetMap live."""
    reg = _region()
    s, w, n, e = snwe
    if reg:
        (rs, rw, rn, re_), recs, geoms, tree = reg
        if s >= rs and w >= rw and n <= rn and e <= re_:
            from shapely.geometry import box
            q = box(w, s, e, n)
            return [recs[i] for i in tree.query(q) if geoms[i].intersects(q)]
    return _overpass(snwe)


def _known():
    """OSM id -> project lake (all 688 Bengaluru outlines, and which are featured)."""
    if "known" not in _mem:
        featured = la.featured_ids()
        known = {}
        if la.LAKES_PATH.exists():
            for f in json.loads(la.LAKES_PATH.read_text(encoding="utf-8"))["features"]:
                p = f["properties"]
                known[p.get("osm")] = {"lake_id": p["id"],
                                       "featured": featured is None or p["id"] in featured}
        _mem["known"] = known
    return _mem["known"]


def _feature(rec):
    from shapely.geometry import shape
    geom = shape(rec["geometry"])
    c = geom.representative_point()
    x0, y0, x1, y1 = geom.bounds
    k = _known().get(rec["osm"], {})
    cached = _read_cache("status", rec["osm"])
    return {"type": "Feature", "geometry": rec["geometry"], "properties": {
        "osm": rec["osm"], "name": rec["name"] or "Unnamed waterbody", "area_ha": rec["area_ha"],
        "lat": round(c.y, 6), "lon": round(c.x, 6), "bbox": [x0, y0, x1, y1],
        "lake_id": k.get("lake_id"), "featured": bool(k.get("featured")),
        "status": cached.get("status") if cached else None,
        "bbmp": inside_bbmp(c.y, c.x)}}


def _remember(recs):
    for r in recs:
        _mem.setdefault("osm_geom", {})[r["osm"]] = r


def waterbodies_in_view(bbox):
    """bbox = [west, south, east, north] -> GeoJSON of every waterbody in it."""
    w, s, e, n = bbox
    if (e - w) > MAX_VIEW_DEG or (n - s) > MAX_VIEW_DEG:
        return {"type": "FeatureCollection", "features": [], "too_big": True,
                "note": "Zoom in to see every waterbody in this area."}
    # snap to a 0.05 degree grid so panning re-uses cached boxes
    g = 0.05
    s0, w0 = np.floor(s / g) * g, np.floor(w / g) * g
    n0, e0 = np.ceil(n / g) * g, np.ceil(e / g) * g
    recs = _records((s0, w0, n0, e0))
    _remember(recs)
    feats = [_feature(r) for r in recs]
    return {"type": "FeatureCollection", "features": feats, "too_big": False}


def waterbody_at(lat, lon, reach_m=600, largest=False):
    """The waterbody containing (lat, lon), or the nearest one within reach_m
    (largest=True: the biggest one within reach_m)."""
    from shapely.geometry import Point, shape
    d = max(0.02, reach_m / 111_000 + 0.005)            # search box at least as wide as the reach
    recs = _records((lat - d, lon - d, lat + d, lon + d))
    _remember(recs)
    p = Point(lon, lat)
    best, best_d = None, None
    for r in recs:
        dist = shape(r["geometry"]).distance(p) * 111_000
        if largest:
            if dist <= reach_m and (best is None or r["area_ha"] > best["area_ha"]):
                best, best_d = r, dist
        elif best_d is None or dist < best_d:
            best, best_d = r, dist
    if best is None or best_d > reach_m:
        return None
    return _feature(best)


def _geom_of(osm):
    rec = _mem.get("osm_geom", {}).get(osm)
    if rec:
        return rec
    stored = _read_cache("geom", osm)
    if stored:
        return stored
    reg = _region()                                     # e.g. a name search answered from its cache
    if reg:
        if "by_osm" not in _mem:
            _mem["by_osm"] = {r["osm"]: r for r in reg[1]}
        rec = _mem["by_osm"].get(osm)
        if rec:
            _remember([rec])
            return rec
    return None


def _nominatim_get(path, params):
    """Nominatim, at most 1 request per second across all threads (its usage policy)."""
    with _lock:
        wait = 1.05 - (time.time() - _mem.get("nominatim_t", 0))
        if wait > 0:
            time.sleep(wait)
        _mem["nominatim_t"] = time.time()
    return _get_json(f"{NOMINATIM}/{path}?" + urllib.parse.urlencode(params), timeout=20)


def _nominatim(q, viewbox=REGION_VIEWBOX):
    w, n, e, s_ = viewbox
    return _nominatim_get("search", {"q": q, "format": "jsonv2", "limit": 8,
                                     "viewbox": f"{w},{n},{e},{s_}", "bounded": 1})


def _is_water(h):
    return h.get("category") in ("natural", "water", "landuse") and h.get("type") in (
        "water", "lake", "reservoir", "pond", "basin")


def _norm_name(s):
    """'Kolar Amanikere' -> 'kolaramanikere'; lake / tank / kere spellings made the same."""
    import re
    s = re.sub(r"\b(lake|tank|kerre|keri)\b", "kere", (s or "").lower())
    return re.sub(r"[^a-z]", "", s)


def _local_name_match(text, cutoff=0.82):
    """The best spelling match among the named waterbodies of the saved region file, or None.
    Local names are spelt many ways ('Kolar Amanikere' is 'Kolaramma Kere' on OpenStreetMap)."""
    import difflib
    reg = _region()
    if not reg:
        return None
    recs = reg[1]
    if "names" not in _mem:
        names = {}
        for r in recs:
            if r["name"]:
                k = _norm_name(r["name"])
                if k and (k not in names or r["area_ha"] > names[k]["area_ha"]):
                    names[k] = r                         # same name twice: the bigger one
        _mem["names"] = names
    key = _norm_name(text)
    if "kere" not in key:
        key += "kere"
    hit = difflib.get_close_matches(key, list(_mem["names"]), n=1, cutoff=cutoff)
    if not hit:
        return None
    rec = _mem["names"][hit[0]]
    _remember([rec])
    return _feature(rec)


def search_place(text):
    """A waterbody by name anywhere around Bengaluru (Nominatim + Overpass), or None.

    Local names vary ('Bettakote Amani Kere' is 'Bettakote Lake' on OSM), so simpler
    spellings are tried too, and finally the village of that name (its nearest lake)."""
    import re
    text = (text or "").strip()
    if len(text) < 3:
        return None
    cached = _read_cache("search", text.lower(), max_age_h=24 * 30)
    if cached is not None:
        return cached or None
    local = _local_name_match(text)                     # offline, tolerant of local spellings
    if local:
        _write_cache("search", text.lower(), local)
        return local
    core = re.sub(r"\b(amani|doddakere|dodda|chikka|kere|kerre|lake|tank|katte|kunte|pond|reservoir)\b", " ",
                  text, flags=re.I)
    core = " ".join(core.split())
    tries = list(dict.fromkeys(t for t in (text, f"{core} lake", f"{core} kere", f"{core} tank") if t.strip()))
    found = None
    try:
        # greater Bengaluru first, then the rest of Karnataka (e.g. Markonahalli, Kolar, Tumakuru)
        for box in (REGION_VIEWBOX, KARNATAKA_VIEWBOX):
            for q in tries:
                hits = [h for h in _nominatim(q, box) if _is_water(h)]
                for h in hits[:3]:
                    found = waterbody_at(float(h["lat"]), float(h["lon"]), reach_m=300)
                    if found:
                        break
                if found:
                    break
            if found is None and core:
                # a village / place of that name (reservoirs are often mapped only as their village,
                # e.g. Markonahalli): its biggest waterbody nearby
                reach = 1500 if box is REGION_VIEWBOX else 3000
                for h in _nominatim(core, box)[:2]:
                    found = waterbody_at(float(h["lat"]), float(h["lon"]), reach_m=reach, largest=True)
                    if found:
                        break
            if found:
                break
    except Exception:                                   # noqa: BLE001 - offline: no match
        return None
    _write_cache("search", text.lower(), found or {})
    return found


def place_name(lat, lon):
    """Village / taluk / district of a point (Nominatim reverse), cached."""
    key = f"{round(lat, 3)}_{round(lon, 3)}"
    cached = _read_cache("place", key)
    if cached is not None:
        return cached
    try:
        r = _nominatim_get("reverse", {"lat": lat, "lon": lon, "format": "jsonv2", "zoom": 14})
        a = r.get("address", {})
        out = {"locality": a.get("village") or a.get("suburb") or a.get("town") or a.get("city_district")
               or a.get("neighbourhood"),
               "taluk": a.get("county") or a.get("state_district"),
               "district": a.get("state_district") or a.get("county")}
    except Exception:                                   # noqa: BLE001
        out = {}
    _write_cache("place", key, out)
    return out


# ------------------------------------------------------------------ BBMP boundary
def bbmp():
    """BBMP boundary (GeoJSON geometry) from data/lakes/bbmp_boundary.geojson, or None."""
    if "bbmp" not in _mem:
        _mem["bbmp"] = (json.loads(BBMP_PATH.read_text(encoding="utf-8"))["geometry"]
                        if BBMP_PATH.exists() else None)
    return _mem["bbmp"]


def inside_bbmp(lat, lon):
    g = bbmp()
    if not g:
        return None
    if "bbmp_shape" not in _mem:
        from shapely.geometry import shape
        from shapely.prepared import prep
        _mem["bbmp_shape"] = prep(shape(g))
    from shapely.geometry import Point
    return bool(_mem["bbmp_shape"].contains(Point(lon, lat)))


# ------------------------------------------------------------------ 2-4. measure
def _stac(bbox_ll, start, end):
    lw = _lw()
    body = {"collections": ["sentinel-2-l2a"], "bbox": list(bbox_ll), "limit": 100,
            "datetime": f"{start}T00:00:00Z/{end}T23:59:59Z",
            "query": {"eo:cloud_cover": {"lt": MAX_CLOUD}}}
    items = lw._post(lw.STAC_URL, body).get("features", [])
    x0, y0, x1, y1 = bbox_ll
    full = [i for i in items if i["bbox"][0] <= x0 and i["bbox"][1] <= y0
            and i["bbox"][2] >= x1 and i["bbox"][3] >= y1]
    return full or items


def _extra_band(item, key, scene):
    """Read one more band on exactly the scene's window (reflectance)."""
    import rasterio
    from rasterio import windows
    from rasterio.enums import Resampling
    lw = _lw()
    if key not in item["assets"]:
        return None
    t, (h, w) = scene.transform, scene.green.shape
    exact = (t.c, t.f + h * t.e, t.c + w * t.a, t.f)
    with rasterio.open(item["assets"][key]["href"]) as src:
        win = windows.from_bounds(*exact, transform=src.transform)
        dn = src.read(1, window=win, out_shape=(h, w), resampling=Resampling.bilinear)
    return lw.to_reflectance(dn, scene.extra.get("offset", 0.0))


def _lake_window(scene, lake):
    from rasterio import windows
    lw = _lw()
    geom = lw.lake_geom(lake, scene.crs)
    h, w = scene.green.shape
    win = windows.from_bounds(*geom.buffer(max(lw.RING_M, lw.BODY_REACH_M)).bounds,
                              transform=scene.transform)
    win = win.round_offsets(op="floor").round_lengths(op="ceil")
    win = win.intersection(windows.Window(0, 0, w, h))
    return win.toslices()


def _quality(item, scene, lake, debug):
    """CLaWS-style indicators over open-water pixels (shore pixels removed)."""
    from scipy import ndimage
    water = debug["water"] & debug["inside"] & debug["clear"]
    core = ndimage.binary_erosion(water)
    if core.sum() < 10:
        core = water
    if core.sum() < 5:
        return None
    rows, cols = _lake_window(scene, lake)
    blue = _extra_band(item, "blue", scene)
    re1 = _extra_band(item, "rededge1", scene)
    g, r = debug["green"][core], debug["red"][core]
    out = {"pixels": int(core.sum())}
    with np.errstate(divide="ignore", invalid="ignore"):
        ndti = (r - g) / (r + g)
        out["turbidity_ndti"] = _med(ndti)
        out["ssc_red_reflectance"] = _med(r)
        if blue is not None:
            b = blue[rows, cols][core]
            out["cdom_green_blue"] = _med(g / b)
        if re1 is not None:
            e = re1[rows, cols][core]
            ndci = (e - r) / (e + r)
            out["chl_ndci_median"] = _med(ndci)
            out["chl_ndci_max"] = _pct(ndci, 90)
    out["levels"] = _levels(out)
    return out


def _med(a):
    a = a[np.isfinite(a)]
    return round(float(np.median(a)), 4) if a.size else None


def _pct(a, q):
    a = a[np.isfinite(a)]
    return round(float(np.percentile(a, q)), 4) if a.size else None


# (indicator, value key, cut points low|moderate|high|very high, plain meaning)
QUALITY_RULES = [
    ("Turbidity", "turbidity_ndti", (-0.05, 0.05, 0.15), "how murky the water is"),
    ("Suspended sediment", "ssc_red_reflectance", (0.05, 0.09, 0.14), "mud and silt in the water"),
    ("CDOM", "cdom_green_blue", (1.5, 2.0, 2.8), "dissolved organic matter (brown/yellow colour, often sewage or decaying plants)"),
    ("Max chlorophyll-a", "chl_ndci_max", (0.0, 0.1, 0.25), "algae; high values mean an algal bloom is likely"),
]
LEVELS = ("low", "moderate", "high", "very high")
# NOTE: cut-offs are relative, not calibrated with water samples. NDCI cuts follow Mishra & Mishra
# (2012) roughly (0.1 ~ 25, 0.25 ~ 60 mg/m3 chlorophyll-a); the others are set so that Bengaluru's
# lakes spread over the levels (cleaner reservoirs low/moderate, sewage-fed tanks high/very high).


def _levels(q):
    out = {}
    for name, key, cuts, _ in QUALITY_RULES:
        v = q.get(key)
        if v is None:
            continue
        out[name] = LEVELS[int(np.searchsorted(cuts, v, side="right"))]
    return out


def _measure(item, lake, quality=False):
    lw = _lw()
    scene = lw.load_archive_scene(item, [lake])
    if scene is None:
        return None
    row, debug = lw.measure_lake(scene, lake, keep_debug=quality)
    if not row or row.get("status") not in ("ok", "small"):
        return row
    if quality and debug is not None:
        try:
            row["quality"] = _quality(item, scene, lake, debug)
        except Exception:                               # noqa: BLE001 - quality is optional
            row["quality"] = None
    return row


def _first_clear(items, lake, quality=False, tries=4):
    import rasterio
    from .imagery import GDAL_OPTIONS
    for item in items[:tries]:
        try:
            with rasterio.Env(**GDAL_OPTIONS, GDAL_HTTP_MERGE_CONSECUTIVE_RANGES="YES",
                              GDAL_INGESTED_BYTES_AT_OPEN="65536", GDAL_HTTP_VERSION="2"):
                row = _measure(item, lake, quality)
        except Exception:                               # noqa: BLE001 - try the next image
            row = None
        if row and row.get("status") in ("ok", "small"):
            return row
    return None


def live_status(osm, force=False):
    """Live open water, seasonal status and water quality of one OSM waterbody."""
    if not force:
        cached = _read_cache("status", osm, max_age_h=STATUS_TTL_H)
        if cached:
            if cached.get("quality"):
                cached["quality"]["levels"] = _levels(cached["quality"])
            if cached.get("status") != "no_measurements":
                cached["summary"] = describe(cached)
            return cached
    rec = _geom_of(osm)
    if rec is None:
        raise KeyError(f"Unknown waterbody {osm}: open the map there or search it by name first.")
    _write_cache("geom", osm, rec)
    from shapely.geometry import shape
    geom = shape(rec["geometry"])
    c = geom.representative_point()
    pad = 0.006
    x0, y0, x1, y1 = geom.bounds
    bb = (x0 - pad, y0 - pad, x1 + pad, y1 + pad)
    # neighbouring outlines, so water shared with the next lake is not counted twice. Passed on
    # the lake itself (not lakewater's module list), so several lakes can be measured at once.
    try:
        near = _records((y0 - 0.01, x0 - 0.01, y1 + 0.01, x1 + 0.01))
    except Exception:                                   # noqa: BLE001 - OSM down: no neighbours
        near = list(_mem.get("osm_geom", {}).values())
    neighbours = [{"id": r["osm"], "geom_ll": shape(r["geometry"]), "_cache": {}} for r in near
                  if r["osm"] != osm and shape(r["geometry"]).intersects(geom.buffer(0.01))]
    lake = {"id": osm, "name": rec["name"] or "Unnamed waterbody", "area_ha": rec["area_ha"],
            "geom_ll": geom, "_cache": {}, "neighbours": neighbours}
    today = dt.date.today()
    recent = _stac(bb, (today - dt.timedelta(days=RECENT_DAYS)).isoformat(), today.isoformat())
    recent.sort(key=lambda i: (i["properties"]["datetime"][:10],
                               -i["properties"].get("eo:cloud_cover", 100)), reverse=True)
    if not recent:
        now, base = None, []
    else:
        # everything runs at once (network-bound): the 3 newest images, and the same
        # season (around the newest image's date) in each earlier year
        d = dt.date.fromisoformat(recent[0]["properties"]["datetime"][:10])

        def one_year(k):
            y = d.replace(year=d.year - k, day=min(d.day, 28) if d.month == 2 else d.day)
            items = _stac(bb, (y - dt.timedelta(days=SEASON_DAYS)).isoformat(),
                          (y + dt.timedelta(days=SEASON_DAYS)).isoformat())
            items.sort(key=lambda i: i["properties"].get("eo:cloud_cover", 100))
            return _first_clear(items, lake, tries=2)

        with ThreadPoolExecutor(max_workers=3 + BASE_YEARS) as pool:
            latest = [pool.submit(_first_clear, [item], lake, True, 1) for item in recent[:3]]
            years = [pool.submit(one_year, k) for k in range(1, BASE_YEARS + 1)]
            now = next((r for r in (f.result() for f in latest) if r), None)
            base = [r for r in (f.result() for f in years) if r]
    if now is None:
        out = {"osm": osm, "name": lake["name"], "area_ha": lake["area_ha"], "status": "no_measurements",
               "lat": c.y, "lon": c.x, "place": place_name(c.y, c.x), "inside_bbmp": inside_bbmp(c.y, c.x),
               "note": f"No clear Sentinel-2 image of it in the last {RECENT_DAYS} days."}
        out["summary"] = describe(out)
        _write_cache("status", osm, out)
        return out

    water = float(now["water_ha"])
    veg = _num(now.get("vegetation_ha"))
    out = {"osm": osm, "name": lake["name"], "area_ha": lake["area_ha"], "lat": round(c.y, 6),
           "lon": round(c.x, 6), "date": now["date"], "item_id": now["item_id"],
           "open_water_ha": round(water, 2), "vegetation_ha": veg,
           "water_pct_of_outline": _num(now.get("water_pct_of_outline")),
           "reliability": "low (small lake, few pixels)" if now.get("status") == "small" else "normal",
           "quality": now.get("quality"),
           "baseline": [{"date": r["date"], "water_ha": _num(r["water_ha"]),
                         "vegetation_ha": _num(r.get("vegetation_ha"))} for r in base],
           "measured_at": dt.datetime.now().isoformat(timespec="seconds")}
    expected = float(np.median([b["water_ha"] for b in out["baseline"]])) if len(base) >= 2 else None
    out["expected_water_ha"] = round(expected, 2) if expected is not None else None
    if expected is None:
        out["status"] = "insufficient_history"
    elif expected < MIN_NORMAL_HA:
        out["status"] = "normal_too_small"
    else:
        deficit = (expected - water) / expected
        out["deficit_fraction"] = round(deficit, 3)
        out["status"] = ("below_seasonal_normal" if deficit >= BELOW else
                         "above_seasonal_normal" if deficit <= -BELOW else "normal_for_season")
        veg_base = [b["vegetation_ha"] for b in out["baseline"] if b["vegetation_ha"] is not None]
        if veg is not None and veg_base and deficit >= BELOW and veg - float(np.median(veg_base)) >= 0.5 * (expected - water):
            out["interpretation"] = "plants_covering_water"
    place = place_name(c.y, c.x)
    out["place"] = place
    out["inside_bbmp"] = inside_bbmp(c.y, c.x)
    k = _known().get(osm, {})
    out["lake_id"], out["featured"] = k.get("lake_id"), bool(k.get("featured"))
    out["summary"] = describe(out)
    _write_cache("status", osm, out)
    return out


def _num(v):
    try:
        return round(float(v), 2)
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ words
STATUS_WORDS = {
    "below_seasonal_normal": "below its normal for this season",
    "above_seasonal_normal": "above its normal for this season",
    "normal_for_season": "normal for this season",
    "normal_too_small": "usually holds too little open water to judge",
    "insufficient_history": "not comparable yet (too few clear images in earlier years)",
    "no_measurements": "not measurable right now (no recent clear image)",
}


def where(out):
    p = out.get("place") or {}
    bits = [b for b in (p.get("locality"), p.get("taluk")) if b]
    loc = (" in " + ", ".join(dict.fromkeys(bits))) if bits else ""
    if out.get("inside_bbmp") is False:
        loc += " (outside the BBMP boundary)"
    elif out.get("inside_bbmp") is True:
        loc += " (inside BBMP)"
    return loc


def describe(out):
    name = out["name"]
    if out.get("status") == "no_measurements":
        return f"{name}{where(out)}: {out.get('note', 'no clear recent image')}"
    text = (f"{name}{where(out)} had {out['open_water_ha']:.1f} ha of open water on {_when(out['date'])} "
            f"(outline {out['area_ha']:.1f} ha).")
    if out.get("expected_water_ha") is not None and out["status"] not in ("normal_too_small",):
        d = out.get("deficit_fraction", 0)
        text += (f" Its normal for this season is about {out['expected_water_ha']:.1f} ha, so it is "
                 f"{abs(d) * 100:.0f}% {'below' if d > 0 else 'above'} normal ({STATUS_WORDS[out['status']]}).")
    else:
        text += f" Status: {STATUS_WORDS.get(out['status'], out['status'])}."
    if out.get("interpretation"):
        text += " Plants or weeds have spread where there used to be water."
    q = (out.get("quality") or {}).get("levels")
    if q:
        text += " Water quality (satellite indices): " + ", ".join(f"{k.lower()} {v}" for k, v in q.items()) + "."
    if out.get("reliability", "normal") != "normal":
        text += " It is a small lake, so treat these numbers as rough."
    return text


def quality_text(out):
    q = out.get("quality")
    if not q:
        return f"{out['name']}: not enough clear open water on {_when(out['date'])} to judge water quality."
    parts = []
    for name, key, _, meaning in QUALITY_RULES:
        if key in q and q[key] is not None:
            parts.append(f"{name} is {q['levels'].get(name, '?')} ({meaning})")
    return (f"Water quality of {out['name']} on {_when(out['date'])}, from the satellite colour of "
            f"{q['pixels']} open-water pixels: " + "; ".join(parts) + ". These are relative satellite "
            "indices (like CLaWS's turbidity, SSC, CDOM and chlorophyll-a), not lab measurements.")


def find_area(text):
    """A named place (village, town, taluk, hobli) -> {name, bbox [w, s, e, n], lat, lon}, or None.
    Greater Bengaluru first, then the rest of Karnataka."""
    text = (text or "").strip()
    if len(text) < 3:
        return None
    cached = _read_cache("area", text.lower(), max_age_h=24 * 30)
    if cached is not None:
        return cached or None
    found = None
    try:
        for box in (REGION_VIEWBOX, KARNATAKA_VIEWBOX):
            hits = [h for h in _nominatim(text, box) if h.get("category") in ("place", "boundary")]
            if hits:
                h = hits[0]
                lat, lon = float(h["lat"]), float(h["lon"])
                s, n, w, e = (float(v) for v in h["boundingbox"])
                # the place's own extent, kept to a size that can be listed (taluks are big)
                hw = min(max((e - w) / 2, AREA_HALF_DEG), MAX_VIEW_DEG / 2)
                hh = min(max((n - s) / 2, AREA_HALF_DEG), MAX_VIEW_DEG / 2)
                found = {"name": h.get("name") or text, "lat": lat, "lon": lon,
                         "bbox": [lon - hw, lat - hh, lon + hw, lat + hh]}
                break
    except Exception:                                   # noqa: BLE001 - offline: no match
        return None
    _write_cache("area", text.lower(), found or {})
    return found


def label(p):
    """A readable name; unnamed waterbodies get their village ('Unnamed tank near Budigere')."""
    if p.get("name") and p["name"] != "Unnamed waterbody":
        return p["name"]
    loc = (place_name(p["lat"], p["lon"]) or {}).get("locality")
    return f"Unnamed tank near {loc}" if loc else "Unnamed waterbody"


def _tracked(p):
    """A tracked lake's status from its full history (same numbers as its lake page), or None."""
    if not (p.get("featured") and p.get("lake_id")):
        return None
    lake = la._lake_by_id(p["lake_id"])
    s = la.lake_status(lake) if lake else None
    if not s or s.get("open_water_ha") is None:
        return None
    code = s.get("status")
    status = ("below_seasonal_normal" if code in ("below_seasonal_normal", "persistent_degradation")
              else code if code in STATUS_WORDS else "normal_for_season")
    return {"osm": p["osm"], "name": p["name"], "status": status, "open_water_ha": s["open_water_ha"],
            "deficit_fraction": s.get("deficit_fraction"), "interpretation": s.get("interpretation"),
            "tracked": True}


def measure_many(feats, n=MEASURE_TOP, budget_s=240):
    """Live status of the n biggest waterbodies, measured in parallel. -> {osm: status}."""
    from concurrent.futures import wait as wait_all
    out = {}
    todo = []
    for f in feats[:n]:                                 # outlines already remembered by waterbodies_in_view
        tracked = _tracked(f["properties"])
        if tracked:
            out[f["properties"]["osm"]] = tracked
        else:
            todo.append(f)
    pool = ThreadPoolExecutor(max_workers=4)
    futs = {pool.submit(live_status, f["properties"]["osm"]): f["properties"]["osm"] for f in todo}
    done, _ = wait_all(futs, timeout=budget_s)
    pool.shutdown(wait=False, cancel_futures=True)
    for fut in done:
        try:
            out[futs[fut]] = fut.result()
        except Exception:                               # noqa: BLE001 - one bad lake: skip it
            pass
    return out


def area_overview(bbox, limit=8, measure=False, only=None, where_name=None):
    """Waterbodies in a map view or named area, biggest first.

    measure=True measures the biggest ones live (so 'which lakes here are below normal?' gets a
    real answer); only='below' lists only those below their seasonal normal."""
    fc = waterbodies_in_view(bbox)
    here = f"around {where_name}" if where_name else "in this view"
    if fc.get("too_big"):
        return None, "The map view is too big to list every waterbody. Zoom in on a watershed and ask again."
    feats = sorted(fc["features"], key=lambda f: -f["properties"]["area_ha"])
    if not feats:
        return [], f"There are no mapped waterbodies (OpenStreetMap) {here}."
    outside = sum(1 for f in feats if f["properties"]["bbmp"] is False)
    head = (f"{len(feats)} waterbodies are mapped {here}" +
            (f", {outside} of them outside the BBMP boundary" if outside else "") + ".")
    live = measure_many(feats) if measure else {}
    for f in feats:
        st = live.get(f["properties"]["osm"])
        if st:
            f["properties"]["status"] = st.get("status")
            f["properties"]["live"] = st
    if measure:
        checked = [f for f in feats if f["properties"].get("live")]
        below = [f for f in checked if f["properties"]["status"] == "below_seasonal_normal"]
        parts = []
        for f in (below if only == "below" else checked):
            st = f["properties"]["live"]
            bit = f"{label(f['properties'])} ({st.get('open_water_ha', 0):.0f} ha of water"
            if st.get("deficit_fraction") is not None:
                d = st["deficit_fraction"]
                bit += f", {abs(d) * 100:.0f}% {'below' if d > 0 else 'above'} its seasonal normal"
            else:
                bit += f", {STATUS_WORDS.get(st['status'], st['status'])}"
            if st.get("interpretation"):
                bit += ", weeds spreading"
            parts.append(bit + ")")
        text = head + f" I measured the {len(checked)} biggest live from Sentinel-2"
        if only == "below":
            text += (f": {len(below)} of them are below their normal for the season" +
                     (": " + "; ".join(parts) + "." if parts else "."))
        else:
            text += f" ({len(below)} below normal): " + "; ".join(parts) + "."
        if len(checked) < min(len(feats), MEASURE_TOP):
            text += " Some could not be measured just now (no clear image or a slow server)."
        return feats, text + " Ask 'How is <name>?' for any other one."
    lines = []
    for f in feats[:limit]:
        p = f["properties"]
        s = STATUS_WORDS.get(p["status"], "not measured yet") if p["status"] else "not measured yet"
        lines.append(f"{label(p)} ({p['area_ha']:.0f} ha): {s}")
    text = (head + " The biggest: " + "; ".join(lines) + ". Ask 'Which of these are below normal?' to "
            "measure them live, click one on the map, or ask 'How is <name>?'.")
    return feats, text


def live_status_for_lake(lake):
    """Live status / water quality of one of the project's own lakes (lake_analytics dict)."""
    osm = lake.get("osm") or lake["id"]
    if _geom_of(osm) is None:
        _remember([{"osm": osm, "name": lake.get("name") or "", "area_ha": float(lake.get("area_ha") or 0),
                    "geometry": lake["geom"].__geo_interface__}])
    return live_status(osm)
