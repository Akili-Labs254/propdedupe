"""/reports/{slug}: dated data reports, the page journalists link to.

Numbers are a SNAPSHOT stored as JSON in backend/web/reports/, not live
queries: a figure someone has quoted in print must not change under them
at the next rebuild. A new report is a new JSON file with its own slug;
old ones stay exactly as published.
"""
import json
import os
from functools import lru_cache
from typing import List, Optional

from fastapi import APIRouter, HTTPException, Request

from backend.web.routes import templates
from backend.web.segments import display_name

router = APIRouter(include_in_schema=False)

REPORTS_DIR = os.path.join(os.path.dirname(__file__), "reports")


def report_slugs() -> List[str]:
    """Every published report's slug, from the JSON files on disk."""
    try:
        return sorted(f[:-5] for f in os.listdir(REPORTS_DIR) if f.endswith(".json"))
    except FileNotFoundError:
        return []


def _pct(adverts: int, listings: int) -> int:
    return round(100 * (adverts - listings) / adverts) if adverts else 0


@lru_cache(maxsize=None)
def load_report(slug: str) -> Optional[dict]:
    # Membership check first: the slug comes from the URL, and must never
    # be joined into a path unless it names a file we actually ship.
    if slug not in report_slugs():
        return None
    with open(os.path.join(REPORTS_DIR, f"{slug}.json"), encoding="utf-8") as fh:
        r = json.load(fh)
    s = r["snapshot"]
    s["repeat_pct"] = _pct(s["adverts"], s["listings"])
    s["rent_repeat_pct"] = _pct(s["rent_adverts"], s["rent_listings"])
    s["sale_repeat_pct"] = _pct(s["sale_adverts"], s["sale_listings"])
    for row in r["repeats_by_suburb"]:
        row["repeat_pct"] = _pct(row["adverts"], row["listings"])
        row["per_listing"] = round(row["adverts"] / row["listings"], 1)
    r["repeats_by_suburb"].sort(key=lambda x: (-x["repeat_pct"], x["suburb"]))
    r["two_bed"].sort(key=lambda x: (x["median"], x["suburb"]))
    return r


@router.get("/reports/{slug}")
def report(request: Request, slug: str):
    r = load_report(slug)
    if r is None:
        raise HTTPException(status_code=404, detail="Not found")
    return templates.TemplateResponse(request, "report.html", {
        "r": r, "s": r["snapshot"], "display_name": display_name,
    })
