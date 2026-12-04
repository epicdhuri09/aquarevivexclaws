"""Monthly water & vegetation, next-year forecast, protection advice and the
15-day change bulletin.

Everything is computed from reports/lakes/lake_water_timeseries.csv (the same
measurements as the rest of the site); nothing is made up.

Monthly table
    Per calendar month: mean open water and mean green growth inside the
    outline over the clear images of that month, and how many images.

Forecast (next 12 months)
    water(month) = level(year) + season(month)
      season(month) = median over years of (that month's mean - that year's mean)
      level(year)   = Theil-Sen trend through the yearly means of the last
                      TREND_YEARS years that have >= MIN_MONTHS_PER_YEAR months
    The band is the 10th-90th percentile of the past residuals (measured minus
    fitted), so it is as wide as the model has actually been wrong before.
    Values are kept between 0 and the outline area.

Validation (back-test)
    The model is fitted again WITHOUT the last 12 months of data and asked to
    predict them. Its error is compared with the simplest honest guess, "the
    same month last year". Both errors are reported, even when the model loses.

Limits: lakes in Bengaluru are managed tanks (sluice gates, sewage inflow,
desilting), so a forecast is a "what happens if the recent pattern continues"
estimate, not a promise. Rainfall is not used for the forecast.
"""

from datetime import date, timedelta

import numpy as np

from . import lake_analytics as la

TREND_YEARS = 6
MIN_MONTHS_PER_YEAR = 4
MIN_YEARS = 3
HORIZON = 12
BULLETIN_DAYS = 15
BIG_CHANGE_FRAC = 0.10      # 10% of the outline ...
BIG_CHANGE_HA = 3.0         # ... or this many hectares, whichever is larger
MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
               "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _lake(lake_id):
    return la._lake_by_id(lake_id)


# ------------------------------------------------------------------ monthly
def _month_table(rows):
    """{(year, month): {"water": [..], "veg": [..]}} from measured rows."""
    table = {}
    for r in rows:
        cell = table.setdefault((r["_date"].year, r["_date"].month), {"water": [], "veg": [], "dates": []})
        cell["water"].append(r["_water"])
        cell["veg"].append(r["_veg"])
        cell["dates"].append(r["_date"])
    return table


def monthly(lake_id):
    lake = _lake(lake_id)
    outline = lake["area_ha"] if lake else None
    rows = la.lake_rows(lake_id)
    cloudy = {}
    for r in la._all_rows().get(lake_id, []):
        if r["status"] == "cloudy":
            key = (r["_date"].year, r["_date"].month)
            cloudy[key] = cloudy.get(key, 0) + 1
    table = _month_table(rows)
    out = []
    for (y, m) in sorted(set(table) | set(cloudy)):
        cell = table.get((y, m))
        water = float(np.mean(cell["water"])) if cell else None
        veg = float(np.mean(cell["veg"])) if cell else None
        out.append({
            "month": f"{y:04d}-{m:02d}", "year": y, "month_num": m, "label": f"{MONTH_NAMES[m - 1]} {y}",
            "water_ha": None if water is None else round(water, 2),
            "vegetation_ha": None if veg is None else round(veg, 2),
            "water_pct": None if water is None or not outline else round(100 * water / outline, 1),
            "vegetation_pct": None if veg is None or not outline else round(100 * veg / outline, 1),
            "images": len(cell["water"]) if cell else 0,
            "cloudy_images": cloudy.get((y, m), 0),
        })
    years = sorted({p["year"] for p in out})
    return {"lake_id": lake_id, "name": lake["name"] if lake else None, "outline_ha": outline,
            "months": out, "years": years,
            "note": "Mean of the clear images in each month. Months with only cloudy images have no value."}




# ------------------------------------------------------------------ model
# Three candidate forecasters. Each is "fitted" on a month table and returns a
# function (year, month) -> predicted ha. The one with the smallest error on
# held-out past years is used, and the band comes from its held-out errors.
CANDIDATES = {
    "trend": "seasonal profile + Theil-Sen trend through the recent yearly levels",
    "recent_level": "seasonal profile at the level of the last 12 months (no trend)",
    "last_year": "same month in the most recent year that has it (seasonal naive)",
}


def _theil_sen(xs, ys):
    xs, ys = np.asarray(xs, float), np.asarray(ys, float)
    if len(xs) < 2:
        return 0.0, float(ys.mean()) if len(ys) else 0.0
    slopes = [(ys[j] - ys[i]) / (xs[j] - xs[i])
              for i in range(len(xs)) for j in range(i + 1, len(xs)) if xs[j] != xs[i]]
    slope = float(np.median(slopes)) if slopes else 0.0
    intercept = float(np.median(ys - slope * xs))
    return slope, intercept


def _by_year(table, key):
    by_year = {}
    for (y, m), cell in table.items():
        by_year.setdefault(y, {})[m] = float(np.mean(cell[key]))
    return by_year


def _profile(table, key):
    """Seasonal profile + yearly levels. None if too little data."""
    by_year = _by_year(table, key)
    years = sorted(y for y, months in by_year.items() if len(months) >= MIN_MONTHS_PER_YEAR)
    if len(years) < MIN_YEARS:
        return None
    year_mean = {y: float(np.mean(list(by_year[y].values()))) for y in years}
    season = {}
    for m in range(1, 13):
        devs = [by_year[y][m] - year_mean[y] for y in years if m in by_year[y]]
        season[m] = float(np.median(devs)) if devs else 0.0
    shift = float(np.mean(list(season.values())))
    season = {m: v - shift for m, v in season.items()}
    # yearly level corrected for which months that year happened to have
    level = {y: float(np.mean([by_year[y][m] - season[m] for m in by_year[y]])) for y in years}
    return {"by_year": by_year, "season": season, "level": level, "years": years}


def _fit(table, key, kind):
    p = _profile(table, key)
    if p is None:
        return None
    season, by_year = p["season"], p["by_year"]
    if kind == "trend":
        recent = p["years"][-TREND_YEARS:]
        slope, icpt = _theil_sen(recent, [p["level"][y] for y in recent])
        # level(y) is the mean over the year, i.e. centred mid-year
        fn = lambda y, m: icpt + slope * (y + (m - 0.5) / 12 - 0.5) + season[m]
        return {"fn": fn, "slope": slope, "profile": p, "trend_years": recent}
    last = sorted(table)[-12:]
    lvl = float(np.mean([float(np.mean(table[k][key])) - season[k[1]] for k in last]))
    if kind == "recent_level":
        return {"fn": lambda y, m: lvl + season[m], "slope": 0.0, "profile": p}

    def naive(y, m):
        for yy in range(y - 1, y - 6, -1):
            if m in by_year.get(yy, {}):
                return by_year[yy][m]
        return lvl + season[m]
    return {"fn": naive, "slope": 0.0, "profile": p}


def _next_months(last_y, last_m, n):
    y, m = last_y, last_m
    for _ in range(n):
        m += 1
        if m > 12:
            y, m = y + 1, 1
        yield y, m


def _clip(v, cap):
    return float(min(max(v, 0.0), cap)) if cap else float(max(v, 0.0))


def _holdout(table, key, kind, cap, folds=(2, 1)):
    """Predict each of the last `folds` years from the data before it -> [(month, actual, predicted)]."""
    ly, lm = max(table)
    out = []
    for back in folds:
        cut, stop = (ly - back, lm), (ly - back + 1, lm)
        train = {k: v for k, v in table.items() if k <= cut}
        model = _fit(train, key, kind)
        if model is None:
            continue
        for k in sorted(table):
            if cut < k <= stop:
                out.append((k, float(np.mean(table[k][key])), _clip(model["fn"](*k), cap)))
    return out


def _choose(table, key, cap):
    """Pick the candidate with the lowest held-out error over the last 2 years."""
    scores = {}
    for kind in CANDIDATES:
        res = _holdout(table, key, kind, cap)
        if len(res) >= 4:
            scores[kind] = float(np.mean([abs(p - a) for _, a, p in res]))
    if not scores:
        return None, {}
    return min(scores, key=scores.get), scores


def _band(table, key, cap, kind):
    """10th-90th percentile of held-out errors over the last 3 years."""
    res = _holdout(table, key, kind, cap, folds=(3, 2, 1))
    if len(res) < 4:
        return -0.1 * (cap or 10), 0.1 * (cap or 10)
    errs = np.asarray([a - p for _, a, p in res])
    return float(np.percentile(errs, 10)), float(np.percentile(errs, 90))


def _backtest(table, key, cap, kind):
    """Check of the chosen method on the LAST year (trained on everything before it),
    next to 'same month last year'."""
    res = _holdout(table, key, kind, cap, folds=(1,))
    if len(res) < 3:
        return None
    naive = {k: p for k, _, p in _holdout(table, key, "last_year", cap, folds=(1,))}
    lo, hi = _band(table, key, cap, kind)
    rows = [{"month": f"{y:04d}-{m:02d}", "actual_ha": round(a, 2), "predicted_ha": round(p, 2),
             "low_ha": round(_clip(p + lo, cap), 2), "high_ha": round(_clip(p + hi, cap), 2),
             "same_month_last_year_ha": round(naive[(y, m)], 2) if (y, m) in naive else None}
            for (y, m), a, p in res]
    mae = float(np.mean([abs(a - p) for _, a, p in res]))
    nv = [abs(r["actual_ha"] - r["same_month_last_year_ha"]) for r in rows if r["same_month_last_year_ha"] is not None]
    naive_mae = float(np.mean(nv)) if nv else None
    inside = sum(r["low_ha"] <= r["actual_ha"] <= r["high_ha"] for r in rows)
    ly, lm = max(table)
    return {"months_tested": len(rows), "mae_ha": round(mae, 2),
            "naive_mae_ha": None if naive_mae is None else round(naive_mae, 2),
            "beats_naive": None if naive_mae is None or kind == "last_year" else mae <= naive_mae,
            "inside_band_pct": round(100 * inside / len(rows), 0),
            "mae_pct_of_outline": round(100 * mae / cap, 1) if cap else None,
            "trained_until": f"{ly - 1:04d}-{lm:02d}", "points": rows}


def _series_forecast(table, key, cap):
    kind, scores = _choose(table, key, cap)
    kind = kind or "trend"
    model = _fit(table, key, kind)
    if model is None:
        return None
    lo, hi = _band(table, key, cap, kind)
    ly, lm = max(table)
    pts = []
    for y, m in _next_months(ly, lm, HORIZON):
        mid = _clip(model["fn"](y, m), cap)
        pts.append((y, m, mid, _clip(mid + lo, cap), _clip(mid + hi, cap)))
    return {"kind": kind, "points": pts, "trend": _fit(table, key, "trend"),
            "candidate_mae_ha": {k: round(v, 2) for k, v in scores.items()},
            "backtest": _backtest(table, key, cap, kind)}


def forecast(lake_id):
    lake = _lake(lake_id)
    if lake is None:
        return {"available": False, "reason": "Unknown lake."}
    cap = lake["area_ha"]
    table = _month_table(la.lake_rows(lake_id))
    out = {"lake_id": lake_id, "name": lake["name"], "outline_ha": cap, "horizon_months": HORIZON}
    w = _series_forecast(table, "water", cap) if table else None
    if w is None:
        return {**out, "available": False,
                "reason": f"Needs at least {MIN_YEARS} years with {MIN_MONTHS_PER_YEAR}+ clear months."}
    v = _series_forecast(table, "veg", cap)
    vpts = {(y, m): (mid, lo, hi) for y, m, mid, lo, hi in (v["points"] if v else [])}
    points = []
    for y, m, mid, lo, hi in w["points"]:
        p = {"month": f"{y:04d}-{m:02d}", "label": f"{MONTH_NAMES[m - 1]} {y}",
             "water_ha": round(mid, 2), "water_low_ha": round(lo, 2), "water_high_ha": round(hi, 2)}
        if (y, m) in vpts:
            vm, vl, vh = vpts[(y, m)]
            p.update(vegetation_ha=round(vm, 2), vegetation_low_ha=round(vl, 2), vegetation_high_ha=round(vh, 2))
        points.append(p)
    trend = w["trend"]
    pre = [p["water_ha"] for p in points if int(p["month"][5:]) in (3, 4, 5)]
    hist_pre = [float(np.mean(c["water"])) for (y, m), c in table.items() if m in (3, 4, 5)]
    ly, lm = max(table)
    out.update({
        "available": True, "last_measured_month": f"{ly:04d}-{lm:02d}", "points": points,
        "method_used": w["kind"], "method_description": CANDIDATES[w["kind"]],
        "candidate_mae_ha": w["candidate_mae_ha"],
        "vegetation_method_used": v["kind"] if v else None,
        "trend_ha_per_year": round(trend["slope"], 2),
        "trend_pct_per_year": round(100 * trend["slope"] / cap, 1) if cap else None,
        "trend_years": trend["trend_years"],
        "vegetation_trend_ha_per_year": round(v["trend"]["slope"], 2) if v and v["trend"] else None,
        "yearly_level_ha": {y: round(val, 2) for y, val in trend["profile"]["level"].items()},
        "next_dry_season_water_ha": round(float(np.mean(pre)), 2) if pre else None,
        "past_dry_season_median_ha": round(float(np.median(hist_pre)), 2) if hist_pre else None,
        "backtest_water": w["backtest"],
        "backtest_vegetation": v["backtest"] if v else None,
        "method": ("Three methods are tried - " + "; ".join(f"{k}: {d}" for k, d in CANDIDATES.items())
                   + ". Each predicts the last two years from the data before them; the one with the "
                   "smallest error is used. The band is the 10th-90th percentile of its errors on the last "
                   "three held-out years. Rainfall is not used."),
        "caveat": ("These lakes are managed (sluice gates, sewage inflow, desilting), so this is what the "
                   "recent pattern implies if nothing changes - not a guarantee."),
    })
    return out


# ------------------------------------------------------------------ advice
def _safe(fn, *a):
    try:
        return fn(*a)
    except Exception as exc:  # noqa: BLE001 - optional evidence, report continues without it
        return {"_error": str(exc)}


def suggestions(lake_id, fc=None, status=None):
    """Rule-based protection suggestions; each one says which number triggered it."""
    from . import events as ev_mod
    from . import landcover_rings, buildings
    lake = _lake(lake_id)
    cap = lake["area_ha"]
    fc = fc or forecast(lake_id)
    status = status or la.lake_status(lake)
    tips = []

    def add(priority, title, action, evidence):
        tips.append({"priority": priority, "title": title, "action": action, "evidence": evidence})

    if fc.get("available"):
        slope = fc["trend_ha_per_year"]
        nxt, past = fc["next_dry_season_water_ha"], fc["past_dry_season_median_ha"]
        if cap and slope < -0.03 * cap:
            add("high", "Open water is shrinking year on year",
                "Survey the inflow channels (rajakaluve) for blockage or diversion, check the outlet/sluice gate "
                "for leakage, and plan desilting before the next monsoon.",
                f"Trend {slope:+.1f} ha/year ({fc['trend_pct_per_year']:+.1f}% of the outline per year).")
        if nxt is not None and past and nxt < 0.6 * past:
            add("high", "Next dry season is forecast to be well below normal",
                "Keep treated water (STP) inflow running through the dry months and avoid drawing water down "
                "for works in Mar-May.",
                f"Forecast Mar-May water {nxt:.1f} ha vs past median {past:.1f} ha.")
        vslope = fc.get("vegetation_trend_ha_per_year")
        if vslope is not None and cap and vslope > 0.02 * cap:
            add("medium", "Green growth inside the lake is increasing",
                "Schedule mechanical removal of water hyacinth / weeds and check for untreated sewage, "
                "which feeds weed growth.",
                f"Vegetation trend {vslope:+.1f} ha/year inside the outline.")
    veg = status.get("vegetation_ha")
    if veg is not None and cap and veg > 0.3 * cap:
        add("medium", "A large part of the lake is covered by plants",
            "De-weed and test water quality (DO, BOD) at the inlets.",
            f"Latest image: {veg:.1f} ha of green growth (~{min(100, round(100 * veg / cap))}% of the outline).")
    if status.get("status") == "persistent_degradation":
        add("high", "Below normal on several images in a row",
            "Send a field team to inspect the lake and its inlets/outlet; report to the lake's custodian "
            "agency (BBMP / BDA / Minor Irrigation).",
            "Status: persistent degradation.")
    elif status.get("status") == "below_seasonal_normal":
        add("medium", "Below the normal for this season",
            "Check whether water was released or diverted recently.",
            f"Latest {status.get('open_water_ha')} ha vs normal {status.get('expected_water_ha')} ha.")

    ev = _safe(ev_mod.lake_events, lake)
    if ev.get("available"):
        cutoff = (date.today() - timedelta(days=730)).isoformat()
        recent = [e for e in ev["events"] if e["end"] >= cutoff]
        drained = [e for e in recent if e["type"] == "water_removed"]
        inflow = [e for e in recent if e["type"] == "inflow_without_rain"]
        if drained:
            e = drained[0]
            add("high", "Water was removed without rain explaining it",
                "Ask the custodian agency whether the sluice was opened or the lake drained for works; if not, "
                "inspect for breaches or illegal pumping.",
                f"{e['start']} to {e['end']}: {e['change_ha']:+.1f} ha, {e['unexplained_ha']:+.1f} ha unexplained by rain.")
        if inflow:
            e = inflow[0]
            add("medium", "Water was added without rain",
                "Check the source of the inflow (sewage, STP outflow, diversion) and sample its quality.",
                f"{e['start']} to {e['end']}: {e['change_ha']:+.1f} ha without matching rain.")

    land = _safe(landcover_rings.land_score, lake_id, cap)
    if isinstance(land, dict) and "_error" not in land and land.get("buffer_built_up_change_ha", 0) > 0.5:
        add("high" if land["components"]["buffer"] > 40 else "medium",
            "Built-up land is growing near the shore",
            "Survey the 75 m buffer (NGT 2016 order) for encroachment and fence/mark the lake boundary.",
            land["reason"])
    bld = _safe(buildings.lake_buildings, lake_id)
    if bld.get("available"):
        z = bld["zones"]
        first = next(iter(z.values()), None)
        if first and first["change_ha"] > 0.5:
            add("medium", "New buildings close to the lake",
                "Cross-check new footprints against approved building plans.",
                f"Building footprint {first['change_ha']:+.2f} ha in the nearest zone ({bld['compare'][0]} vs {bld['compare'][1]}).")

    n_clear = len(la.lake_rows(lake_id))
    if n_clear < 30:
        add("low", "Few clear satellite images",
            "Add a ground survey or drone flight to confirm the satellite numbers.",
            f"Only {n_clear} clear images of this lake.")
    if not tips:
        add("low", "No warning signs", "Keep monitoring; the next check is due in 15 days.",
            "Trend, season and land-cover checks are all within normal limits.")
    order = {"high": 0, "medium": 1, "low": 2}
    tips.sort(key=lambda t: order[t["priority"]])
    return tips


def report(lake_id):
    """Everything the protection / validation report needs, in one call."""
    from . import accuracy
    lake = _lake(lake_id)
    if lake is None:
        return {"available": False, "reason": "Unknown lake."}
    fc = forecast(lake_id)
    status = la.lake_status(lake)
    meas = _safe(accuracy.measurement_accuracy, lake_id)
    meas.pop("points", None)
    rows = la.lake_rows(lake_id)
    return {
        "available": True, "lake_id": lake_id, "name": lake["name"], "outline_ha": lake["area_ha"],
        "generated": date.today().isoformat(),
        "status": status, "forecast": fc,
        "validation": {
            "measurement_vs_independent": meas,
            "forecast_backtest_water": fc.get("backtest_water"),
            "forecast_backtest_vegetation": fc.get("backtest_vegetation"),
            "clear_images": len(rows),
            "first_image": rows[0]["_date"].isoformat() if rows else None,
            "last_image": rows[-1]["_date"].isoformat() if rows else None,
        },
        "suggestions": suggestions(lake_id, fc, status),
        "next_review": (date.today() + timedelta(days=BULLETIN_DAYS)).isoformat(),
    }


# ------------------------------------------------------------------ bulletin
def bulletin(days=BULLETIN_DAYS, end=None):
    """Changes in the last `days` days for every featured lake (the 'live' report).

    end: last day of the window (default today). If no lake has a clear image
    in that window, the window is moved back to end on the newest image, and
    the reply says so.
    """
    featured = la.featured_ids()
    lakes = [l for l in la._load_lakes() if (featured is None or l["id"] in featured)
             and l["area_ha"] >= la.MIN_LAKE_HA and la.lake_rows(l["id"])]
    end = end or date.today()
    newest = max((la.lake_rows(l["id"])[-1]["_date"] for l in lakes), default=None)
    shifted = False
    if newest and newest < end - timedelta(days=days):
        end, shifted = newest, True
    start = end - timedelta(days=days)
    items = []
    for lake in lakes:
        rows = la.lake_rows(lake["id"])
        inside = [r for r in rows if start < r["_date"] <= end]
        if not inside:
            continue
        before = [r for r in rows if r["_date"] <= start]
        cur, prev = inside[-1], (before[-1] if before else None)
        cap = lake["area_ha"]
        change = None if prev is None else cur["_water"] - prev["_water"]
        normal, _ = la.seasonal_normal(lake["id"], cur["_date"])
        a = la.anomaly(lake["id"], cur["_date"])
        big = change is not None and abs(change) >= max(BIG_CHANGE_HA, BIG_CHANGE_FRAC * cap)
        items.append({
            "lake_id": lake["id"], "name": lake["name"], "outline_ha": round(cap, 1),
            "date": cur["_date"].isoformat(), "water_ha": round(cur["_water"], 2),
            "vegetation_ha": round(cur["_veg"], 2),
            "previous_date": prev["_date"].isoformat() if prev else None,
            "previous_water_ha": round(prev["_water"], 2) if prev else None,
            "change_ha": None if change is None else round(change, 2),
            "normal_ha": None if normal is None else round(normal, 2),
            "status": a.get("change_type"), "significant": bool(big),
        })
    rank = {"persistent_degradation": 0, "below_seasonal_normal": 1}
    items.sort(key=lambda i: (not i["significant"], rank.get(i["status"], 2), -(abs(i["change_ha"] or 0))))
    flagged = [i for i in items if i["significant"] or i["status"] in rank]
    return {"window_days": days, "start": (start + timedelta(days=1)).isoformat(), "end": end.isoformat(),
            "window_moved_to_newest_image": shifted, "lakes_measured": len(items),
            "lakes_flagged": len(flagged), "items": items,
            "next_bulletin": (date.today() + timedelta(days=days)).isoformat(),
            "rule": (f"Flagged when water changed by at least {BIG_CHANGE_HA:.0f} ha or "
                     f"{100 * BIG_CHANGE_FRAC:.0f}% of the outline since the image before the window, "
                     "or the lake is below its seasonal normal."),
            "live": la.live_status()}
