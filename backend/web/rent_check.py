"""/rent-checker: "is this rent normal?" for a place someone was quoted.

Works for any home, including ones from an agent's WhatsApp or a Facebook
group, so it's useful every time someone views a place, not only while
they browse listings. It also doesn't go out of date between scrapes the
way a listings feed does: typical rents move slowly.

"Normal" is the middle half of the adverts (25th to 75th percentile).
suburb_stats' low/high are the 5th and 95th, which is right for "most are
between" but useless here: in Westlands it would call any 2-bed from 60k
to 280k normal.

Two pages, so GoatCounter's page counts show use: /rent-checker (looked)
-> /rent-checker/result (got an answer). GoatCounter counts a page under
its canonical, so the quoted rents never split the count.
"""
import re
from bisect import bisect_left, bisect_right
from typing import List, Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request

from backend.db.client import get_client
from backend.web.routes import cached, templates
from backend.web.segments import display_name, suburb_totals

router = APIRouter(include_in_schema=False)

MIN_ADVERTS = 20        # fewer than this and we say we don't know
BEDS = ("1", "2", "3", "4", "5")
RENT_MIN, RENT_MAX = 3_000, 5_000_000
PAGE = 1000             # PostgREST's row cap per request
# Below this share of the cheap end of normal, the likeliest explanations
# are a scam, a wrong bedroom count or a per-night price.
SUSPICIOUS = 0.6


def parse_rent(raw: Optional[str]) -> Optional[int]:
    """'65,000', 'KSh 65000', '65k', '65000/=' -> 65000; otherwise None."""
    s = re.sub(r"[\s,]", "", (raw or "").lower())
    s = re.sub(r"^(?:kshs?|kes|sh)\.?|/[-=]?$", "", s)
    m = re.match(r"^(\d{1,8}(?:\.\d{1,2})?)(k?)$", s, re.ASCII)
    if not m:
        return None
    value = float(m.group(1)) * (1000 if m.group(2) else 1)
    return int(value) if RENT_MIN <= value <= RENT_MAX else None


def fetch_rents(db, suburb: str, beds: int) -> List[int]:
    """Every advertised rent for one area and bedroom count, ascending."""
    out, offset = [], 0
    while True:
        rows = (db.table("properties").select("price")
                .eq("status", "active").eq("category", "rent")
                .eq("suburb", suburb).eq("bedrooms", beds)
                .gt("price", 0)
                .order("price").order("id")
                .range(offset, offset + PAGE - 1).execute()).data
        out += [int(r["price"]) for r in rows]
        if len(rows) < PAGE:
            return out
        offset += PAGE


def judge(rent: int, rents: List[int]) -> Optional[dict]:
    """Where `rent` sits among `rents` (sorted), or None if too few."""
    n = len(rents)
    if n < MIN_ADVERTS:
        return None

    def at(share):
        return rents[min(n - 1, int(share * n))]

    low, median, high, top = at(.25), at(.5), at(.75), at(.95)
    if rent < low * SUSPICIOUS:
        verdict = "very_low"
    elif rent < low:
        verdict = "low"
    elif rent <= high:
        verdict = "normal"
    elif rent <= top:
        verdict = "high"
    else:
        verdict = "very_high"
    return {
        "verdict": verdict, "low": low, "median": median, "high": high,
        "count": n,
        "cheaper_pct": round(100 * bisect_left(rents, rent) / n),
        "dearer_pct": round(100 * (n - bisect_right(rents, rent)) / n),
    }


def check_link(suburb: Optional[str], bedrooms, price=None) -> Optional[str]:
    """Link to an answer (or, with no price, a part-filled form). None when
    the page doesn't know enough to ask."""
    if not suburb or str(bedrooms) not in BEDS:
        return None
    params = {"area": suburb, "beds": bedrooms}
    if price:
        params["rent"] = int(price)
        return "/rent-checker/result?" + urlencode(params)
    return "/rent-checker?" + urlencode(params)


templates.env.globals["check_link"] = check_link


def _areas(db) -> List[str]:
    rows = cached("rent_check:areas", lambda: suburb_totals(db, "rent")) or []
    return sorted(r["suburb"] for r in rows
                  if (r.get("property_count") or 0) >= MIN_ADVERTS)


def _page(request, areas, area, beds, rent_raw, status=200, **extra):
    return templates.TemplateResponse(request, "rent_check.html", {
        "areas": areas, "area": area, "beds": beds, "rent_raw": rent_raw or "",
        "BEDS": BEDS, "display_name": display_name,
        "area_name": display_name(area) if area else None,
        "result": None, "answered": False, "error": None, "rent": None,
        **extra}, status_code=status)


@router.get("/rent-checker")
def rent_checker(request: Request,
                 area: Optional[str] = Query(None),
                 beds: Optional[str] = Query(None)):
    areas = _areas(get_client())
    area = (area or "").strip().lower()
    return _page(request, areas, area if area in areas else None,
                 beds if beds in BEDS else None, None)


@router.get("/rent-checker/result")
def rent_checker_result(request: Request,
                        area: Optional[str] = Query(None),
                        beds: Optional[str] = Query(None),
                        rent: Optional[str] = Query(None)):
    db = get_client()
    areas = _areas(db)
    area = (area or "").strip().lower()
    # A property page can link here for an area too small for the list.
    # It gets an honest "not enough adverts", so only the shape is checked.
    if not re.match(r"^[a-z0-9][a-z0-9 .'&-]{0,59}$", area):
        area = None
    beds = beds if beds in BEDS else None
    amount = parse_rent(rent)
    error = None
    if not area or not beds:
        error = "Pick the area and the number of bedrooms."
    elif not amount:
        error = "Type the full monthly rent, e.g. 65,000 or 65k."
    if error:
        return _page(request, areas, area, beds, rent, 422, error=error)

    rents = cached(f"rent_check:{area}:{beds}",
                   lambda: fetch_rents(db, area, int(beds)) or None) or []
    return _page(request, areas, area, beds, rent, answered=True,
                 rent=amount, result=judge(amount, rents))
