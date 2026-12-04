"""Make the small hover maps for every picture the website shows, in advance:
  * <lake>/<item>_regions.png   what is at each spot of a satellite picture
  * rings/<lake>/<item>_zones.png   which shoreline ring each spot of a land-cover map is in
Normally each is made the first time someone hovers a picture (~1 min for satellite pictures).

Run from the project root (internet needed; existing maps are skipped):
    python ai_agent/scripts/prerender_regions.py
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ai_agent.app import imagery, landcover_rings as lr, lake_analytics as la   # noqa: E402


def main():
    t0, done, failed = time.time(), 0, 0
    web = imagery.WEB_DIR
    ids = sorted(la.featured_ids())
    for n, lake_id in enumerate(ids, start=1):
        # every picture already rendered for this lake (yearly, overview, events, other dates)
        for meta in sorted((web / lake_id).glob("*.json")):
            item = meta.stem
            if (web / lake_id / f"{item}_regions.png").exists():
                continue
            try:
                imagery.regions(lake_id, item)
                done += 1
            except Exception as error:                  # noqa: BLE001 - one image never stops the rest
                failed += 1
                print(f"  {lake_id} {item}: {str(error)[:100]}", flush=True)
        for png in sorted((lr.CACHE_DIR / lake_id).glob("*_classes.png")):
            item = png.name[:-len("_classes.png")]
            try:
                lr.zones(lake_id, item)
            except Exception:                           # noqa: BLE001 - local scenes have no ring map
                pass
        print(f"[{n}/{len(ids)}] {lake_id} ({time.time() - t0:.0f} s)", flush=True)
    print(f"Made {done} region maps, {failed} failed.")


if __name__ == "__main__":
    main()
