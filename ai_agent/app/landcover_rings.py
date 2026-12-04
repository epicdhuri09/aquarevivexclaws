"""What is happening to the land around each lake, year by year.

For the same representative image per year as the "images by year" tab, run the
land-cover U-Net on a window around the lake and measure the four classes in
zones that follow the shoreline (OpenStreetMap outline):

    inside      the lakebed: water, weeds/vegetation, dry bed (bare), built-up
    0-30 m      the protected buffer (KTCDA: 30 m around lakes)
    30-75 m     the wider buffer: 75 m was the 2016 NGT standard, set aside city-wide by
                the Supreme Court in 2019 (kept for comparison, not the legal limit)
    75-200 m    the neighbourhood

The main output is built-up land inside the buffers over the years: evidence
of encroachment. Results are cached per lake, image and model file.

Limits: pixels are 10 m (archive) or ~17-20 m (2015-16 local scenes), so the
0-30 m ring is only 1-3 pixels wide and mixed pixels are common - read trends
over several years, not a single year. The model is ~85% accurate against
WorldCover overall, weaker on bare land; built-up next to water can be confused.
"""

import json
import sys
from functools import lru_cache
from pathlib import Path

import numpy as np

from . import imagery
from . import lake_analytics as la

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
CACHE_DIR = Path(__file__).resolve().parents[1] / "reports" / "web" / "rings"
RINGS = [("inside", None, None), ("0-30 m", 0, 30), ("30-75 m", 30, 75), ("75-200 m", 75, 200)]
MARGIN_M = 260
CLASSES = ["water", "vegetation", "bare_land", "built_up"]
CLASS_COLORS = {0: (0, 100, 200), 1: (40, 160, 60), 2: (200, 170, 100), 3: (220, 60, 60)}


class RingsUnavailable(Exception):
    pass


def _scripts():
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))


@lru_cache(maxsize=1)
def _model():
    _scripts()
    import landcover6
    return landcover6.load_model()


def _model_stamp():
    _scripts()
    import landcover6
    p = landcover6.MODEL_PATH
    return f"{p.name}-{int(p.stat().st_mtime)}"


def _features_archive(item_id, geom_utm, crs):
    """9 model inputs for a window around the lake from an archive image."""
    _scripts()
    from rasterio.transform import from_origin
    import build_archive_training as bat
    item = imagery._stac_item(item_id)
    minx, miny, maxx, maxy = geom_utm.buffer(MARGIN_M).bounds
    transform = from_origin(minx, maxy, 10.0, 10.0)
    shape = (int((maxy - miny) // 10), int((maxx - minx) // 10))
    import rasterio
    with rasterio.Env(**bat.GDAL):
        dn = {b: bat.read_band(item["assets"][a]["href"], crs, transform, shape, bat.Resampling.bilinear)
              for b, a in bat.ASSETS.items()}
        scl = bat.read_band(item["assets"]["scl"]["href"], crs, transform, shape, bat.Resampling.nearest)
    usable = ~np.isin(scl, bat.SCL_BAD) & (dn["B03"] > 0)
    offset, _ = bat.decide_offset(item["properties"], dn["B11"], usable, dn["B03"])
    refl = {b: np.nan_to_num(bat.to_reflectance(v, offset), nan=0.0) for b, v in dn.items()}
    ch = [bat.fixed_scale(refl[b], bat.FIXED_RANGE[b]) for b in bat.BANDS]
    ch.append(bat.index_scaled(refl["B08"] - refl["B04"], refl["B08"] + refl["B04"]))
    ch.append(bat.index_scaled(refl["B03"] - refl["B08"], refl["B03"] + refl["B08"]))
    ch.append(bat.index_scaled(refl["B11"] - refl["B08"], refl["B11"] + refl["B08"]))
    feat = np.stack(ch).astype(np.float32)
    feat[:, ~usable] = 0.0
    return feat, usable, transform, 10.0


def _features_local(scene_name, geom_utm_fn):
    """Same, cropped from a downloaded local scene (~17-20 m)."""
    _scripts()
    import landcover6
    from rasterio.windows import Window, from_bounds
    from rasterio import windows as rwin
    features, valid, profile, reason = landcover6.load_scene(landcover6.DATA_DIR / scene_name)
    if features is None:
        raise RingsUnavailable(f"Scene {scene_name}: {reason}")
    geom = geom_utm_fn(profile["crs"])
    win = from_bounds(*geom.buffer(MARGIN_M).bounds, transform=profile["transform"])
    win = win.round_offsets(op="floor").round_lengths(op="ceil").intersection(
        Window(0, 0, features.shape[2], features.shape[1]))
    rows, cols = win.toslices()
    transform = rwin.transform(win, profile["transform"])
    return (features[:, rows, cols], valid[rows, cols], transform,
            float(abs(profile["transform"].a)), geom)


def _zones(geom, shape, transform):
    from rasterio import features as rfeat
    masks, prev = {}, None
    for name, lo, hi in RINGS:
        if name == "inside":
            shp = geom
        else:
            shp = geom.buffer(hi).difference(geom.buffer(lo) if lo else geom)
        masks[name] = rfeat.rasterize([(shp, 1)], out_shape=shape, transform=transform,
                                      fill=0, dtype="uint8", all_touched=False).astype(bool)
    return masks


def _measure(lake_id, pick):
    from rasterio.warp import transform_geom
    from shapely.geometry import mapping, shape as shp_shape
    lake = imagery._lw_lakes().get(lake_id)
    if lake is None:
        raise RingsUnavailable(f"Unknown lake {lake_id}.")

    def geom_in(crs):
        return shp_shape(transform_geom("EPSG:4326", crs, mapping(lake["geom_ll"])))

    if pick["source"] == "archive":
        item = imagery._stac_item(pick["item_id"])
        import rasterio
        with rasterio.Env(**imagery.GDAL_OPTIONS), rasterio.open(item["assets"]["green"]["href"]) as src:
            crs = src.crs
        geom = geom_in(crs)
        feat, usable, transform, px = _features_archive(pick["item_id"], geom, crs)
    else:
        feat, usable, transform, px, geom = _features_local(pick["item_id"], geom_in)
    _scripts()
    import landcover6
    labels = landcover6.predict_scene(_model(), feat, usable)
    masks = _zones(geom, labels.shape, transform)
    px_ha = px * px / 10_000
    rings = {}
    for name, m in masks.items():
        ok = m & usable
        counts = np.bincount(labels[ok], minlength=256)[:4]
        rings[name] = {**{c: round(float(counts[i] * px_ha), 2) for i, c in enumerate(CLASSES)},
                       "clear_frac": round(float(ok.sum() / max(m.sum(), 1)), 3),
                       "pixels": int(m.sum())}
    # picture of the class map with the zone edges, for the website
    from PIL import Image
    rgb = np.full(labels.shape + (3,), 128, dtype=np.uint8)
    for k, c in CLASS_COLORS.items():
        rgb[(labels == k) & usable] = c
    edge = np.zeros(labels.shape, bool)
    from scipy import ndimage
    for m in masks.values():
        edge |= m & ~ndimage.binary_erosion(m)
    rgb[edge] = (255, 255, 255)
    scale = max(1, int(round(30 / px)))                 # ~3 px per 10 m for display
    img = Image.fromarray(rgb).resize((rgb.shape[1] * scale, rgb.shape[0] * scale), Image.NEAREST)
    out_dir = CACHE_DIR / lake_id
    out_dir.mkdir(parents=True, exist_ok=True)
    img.save(out_dir / f"{pick['item_id']}_classes.png", optimize=True)
    _save_zones(masks, labels.shape, out_dir / f"{pick['item_id']}_zones.png")   # added: ring hover
    return {"year": pick["year"], "date": pick["date"], "source": pick["source"],
            "item_id": pick["item_id"], "pixel_m": px, "rings": rings,
            "map": f"/files/web/rings/{lake_id}/{pick['item_id']}_classes.png"}


def lake_rings(lake_id, cached_only=False):
    """Per-year zone measurements for a lake (cached per image and model).
    cached_only: never run the model, use only years already measured."""
    stamp = _model_stamp()
    cache = CACHE_DIR / lake_id / f"rings_{stamp}.json"
    done = json.loads(cache.read_text()) if cache.exists() else {}
    years, errors = [], []
    for pick in imagery.year_picks(lake_id):
        if pick["missing"]:
            continue
        key = pick["item_id"]
        if key not in done:
            if cached_only:
                continue
            try:
                done[key] = _measure(lake_id, pick)
            except Exception as error:                  # noqa: BLE001 - one image never stops the rest
                errors.append({"year": pick["year"], "date": pick["date"], "error": str(error)[:200]})
                continue
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(done))
        years.append(done[key])
    years.sort(key=lambda y: y["year"])
    lake = la._lake_by_id(lake_id)
    return {"lake_id": lake_id, "name": lake["name"] if lake else lake_id,
            "model": stamp, "zones": [r[0] for r in RINGS], "years": years,
            "change": _change(years), "errors": errors,
            "note": ("Land cover from the U-Net on one clear image per year. The 0-30 m ring is only "
                     "1-3 pixels wide, so read multi-year trends rather than single years.")}


# ------------------------------------------------- added: ring map for hover
# grey value per model pixel: 0 = beyond 200 m, then 1.. = RINGS order (inside, 0-30, 30-75, 75-200)
def _save_zones(masks, shape, path):
    from PIL import Image
    out = np.zeros(shape, np.uint8)
    for i, (name, _, _) in enumerate(RINGS, start=1):
        out[masks[name] & (out == 0)] = i
    Image.fromarray(out, mode="L").save(path, optimize=True)


def zones(lake_id, item_id):
    """URL of the ring map for one year's land-cover picture (archive images; made from the
    lake outline alone, no model run)."""
    path = CACHE_DIR / lake_id / f"{item_id}_zones.png"
    if not path.exists():
        from rasterio.warp import transform_geom
        from shapely.geometry import mapping, shape as shp_shape
        from rasterio.transform import from_origin
        lake = imagery._lw_lakes().get(lake_id)
        if lake is None:
            raise RingsUnavailable(f"Unknown lake {lake_id}.")
        import re
        tile = re.match(r"S2[ABC]_(\d{2})([C-X])[A-Z]{2}_", item_id)    # e.g. S2B_43PGQ_... -> UTM 43 north
        if not tile:
            raise RingsUnavailable("Ring map only for archive images.")
        crs = f"EPSG:{(32600 if tile.group(2) >= 'N' else 32700) + int(tile.group(1))}"
        geom = shp_shape(transform_geom("EPSG:4326", crs, mapping(lake["geom_ll"])))
        minx, miny, maxx, maxy = geom.buffer(MARGIN_M).bounds      # same window as _features_archive
        transform = from_origin(minx, maxy, 10.0, 10.0)
        shape = (int((maxy - miny) // 10), int((maxx - minx) // 10))
        path.parent.mkdir(parents=True, exist_ok=True)
        _save_zones(_zones(geom, shape, transform), shape, path)
    return {"url": f"/files/web/rings/{lake_id}/{item_id}_zones.png", "zones": [r[0] for r in RINGS]}


def _change(years):
    """Built-up and vegetation change in each zone, first vs last 3 years (averaged)."""
    if len(years) < 4:
        return None
    first, last = years[:3], years[-3:]
    out = {}
    for zone in [r[0] for r in RINGS]:
        def avg(rows, c):
            vals = [y["rings"][zone][c] for y in rows if y["rings"][zone]["clear_frac"] >= 0.8]
            return float(np.mean(vals)) if vals else None
        z = {}
        for c in CLASSES:
            a, b = avg(first, c), avg(last, c)
            z[c] = None if a is None or b is None else {"from_ha": round(a, 2), "to_ha": round(b, 2),
                                                        "change_ha": round(b - a, 2)}
        out[zone] = z
    return {"from_years": [y["year"] for y in first], "to_years": [y["year"] for y in last], "zones": out}


# Land-based condition score, for lakes whose open water is too small to judge
# against a seasonal normal. Weights and full-score points are a project choice.
LAND_FULL_LOSS = 0.30      # lakebed water lost to plants / dry bed: 30% of the outline -> 100
LAND_FULL_BUILT = 0.25     # new built-up land: 25% of the 0-75 m buffer area -> 100
LAND_WEIGHTS = {"lakebed": 0.6, "buffer": 0.4}


def land_score(lake_id, outline_ha):
    """0-100 score from the land-cover change (first vs last 3 years): open water
    in the lakebed replaced by vegetation / bare bed, and built-up growth within
    75 m of the shore. Only 10 m images are used (the 2015-16 local scenes are
    17-20 m and mix land and water at the shore). None if under 4 such years."""
    r = lake_rings(lake_id, cached_only=True)
    years = [y for y in r["years"] if y["pixel_m"] == 10.0]
    ch = _change(years)
    if not ch:
        return None
    z = ch["zones"]

    def delta(zone, c):
        v = z[zone][c]
        return v["change_ha"] if v else None

    water = delta("inside", "water")
    built = [delta(zone, "built_up") for zone in ("0-30 m", "30-75 m")]
    if water is None or None in built:
        return None
    last = years[-1]
    buffer_ha = sum(last["rings"][zone]["pixels"] for zone in ("0-30 m", "30-75 m")) * last["pixel_m"] ** 2 / 10_000
    loss_frac = max(0.0, -water) / outline_ha
    built_frac = max(0.0, sum(built)) / buffer_ha if buffer_ha else 0.0
    comps = {"lakebed": min(100.0, 100 * loss_frac / LAND_FULL_LOSS),
             "buffer": min(100.0, 100 * built_frac / LAND_FULL_BUILT)}
    score = sum(comps[k] * LAND_WEIGHTS[k] for k in comps)
    parts = []
    if water < 0:
        parts.append(f"lakebed open water {water:+.1f} ha ({100 * loss_frac:.0f}% of the outline)")
    else:
        parts.append(f"lakebed open water {water:+.1f} ha")
    parts.append(f"built-up within 75 m {sum(built):+.1f} ha ({100 * built_frac:.1f}% of the buffer)")
    return {"land_score": round(score, 1), "components": {k: round(v, 1) for k, v in comps.items()},
            "lakebed_water_change_ha": water, "buffer_built_up_change_ha": round(sum(built), 2),
            "buffer_area_ha": round(buffer_ha, 1), "years": [ch["from_years"], ch["to_years"]],
            "reason": "; ".join(parts) + f" ({ch['from_years'][0]}-{ch['from_years'][-1]} vs "
                                         f"{ch['to_years'][0]}-{ch['to_years'][-1]}, 10 m images)."}
