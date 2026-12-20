"""/find: the guided shortlist funnel (founding beta, rentals only).

A few tap-to-answer questions, a handful of live matches from the index,
then the offer: "we'll call the agents, confirm what's really available
at that price, and send you a checked shortlist". People leave their own
WhatsApp number and Terrence follows up by hand. No payments in code yet:
the point of the beta is to find out whether anyone wants this.

Three pages, so GoatCounter's ordinary page counts are the funnel:
/find (started) -> /find/results (finished the questions) -> /find/thanks
(left contact details). Paid is tracked by hand.

Personal data (name, phone, email) only ever arrives by POST and lives in
the shortlist_requests table, which anon cannot read (RLS, no policies).
The criteria travel in the results URL, which holds nothing personal.
"""
import re
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import RedirectResponse

from backend.db.client import get_client
from backend.dedup.adjacency import normalize_suburb
from backend.web.routes import templates
from backend.web.segments import display_name, suburb_totals

router = APIRouter(include_in_schema=False)

WHERE = {
    "nairobi": "I'm in Nairobi",
    "kenya": "Elsewhere in Kenya",
    "abroad": "Outside Kenya",
}
# key -> (label, min KSh, max KSh)
BUDGETS = {
    "u20": ("Under 20k", None, 20_000),
    "20-40": ("20k – 40k", 20_000, 40_000),
    "40-70": ("40k – 70k", 40_000, 70_000),
    "70-120": ("70k – 120k", 70_000, 120_000),
    "120+": ("120k and up", 120_000, None),
}
BEDS = {"any": "Any", "1": "1", "2": "2", "3": "3", "4": "4+"}
# Not filterable: features aren't reliable in scraped data. These are for
# the phone check, and the page says so.
MUST_HAVES = {
    "parking": "Parking",
    "dsq": "DSQ",
    "furnished": "Furnished",
    "water": "Reliable water",
    "security": "Gated / security",
    "pets": "Pets allowed",
}
WHEN = {
    "asap": "As soon as possible",
    "month": "Within a month",
    "later": "In 1–3 months",
    "looking": "Just looking",
}
MAX_AREAS = 5
AREA_CHOICES = 24          # suburbs offered on the form, biggest first
SAMPLE_SIZE = 6
CANDIDATES = 40            # pulled, then filtered to recently checked ones
# ADR 0010: a listing nobody has re-checked in 90 days isn't shown as
# live. The funnel sells "checked", so its samples must hold to that.
HORIZON_DAYS = 90
PHONE_RE = re.compile(r"^\+?[0-9][0-9 \-]{7,18}$")

CARD_FIELDS = ("id, title, slug, price, price_min, price_max, location, "
               "bedrooms, bathrooms, beds_min, beds_max, baths_min, baths_max, "
               "size_sqm, image_url, source_count, category, first_seen, suburb")


def clean_criteria(where: Optional[str], areas: List[str], budget: Optional[str],
                   beds: Optional[str], must: List[str],
                   when: Optional[str], other: Optional[str] = None,
                   known=None) -> Dict:
    """Keep only values the form offers. Anything else is dropped, not
    an error: the URL is shareable and people edit URLs.

    `other` is the typed "somewhere else" area. If it normalises to a
    suburb we index (`known`), it joins `areas` and filters the matches.
    If not ("Ruiru"), it is kept as text for the manual search and does
    not filter anything.
    """
    areas = [a.strip().lower() for a in areas if a and a.strip()]
    other = (other or "").strip()[:60]
    other_left = None
    if other:
        norm = normalize_suburb(other)
        if known is not None and norm in known:
            areas.append(norm)
        else:
            other_left = other
    return {
        "other": other_left,
        "where": where if where in WHERE else None,
        "areas": list(dict.fromkeys(areas))[:MAX_AREAS],
        "budget": budget if budget in BUDGETS else None,
        "beds": beds if beds in BEDS else "any",
        "must": [m for m in dict.fromkeys(must) if m in MUST_HAVES],
        "when": when if when in WHEN else None,
    }


def sample_matches(db, c: Dict) -> List[dict]:
    """Up to SAMPLE_SIZE active rentals matching the criteria, each with a
    listing re-checked within HORIZON_DAYS."""
    q = (db.table("properties").select(CARD_FIELDS)
         .eq("status", "active").eq("category", "rent"))
    if c["areas"]:
        q = q.in_("suburb", c["areas"])
    if c["budget"]:
        _, lo, hi = BUDGETS[c["budget"]]
        if lo is not None:
            q = q.gte("price", lo)
        if hi is not None:
            q = q.lte("price", hi)
    if c["beds"] == "4":
        q = q.gte("bedrooms", 4)
    elif c["beds"] != "any":
        q = q.eq("bedrooms", int(c["beds"]))
    candidates = (q.order("first_seen", desc=True).order("id", desc=True)
                  .limit(CANDIDATES).execute()).data
    if not candidates:
        return []
    cutoff = (datetime.now(timezone.utc) - timedelta(days=HORIZON_DAYS)).isoformat()
    fresh = (db.table("listings").select("property_id")
             .in_("property_id", [p["id"] for p in candidates])
             .eq("status", "active").gte("last_seen", cutoff)
             .execute()).data
    live = {r["property_id"] for r in fresh}
    return [p for p in candidates if p["id"] in live][:SAMPLE_SIZE]


def _rent_suburbs(db) -> List[dict]:
    """Every rent suburb with a segment page, biggest first."""
    try:
        return suburb_totals(db, "rent")
    except Exception:
        return []   # never 500 the form over the suburb list


def _results_context(c, matches, error=None, form=None):
    return {
        "c": c, "matches": matches, "error": error, "form": form or {},
        "BUDGETS": BUDGETS, "BEDS": BEDS,
        "area_labels": [display_name(a) for a in c["areas"]],
        "must_labels": [MUST_HAVES[m].lower() for m in c["must"]],
    }


@router.get("/find")
def find_form(request: Request):
    db = get_client()
    suburbs = _rent_suburbs(db)
    return templates.TemplateResponse(request, "find.html", {
        "areas": suburbs[:AREA_CHOICES], "all_areas": suburbs,
        "display_name": display_name,
        "WHERE": WHERE, "BUDGETS": BUDGETS, "BEDS": BEDS,
        "MUST_HAVES": MUST_HAVES, "WHEN": WHEN, "MAX_AREAS": MAX_AREAS,
    })


@router.get("/find/results")
def find_results(request: Request,
                 where: Optional[str] = Query(None),
                 areas: List[str] = Query([]),
                 budget: Optional[str] = Query(None),
                 beds: Optional[str] = Query(None),
                 must: List[str] = Query([]),
                 when: Optional[str] = Query(None),
                 area_other: Optional[str] = Query(None)):
    db = get_client()
    known = ({r["suburb"] for r in _rent_suburbs(db)} if area_other else None)
    c = clean_criteria(where, areas, budget, beds, must, when,
                       other=area_other, known=known)
    # Only an area we don't index: samples from all over Nairobi would be
    # a lie about what they asked for. Show none and say why.
    matches = [] if (c["other"] and not c["areas"]) else sample_matches(db, c)
    return templates.TemplateResponse(
        request, "find_results.html",
        _results_context(c, matches))


@router.post("/find/request")
def find_request(request: Request,
                 phone: str = Form(""),
                 name: str = Form(""),
                 email: str = Form(""),
                 consent: Optional[str] = Form(None),
                 website: str = Form(""),          # honeypot: humans leave it empty
                 where: Optional[str] = Form(None),
                 areas: List[str] = Form([]),
                 budget: Optional[str] = Form(None),
                 beds: Optional[str] = Form(None),
                 must: List[str] = Form([]),
                 when: Optional[str] = Form(None),
                 area_other: Optional[str] = Form(None),
                 shown: List[str] = Form([])):
    # The results page already moved a recognised typed area into
    # `areas`; whatever arrives as area_other is the unrecognised rest.
    c = clean_criteria(where, areas, budget, beds, must, when,
                       other=area_other, known=None)
    if website.strip():
        # A bot filled the hidden field. Look successful, store nothing.
        return RedirectResponse("/find/thanks", status_code=303)

    phone = phone.strip()
    error = None
    if not PHONE_RE.match(phone):
        error = "Please enter a WhatsApp number we can reach, e.g. 0712 345 678 or +44 7700 900123."
    elif not consent:
        error = "Please tick the box so we can contact you about your shortlist."
    if error:
        db = get_client()
        return templates.TemplateResponse(
            request, "find_results.html",
            _results_context(c, [] if (c["other"] and not c["areas"])
                             else sample_matches(db, c), error=error,
                             form={"phone": phone, "name": name, "email": email}),
            status_code=422)

    row = {
        "where_now": c["where"], "areas": c["areas"], "budget": c["budget"],
        "bedrooms": c["beds"], "must_haves": c["must"], "move_when": c["when"],
        "other_area": c["other"],
        "name": name.strip()[:80] or None, "phone": phone[:24],
        "email": email.strip()[:120] or None, "consent": True,
        "shown_slugs": [s for s in shown if s][:SAMPLE_SIZE],
    }
    # One plain insert, no retry: a retried insert after a lost response
    # would store the request twice (with_retry's own warning).
    get_client().table("shortlist_requests").insert(row).execute()
    return RedirectResponse("/find/thanks", status_code=303)


@router.get("/find/thanks")
def find_thanks(request: Request):
    return templates.TemplateResponse(request, "find_thanks.html", {})
