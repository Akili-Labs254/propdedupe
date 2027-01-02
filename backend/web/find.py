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
import uuid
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
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s.]{2,}$")


def normalize_phone(raw: Optional[str]) -> Optional[str]:
    """A number WhatsApp can open, as +<country><number>, or None.

    The whole product is a WhatsApp message, so a number we can't reach is
    a lost customer. Kenyan mobiles are accepted however people write them
    (0712..., 712..., 254712..., +254 0712...). Anything else needs its
    country code: a UK 07700 900123 can't be told from a mistyped Kenyan
    number.
    """
    s = re.sub(r"[\s\-().]", "", raw or "")
    if s.startswith("00"):
        s = "+" + s[2:]
    ke = re.match(r"^(?:\+?2540?|0)?([17]\d{8})$", s, re.ASCII)
    if ke:
        return "+254" + ke.group(1)
    if s.startswith("+254"):
        return None        # Kenyan code, but not a valid mobile
    return s if re.match(r"^\+[1-9]\d{7,14}$", s, re.ASCII) else None

# Two tags travel form -> results -> request and are stored with it:
#   ref  the CHANNEL that brought the visitor ("fb-kilimani", "tiktok"),
#        from the landing URL. base.html stashes it in sessionStorage on
#        arrival, and find.html copies it into the form, so it survives
#        the visitor browsing three pages before tapping a shortlist link.
#   via  the PLACEMENT they tapped ("property", "segment", "header").
# Kept apart on purpose: if placements used ?ref=, the first one tapped
# would be stashed as the session's channel and mislabel every outbound
# click after it.
REF_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


def clean_ref(ref: Optional[str]) -> Optional[str]:
    ref = (ref or "").strip().lower()
    return ref if REF_RE.match(ref) else None


def budget_for(price) -> Optional[str]:
    """The BUDGETS bucket a monthly rent falls in, for prefilled links."""
    if price is None:
        return None
    try:
        p = float(price)
    except (TypeError, ValueError):
        return None
    for key, (_, lo, hi) in BUDGETS.items():
        if (lo is None or p >= lo) and (hi is None or p < hi):
            return key
    return None


def beds_for(bedrooms) -> Optional[str]:
    try:
        n = int(bedrooms)
    except (TypeError, ValueError):
        return None
    if n >= 4:
        return "4"
    return str(n) if n >= 1 else None


def find_link(suburb: Optional[str] = None, bedrooms=None, price=None,
              via: Optional[str] = None) -> str:
    """A link to the short form, filled in from what the visitor was
    looking at: '/find/results?quick=1&areas=langata&beds=2&via=property'.
    With no area to go on, the full questions at /find."""
    from urllib.parse import urlencode
    params = [("quick", "1")] if suburb else []
    if suburb:
        params.append(("areas", suburb))
    b = beds_for(bedrooms)
    if b:
        params.append(("beds", b))
    bud = budget_for(price)
    if bud:
        params.append(("budget", bud))
    v = clean_ref(via)
    if v:
        params.append(("via", v))
    return (("/find/results" if suburb else "/find")
            + ("?" + urlencode(params) if params else ""))


def budget_links(suburb: str, bedrooms=None, via: Optional[str] = None,
                 low=None, high=None) -> List[tuple]:
    """[(label, short-form link)] per budget, for buttons on a suburb page.
    `low`/`high` (the suburb's usual price range) drop budgets nobody could
    rent on there: no "Under 20k" button in Kilimani."""
    out = []
    for key, (label, lo, hi) in BUDGETS.items():
        if low and hi is not None and hi <= float(low):
            continue
        if high and lo is not None and lo >= float(high):
            continue
        out.append((label, find_link(suburb, bedrooms, lo or 1, via)))
    return out


templates.env.globals["find_link"] = find_link
templates.env.globals["budget_links"] = budget_links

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


def _change_link(c, tags=None) -> str:
    """'← Change answers' goes back to the form with the answers kept."""
    from urllib.parse import urlencode
    params = [("areas", a) for a in c["areas"]]
    if c["budget"]:
        params.append(("budget", c["budget"]))
    if c["beds"] and c["beds"] != "any":
        params.append(("beds", c["beds"]))
    params += sorted((tags or {}).items())
    return "/find" + ("?" + urlencode(params) if params else "")


def _tags(ref: Optional[str], via: Optional[str]) -> Dict[str, str]:
    """{"ref": .., "via": ..} with junk and empties dropped."""
    out = {"ref": clean_ref(ref), "via": clean_ref(via)}
    return {k: v for k, v in out.items() if v}


def _results_context(c, matches, error=None, form=None, tags=None,
                     ask=False, beds_picked=None):
    """`ask`: the visitor skipped /find (an ad link names only the area), so
    the contact form must collect bedrooms and budget itself. Without them
    there is nothing to call an agent about. `beds_picked` is their actual
    choice, None until they make one: c["beds"] turns missing into "any"."""
    return {
        "ask": ask, "beds_picked": beds_picked,
        "c": c, "matches": matches, "error": error, "form": form or {},
        "tags": tags or {}, "change_link": _change_link(c, tags),
        "BUDGETS": BUDGETS, "BEDS": BEDS,
        "area_labels": [display_name(a) for a in c["areas"]],
        "must_labels": [MUST_HAVES[m].lower() for m in c["must"]],
    }


@router.get("/find")
def find_form(request: Request,
              areas: List[str] = Query([]),
              budget: Optional[str] = Query(None),
              beds: Optional[str] = Query(None),
              ref: Optional[str] = Query(None),
              via: Optional[str] = Query(None)):
    db = get_client()
    suburbs = _rent_suburbs(db)
    known = {r["suburb"] for r in suburbs}
    # Prefill from a link ("Get a checked shortlist of Langata 2-beds"):
    # only values the form offers survive, same as clean_criteria.
    pre = clean_criteria(None, [a for a in areas if a.strip().lower() in known],
                         budget, beds, [], None)
    pills = suburbs[:AREA_CHOICES]
    shown = {r["suburb"] for r in pills}
    # A prefilled suburb outside the top pills still gets a ticked pill.
    pills = [r for r in suburbs if r["suburb"] in pre["areas"]
             and r["suburb"] not in shown] + pills
    return templates.TemplateResponse(request, "find.html", {
        "pre": pre, "tags": _tags(ref, via),
        "areas": pills, "all_areas": suburbs,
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
                 area_other: Optional[str] = Query(None),
                 quick: Optional[str] = Query(None),  # short form, prefilled
                 ref: Optional[str] = Query(None),
                 via: Optional[str] = Query(None)):
    db = get_client()
    known = ({r["suburb"] for r in _rent_suburbs(db)} if area_other else None)
    c = clean_criteria(where, areas, budget, beds, must, when,
                       other=area_other, known=known)
    # Only an area we don't index: samples from all over Nairobi would be
    # a lie about what they asked for. Show none and say why.
    matches = [] if (c["other"] and not c["areas"]) else sample_matches(db, c)
    return templates.TemplateResponse(
        request, "find_results.html",
        _results_context(c, matches, tags=_tags(ref, via),
                         ask=bool(quick) or not c["budget"],
                         beds_picked=beds if beds in BEDS else None))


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
                 ref: Optional[str] = Form(None),
                 via: Optional[str] = Form(None),
                 ask: Optional[str] = Form(None),  # came from the ad version
                 shown: List[str] = Form([])):
    # The results page already moved a recognised typed area into
    # `areas`; whatever arrives as area_other is the unrecognised rest.
    c = clean_criteria(where, areas, budget, beds, must, when,
                       other=area_other, known=None)
    if website.strip():
        # A bot filled the hidden field. Look successful, store nothing.
        return RedirectResponse("/find/thanks", status_code=303)

    phone, email = phone.strip(), email.strip()
    number = normalize_phone(phone)
    error = None
    if not number:
        error = ("Please check your WhatsApp number, e.g. 0712 345 678. "
                 "If it isn't Kenyan, start with the country code, e.g. +44 7700 900123.")
    elif email and not EMAIL_RE.match(email):
        error = "That email doesn't look right. Fix it or leave it empty."
    elif not consent:
        error = "Please tick the box so we can contact you about your shortlist."
    elif ask and not (c["budget"] and beds in BEDS):
        error = "Please pick your bedrooms and budget so we know what to look for."
    if error:
        db = get_client()
        return templates.TemplateResponse(
            request, "find_results.html",
            _results_context(c, [] if (c["other"] and not c["areas"])
                             else sample_matches(db, c), error=error,
                             form={"phone": phone, "name": name, "email": email},
                             tags=_tags(ref, via), ask=bool(ask),
                             beds_picked=beds if beds in BEDS else None),
            status_code=422)

    row = {
        "where_now": c["where"], "areas": c["areas"], "budget": c["budget"],
        "bedrooms": c["beds"], "must_haves": c["must"], "move_when": c["when"],
        "other_area": c["other"],
        "name": name.strip()[:80] or None, "phone": number,
        "email": email.strip()[:120] or None, "consent": True,
        "shown_slugs": [s for s in shown if s][:SAMPLE_SIZE],
    }
    tags = _tags(ref, via)
    row.update(tags)
    # One plain insert, no retry: a retried insert after a lost response
    # would store the request twice (with_retry's own warning). The one
    # exception: PGRST204 (no such column) means nothing was written, so
    # if the ref/via columns haven't been added yet, store the request
    # without them rather than lose a customer over a tracking tag.
    db = get_client()
    try:
        db.table("shortlist_requests").insert(row).execute()
    except Exception as e:
        if getattr(e, "code", None) != "PGRST204" or not tags:
            raise
        for k in tags:
            row.pop(k)
        db.table("shortlist_requests").insert(row).execute()
    # The random token marks a request that was really stored: only then
    # does the thanks page report an ad conversion (not for honeypot bots
    # or someone opening /find/thanks directly).
    return RedirectResponse(f"/find/thanks?r={uuid.uuid4().hex}",
                            status_code=303)


@router.get("/find/thanks")
def find_thanks(request: Request, r: Optional[str] = Query(None)):
    token = r if re.match(r"^[0-9a-f]{32}$", r or "") else None
    return templates.TemplateResponse(request, "find_thanks.html",
                                      {"request_token": token})
