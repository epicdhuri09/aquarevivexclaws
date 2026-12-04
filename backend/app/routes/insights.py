"""Monthly data, next-year forecast, protection report and the 15-day bulletin.

JSON, CSV and PDF versions. All numbers come from the AI service (port 8001);
nothing here is mock data. The PDFs are meant to be sent to the lake's
custodian agency (BBMP / BDA / Minor Irrigation / KTCDA).
"""
import csv
import io
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (HRFlowable, Paragraph, SimpleDocTemplate, Spacer,
                                Table, TableStyle)
from sqlalchemy.orm import Session

from ..database import get_db
from ..services import agent_client
from .dashboard import SLOW, _bbox, _get_wb, find_wb, waterbody_index

router = APIRouter(tags=["insights"])


# ------------------------------------------------------------------ JSON
async def _lake_call(path, waterbody_id, db, timeout=SLOW):
    wb = _get_wb(db, waterbody_id)
    data = await agent_client.call_real(path, {"bbox": _bbox(wb)}, timeout=timeout)
    data["waterbody_id"] = waterbody_id
    return data, wb


@router.get("/api/waterbodies/{waterbody_id}/monthly")
async def lake_monthly(waterbody_id: str, db: Session = Depends(get_db)):
    return (await _lake_call("/agent/monthly", waterbody_id, db))[0]


@router.get("/api/waterbodies/{waterbody_id}/forecast")
async def lake_forecast(waterbody_id: str, db: Session = Depends(get_db)):
    return (await _lake_call("/agent/forecast", waterbody_id, db))[0]


@router.get("/api/waterbodies/{waterbody_id}/protection")
async def lake_protection(waterbody_id: str, db: Session = Depends(get_db)):
    return (await _lake_call("/agent/protection_report", waterbody_id, db, timeout=600.0))[0]


async def _bulletin(days, end, db):
    data = await agent_client.call_real("/agent/bulletin", {"days": days, "end": end}, timeout=SLOW)
    geo = await agent_client.call_real("/agent/geojson", {})
    index, ids = waterbody_index(db), {}
    for f in geo["features"]:
        p = f["properties"]
        wb = find_wb(index, p["lon"], p["lat"])
        if wb:
            ids[p["lake_id"]] = wb.id
    for item in data["items"]:
        item["waterbody_id"] = ids.get(item["lake_id"])
    return data


@router.get("/api/bulletin")
async def bulletin(days: int = 15, end: Optional[str] = None, db: Session = Depends(get_db)):
    return await _bulletin(days, end, db)


# ------------------------------------------------------------------ CSV
def _csv_response(rows, fields, filename):
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def _slug(name):
    return "".join(c if c.isalnum() else "_" for c in (name or "lake")).strip("_").lower()


@router.get("/api/waterbodies/{waterbody_id}/monthly.csv")
async def lake_monthly_csv(waterbody_id: str, db: Session = Depends(get_db)):
    data, wb = await _lake_call("/agent/monthly", waterbody_id, db)
    fields = ["month", "water_ha", "vegetation_ha", "water_pct", "vegetation_pct", "images", "cloudy_images"]
    return _csv_response(data["months"], fields, f"{_slug(data.get('name') or wb.name)}_monthly.csv")


@router.get("/api/waterbodies/{waterbody_id}/forecast.csv")
async def lake_forecast_csv(waterbody_id: str, db: Session = Depends(get_db)):
    data, wb = await _lake_call("/agent/forecast", waterbody_id, db)
    fields = ["month", "water_ha", "water_low_ha", "water_high_ha",
              "vegetation_ha", "vegetation_low_ha", "vegetation_high_ha"]
    return _csv_response(data.get("points", []), fields, f"{_slug(data.get('name') or wb.name)}_forecast.csv")


@router.get("/api/bulletin.csv")
async def bulletin_csv(days: int = 15, end: Optional[str] = None, db: Session = Depends(get_db)):
    data = await _bulletin(days, end, db)
    fields = ["name", "date", "water_ha", "previous_date", "previous_water_ha", "change_ha",
              "normal_ha", "vegetation_ha", "status", "significant", "outline_ha"]
    return _csv_response(data["items"], fields, f"aquarevive_bulletin_{data['end']}.csv")


# ------------------------------------------------------------------ PDF
_S = getSampleStyleSheet()
TITLE = ParagraphStyle("t", parent=_S["Title"], fontSize=17, textColor=colors.HexColor("#0a1929"))
H2 = ParagraphStyle("h", parent=_S["Heading2"], fontSize=12, textColor=colors.HexColor("#0c2438"))
BODY = ParagraphStyle("b", parent=_S["Normal"], fontSize=9.5, leading=13)
SMALL = ParagraphStyle("s", parent=_S["Normal"], fontSize=8, leading=10, textColor=colors.HexColor("#5a6b7c"))
CELL = ParagraphStyle("c", parent=_S["Normal"], fontSize=8, leading=10)
PRIO = {"high": "#b42318", "medium": "#dc6803", "low": "#15803d"}
STATUS = {"persistent_degradation": "Persistent degradation", "below_seasonal_normal": "Below seasonal normal",
          "normal_for_season": "Normal for season", "above_seasonal_normal": "Above seasonal normal",
          "normal_too_small": "Too small to judge", "insufficient_history": "Not enough history",
          "stale_data": "No recent image"}


def _fmt(v, unit=" ha", d=1):
    return "-" if v is None else f"{v:.{d}f}{unit}"


def _table(rows, widths, header_bg="#0c2438"):
    head = [Paragraph(f'<font color="white"><b>{c}</b></font>', CELL) for c in rows[0]]
    body = [[Paragraph(str(c), CELL) for c in r] for r in rows[1:]]
    t = Table([head, *body], colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(header_bg)),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#c9d3dd")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f4f7fa")]),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return t


def _pdf(elements, filename):
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, topMargin=16 * mm, bottomMargin=16 * mm,
                      leftMargin=16 * mm, rightMargin=16 * mm, title=filename).build(elements)
    buf.seek(0)
    return StreamingResponse(buf, media_type="application/pdf",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def _header(title, subtitle):
    now = datetime.now(timezone.utc).strftime("%d %B %Y, %H:%M UTC")
    return [Paragraph(title, TITLE), Paragraph(f"{subtitle}<br/>Generated {now} by AquaRevive "
                                               "(Sentinel-2 satellite measurements)", SMALL),
            HRFlowable(width="100%", color=colors.HexColor("#c9d3dd")), Spacer(1, 6)]


@router.get("/api/waterbodies/{waterbody_id}/protection.pdf")
async def lake_protection_pdf(waterbody_id: str, db: Session = Depends(get_db)):
    r, wb = await _lake_call("/agent/protection_report", waterbody_id, db, timeout=600.0)
    name = r.get("name") or wb.name
    st, fc, val = r["status"], r["forecast"], r["validation"]
    el = _header(f"Lake protection &amp; data validation report: {name}",
                 f"Outline {r['outline_ha']:.1f} ha · {val['clear_images']} clear images "
                 f"({val['first_image']} to {val['last_image']}) · next review due {r['next_review']}")

    el.append(Paragraph("1. Current condition", H2))
    el.append(_table([["Latest image", "Open water", "Normal for season", "Green growth", "Status"],
                      [st.get("date") or "-", _fmt(st.get("open_water_ha")), _fmt(st.get("expected_water_ha")),
                       _fmt(st.get("vegetation_ha")), STATUS.get(st.get("status"), st.get("status") or "-")]],
                     [30 * mm, 30 * mm, 36 * mm, 30 * mm, 52 * mm]))

    el.append(Paragraph("2. Suggested actions to protect the lake", H2))
    rows = [["Priority", "Finding", "Suggested action", "Evidence"]]
    for t in r["suggestions"]:
        rows.append([f'<font color="{PRIO[t["priority"]]}"><b>{t["priority"].upper()}</b></font>',
                     t["title"], t["action"], t["evidence"]])
    el.append(_table(rows, [17 * mm, 40 * mm, 64 * mm, 57 * mm]))

    el.append(Paragraph("3. Forecast for the next 12 months", H2))
    if fc.get("available"):
        el.append(Paragraph(
            f"Method used: <b>{fc['method_description']}</b> (chosen because it had the smallest error when "
            f"predicting the last two years from earlier data). Recent trend {fc['trend_ha_per_year']:+.1f} ha/year "
            f"over {fc['trend_years'][0]}-{fc['trend_years'][-1]}. Forecast dry-season (Mar-May) water "
            f"{_fmt(fc['next_dry_season_water_ha'])} vs past median {_fmt(fc['past_dry_season_median_ha'])}.", BODY))
        el.append(Spacer(1, 4))
        rows = [["Month", "Open water (likely)", "Range (80%)", "Green growth (likely)"]]
        for p in fc["points"]:
            rows.append([p["label"], _fmt(p["water_ha"]), f"{p['water_low_ha']:.1f} - {p['water_high_ha']:.1f} ha",
                         _fmt(p.get("vegetation_ha"))])
        el.append(_table(rows, [35 * mm, 45 * mm, 50 * mm, 48 * mm]))
        el.append(Paragraph(fc["caveat"], SMALL))
    else:
        el.append(Paragraph(f"No forecast: {fc.get('reason')}", BODY))

    el.append(Paragraph("4. Data validation", H2))
    m = val.get("measurement_vs_independent") or {}
    names = {"dw": "Google Dynamic World", "jrc": "JRC Global Surface Water", "s1": "Sentinel-1 radar"}
    rows = [["Independent dataset", "Dates compared", "Correlation r", "Typical difference", "Agree"]]
    for k, label in names.items():
        a = (m.get("by_reference") or {}).get(k)
        if a and a.get("n"):
            rows.append([label, a["n"], f"{a['pearson_r']:.2f}" if a.get("pearson_r") is not None else "-",
                         _fmt(a.get("median_abs_diff_ha")), f"{a['agree_pct']:.0f}%"])
    if len(rows) > 1:
        el.append(_table(rows, [50 * mm, 28 * mm, 28 * mm, 36 * mm, 36 * mm]))
        el.append(Paragraph(f"Agreement rule: {m.get('agreement_rule', '')}. {m.get('note', '')}", SMALL))
    else:
        el.append(Paragraph("No cross-check with independent datasets for this lake yet "
                            "(run ai_agent/scripts/gee_crosscheck.py).", BODY))
    for key, label in (("forecast_backtest_water", "Open-water forecast"),
                       ("forecast_backtest_vegetation", "Green-growth forecast")):
        b = val.get(key)
        if b:
            verdict = ("better than" if b["beats_naive"] else "not better than") if b["beats_naive"] is not None \
                else "the same as"
            el.append(Paragraph(
                f"<b>{label} back-test</b>: trained on data up to {b['trained_until']} and asked to predict the "
                f"{b['months_tested']} measured months after it. Typical error {_fmt(b['mae_ha'])} "
                f"({b['mae_pct_of_outline']}% of the outline), {verdict} simply repeating the same month last year "
                f"({_fmt(b['naive_mae_ha'])}). {b['inside_band_pct']:.0f}% of the real values fell inside the "
                "forecast range.", BODY))
    el.append(Spacer(1, 8))
    el.append(Paragraph("Satellite measurements are 10 m (2017+) or ~20 m (2015-16) pixels; cloudy dates are "
                        "skipped, not guessed. Findings should be confirmed on the ground before action.", SMALL))
    return _pdf(el, f"{_slug(name)}_protection_report.pdf")


@router.get("/api/bulletin.pdf")
async def bulletin_pdf(days: int = 15, end: Optional[str] = None, db: Session = Depends(get_db)):
    b = await _bulletin(days, end, db)
    el = _header(f"{b['window_days']}-day lake change bulletin",
                 f"Period {b['start']} to {b['end']} · {b['lakes_measured']} lakes with a clear image · "
                 f"{b['lakes_flagged']} flagged · next bulletin {b['next_bulletin']}")
    if b["window_moved_to_newest_image"]:
        el.append(Paragraph("No clear satellite image in the most recent days (cloud); the period was moved "
                            "back to end on the newest clear image.", SMALL))
    el.append(Paragraph(b["rule"], BODY))
    el.append(Spacer(1, 4))
    rows = [["Lake", "Image date", "Open water", "Change since previous image", "Normal", "Status"]]
    for i in b["items"]:
        ch = "-" if i["change_ha"] is None else f"{i['change_ha']:+.1f} ha (since {i['previous_date']})"
        flag = "<b>!</b> " if i["significant"] else ""
        rows.append([flag + i["name"], i["date"], _fmt(i["water_ha"]), ch, _fmt(i["normal_ha"]),
                     STATUS.get(i["status"], i["status"] or "-")])
    el.append(_table(rows, [40 * mm, 22 * mm, 22 * mm, 42 * mm, 20 * mm, 32 * mm]))
    el.append(Spacer(1, 6))
    el.append(Paragraph("! = water changed by a large amount since the image before the period. Each lake's full "
                        "report (with suggested actions) can be downloaded from its page on the AquaRevive site.",
                        SMALL))
    return _pdf(el, f"aquarevive_bulletin_{b['end']}.pdf")
