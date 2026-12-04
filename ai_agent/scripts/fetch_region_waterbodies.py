"""Download every waterbody outline in greater Bengaluru (beyond BBMP) once.

The map and the chatbot can show the live status of ANY waterbody (app/anywhere.py).
Asking OpenStreetMap for each map view is slow when its servers are busy, so this
saves the whole region once; anywhere.py then answers from the file and only asks
OpenStreetMap for places outside it.

Region (default): 12.40-13.60 N, 77.00-78.40 E - Bengaluru Urban and Rural,
Hoskote, Anekal, Devanahalli, Nelamangala, Ramanagara edge (covers the CLaWS
Hoskote watersheds). Downloaded in 0.3 degree tiles so each request stays small.

Writes ai_agent/data/lakes/region_waterbodies.geojson  (c) OpenStreetMap contributors, ODbL

Run from the project root (internet needed, 5-30 minutes):
    python ai_agent/scripts/fetch_region_waterbodies.py
    python ai_agent/scripts/fetch_region_waterbodies.py --bbox 12.4 77.0 13.6 78.4 --min-ha 0.5
It is safe to stop and re-run: finished tiles are kept in reports/anywhere/osm.
"""

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
OUT = ROOT / "data" / "lakes" / "region_waterbodies.geojson"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bbox", nargs=4, type=float, default=[12.40, 77.00, 13.60, 78.40],
                    metavar=("S", "W", "N", "E"))
    ap.add_argument("--tile", type=float, default=0.3)
    args = ap.parse_args()
    from ai_agent.app import anywhere as aw
    from shapely.geometry import shape

    s, w, n, e = args.bbox
    tiles = []
    y = s
    while y < n - 1e-9:
        x = w
        while x < e - 1e-9:
            tiles.append((round(y, 3), round(x, 3), round(min(y + args.tile, n), 3), round(min(x + args.tile, e), 3)))
            x += args.tile
        y += args.tile
    found = {}
    for i, t in enumerate(tiles, 1):
        for attempt in range(4):
            try:
                recs = aw._overpass(t)
                break
            except Exception as err:                      # noqa: BLE001 - busy server: wait, retry
                print(f"  tile {t}: {err}; retrying in {30 * (attempt + 1)} s", flush=True)
                time.sleep(30 * (attempt + 1))
        else:
            print(f"  tile {t}: gave up (re-run later)", flush=True)
            continue
        for r in recs:                                    # a lake on a tile edge comes twice: keep the larger
            if r["osm"] not in found or r["area_ha"] > found[r["osm"]]["area_ha"]:
                found[r["osm"]] = r
        print(f"tile {i}/{len(tiles)} {t}: {len(recs)} waterbodies (total {len(found)})", flush=True)

    feats = []
    for r in sorted(found.values(), key=lambda r: -r["area_ha"]):
        c = shape(r["geometry"]).representative_point()
        feats.append({"type": "Feature", "geometry": r["geometry"],
                      "properties": {"osm": r["osm"], "name": r["name"], "area_ha": r["area_ha"],
                                     "lat": round(c.y, 6), "lon": round(c.x, 6)}})
    OUT.write_text(json.dumps({"type": "FeatureCollection", "bbox_snwe": args.bbox,
                               "source": "(c) OpenStreetMap contributors, ODbL", "features": feats}),
                   encoding="utf-8")
    print(f"Saved {len(feats)} waterbodies to {OUT}")


if __name__ == "__main__":
    main()
