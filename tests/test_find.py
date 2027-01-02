"""/find: the shortlist funnel (founding beta).

What matters here: personal data is only stored with a valid number and
consent, bots get nothing stored, junk in the shareable URL is dropped
rather than erroring, and the sample "live matches" hold to ADR 0010's
rule that a listing nobody re-checked in 90 days isn't shown as live.
"""
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import backend.web.find as find
from backend.api.main import app


class FakeDB:
    """Queued responses per table; records inserts."""

    def __init__(self, responses=None):
        self.responses = {k: list(v) for k, v in (responses or {}).items()}
        self.inserted = []
        self._table = None

    def table(self, name):
        self._table = name
        return self

    def insert(self, row):
        self.inserted.append((self._table, row))
        return self

    @property
    def not_(self):
        return self

    def __getattr__(self, name):
        return lambda *a, **k: self

    def execute(self):
        queue = self.responses.get(self._table)
        if not queue:
            return SimpleNamespace(data=[], count=0)
        return SimpleNamespace(data=queue.pop(0), count=None)


def prop(pid, title):
    return {"id": pid, "title": title, "slug": f"slug-{pid}", "price": 45000,
            "price_min": 45000, "price_max": 45000, "location": "South B",
            "bedrooms": 2, "bathrooms": 1.0, "beds_min": 2, "beds_max": 2,
            "baths_min": 1.0, "baths_max": 1.0, "size_sqm": None,
            "image_url": None, "source_count": 1, "category": "rent",
            "first_seen": None, "suburb": "south b"}


@pytest.fixture
def client():
    return TestClient(app, raise_server_exceptions=False)


def use(monkeypatch, db):
    monkeypatch.setattr(find, "get_client", lambda: db)
    return db


VALID = {"phone": "0712 345 678", "consent": "yes", "where": "abroad",
         "areas": ["south b"], "budget": "40-70", "beds": "2",
         "must": ["parking"], "when": "month", "shown": ["slug-1"]}


# ── the form ───────────────────────────────────────────────────────────

def test_form_renders_with_suburbs(client, monkeypatch):
    use(monkeypatch, FakeDB({"suburb_stats": [[
        {"suburb": "south b", "property_count": 250},
        {"suburb": "kilimani", "property_count": 900}]]}))
    r = client.get("/find")
    assert r.status_code == 200
    assert 'action="/find/results"' in r.text
    assert "South B" in r.text and "Kilimani" in r.text


def test_form_survives_a_suburb_list_failure(client, monkeypatch):
    class Broken(FakeDB):
        def execute(self):
            raise RuntimeError("db down")
    use(monkeypatch, Broken())
    assert client.get("/find").status_code == 200


def test_find_is_not_swallowed_by_vanity_codes(client, monkeypatch):
    """vanity owns /{code}; /find must be registered before it."""
    use(monkeypatch, FakeDB())
    r = client.get("/find", follow_redirects=False)
    assert r.status_code == 200 and "Find a place to rent" in r.text


# ── criteria from the URL ──────────────────────────────────────────────

def test_junk_criteria_are_dropped_not_errors():
    c = find.clean_criteria("hacker", ["A", "b", "c", "d", "e", "f", "a"],
                            "free", "9", ["evil", "dsq", "dsq"], "never")
    assert c == {"other": None, "where": None, "areas": ["a", "b", "c", "d", "e"],
                 "budget": None, "beds": "any", "must": ["dsq"], "when": None}


def test_results_page_tolerates_a_hand_edited_url(client, monkeypatch):
    use(monkeypatch, FakeDB())
    r = client.get("/find/results?where=x&budget=y&beds=99&must=z")
    assert r.status_code == 200
    assert "Renting in Nairobi?" in r.text      # no usable budget: ask for it


# ── samples hold to the 90-day rule (ADR 0010) ─────────────────────────

def test_only_recently_checked_properties_are_shown(client, monkeypatch):
    use(monkeypatch, FakeDB({
        "properties": [[prop(1, "Checked flat"), prop(2, "Unchecked since Sept")]],
        "listings": [[{"property_id": 1}]],
    }))
    r = client.get("/find/results?where=abroad&areas=south+b&budget=40-70&beds=2")
    assert r.status_code == 200
    assert "Checked flat" in r.text
    assert "Unchecked since Sept" not in r.text
    assert 'name="shown" value="slug-1"' in r.text
    assert 'content="noindex' in r.text


def test_samples_are_capped(monkeypatch):
    props = [prop(i, f"Flat {i}") for i in range(1, 20)]
    db = FakeDB({"properties": [props],
                 "listings": [[{"property_id": i} for i in range(1, 20)]]})
    c = find.clean_criteria("nairobi", [], None, "any", [], None)
    assert len(find.sample_matches(db, c)) == find.SAMPLE_SIZE


# ── the request: personal data only with a number and consent ──────────

def test_valid_request_is_stored_and_redirects(client, monkeypatch):
    db = use(monkeypatch, FakeDB())
    r = client.post("/find/request", data=VALID, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/find/thanks?r=")
    (table, row), = db.inserted
    assert table == "shortlist_requests"
    assert row["phone"] == "+254712345678"
    assert row["consent"] is True
    assert row["areas"] == ["south b"] and row["must_haves"] == ["parking"]
    assert row["where_now"] == "abroad" and row["shown_slugs"] == ["slug-1"]


@pytest.mark.parametrize("phone", ["", "abc", "12", "0712<script>"])
def test_bad_number_is_refused_and_nothing_stored(client, monkeypatch, phone):
    db = use(monkeypatch, FakeDB())
    r = client.post("/find/request", data=dict(VALID, phone=phone))
    assert r.status_code == 422
    assert "WhatsApp number" in r.text
    assert db.inserted == []


def test_missing_consent_is_refused_and_nothing_stored(client, monkeypatch):
    db = use(monkeypatch, FakeDB())
    data = {k: v for k, v in VALID.items() if k != "consent"}
    r = client.post("/find/request", data=data)
    assert r.status_code == 422
    assert db.inserted == []


def test_refused_form_keeps_what_they_typed(client, monkeypatch):
    use(monkeypatch, FakeDB())
    r = client.post("/find/request", data=dict(VALID, phone="12", name="Wanjiru"))
    assert 'value="Wanjiru"' in r.text


def test_bot_filling_the_honeypot_gets_nothing_stored(client, monkeypatch):
    db = use(monkeypatch, FakeDB())
    r = client.post("/find/request", data=dict(VALID, website="http://spam"),
                    follow_redirects=False)
    assert r.status_code == 303        # looks like success to the bot
    assert db.inserted == []


def test_international_numbers_are_accepted(client, monkeypatch):
    db = use(monkeypatch, FakeDB())
    client.post("/find/request", data=dict(VALID, phone="+44 7700 900123"),
                follow_redirects=False)
    assert db.inserted[0][1]["phone"] == "+447700900123"


def test_thanks_page(client):
    r = client.get("/find/thanks")
    assert r.status_code == 200 and 'content="noindex"' in r.text


# ── the way in ─────────────────────────────────────────────────────────

def test_rent_pages_link_to_find_and_sale_pages_dont(client, monkeypatch):
    from tests.test_web import FakeResult, PROP, use_db
    use_db(monkeypatch, {"properties": [FakeResult([PROP], count=1)],
                         "suburb_stats": [FakeResult([])]})
    assert 'href="/find?via=home"' in client.get("/?category=rent").text
    use_db(monkeypatch, {"properties": [FakeResult([PROP], count=1)],
                         "suburb_stats": [FakeResult([])]})
    # /find is a rental funnel: no shortlist box on sale pages (the header
    # link, which says "Renting?", is the only way in from there).
    assert 'class="shortlist-cta"' not in client.get("/?category=sale").text



# ── "somewhere else" typed area ────────────────────────────────────────

def test_typed_area_we_index_joins_the_filter():
    c = find.clean_criteria("abroad", [], None, None, [], None,
                            other="Off Ngong Rd", known={"ngong road", "south b"})
    assert c["areas"] == ["ngong road"] and c["other"] is None


def test_typed_area_we_dont_index_is_kept_for_the_manual_search():
    c = find.clean_criteria("abroad", ["south b"], None, None, [], None,
                            other="Ruiru", known={"south b"})
    assert c["areas"] == ["south b"] and c["other"] == "Ruiru"


def test_only_an_unknown_area_shows_no_samples_and_says_why(client, monkeypatch):
    """Samples from all over Nairobi would misrepresent what they asked for."""
    use(monkeypatch, FakeDB({
        "suburb_stats": [[{"suburb": "south b", "property_count": 250}]],
        "properties": [[prop(1, "Somewhere random")]],
        "listings": [[{"property_id": 1}]],
    }))
    r = client.get("/find/results?where=abroad&budget=20-40&area_other=Ruiru")
    assert r.status_code == 200
    assert "Somewhere random" not in r.text
    assert "don't cover Ruiru" in r.text
    assert 'name="area_other" value="Ruiru"' in r.text


def test_unknown_area_is_saved_with_the_request(client, monkeypatch):
    db = use(monkeypatch, FakeDB())
    client.post("/find/request", data=dict(VALID, area_other="Ruiru"),
                follow_redirects=False)
    assert db.inserted[0][1]["other_area"] == "Ruiru"


def test_form_offers_every_suburb_as_autocomplete(client, monkeypatch):
    rows = [{"suburb": f"suburb {i}", "property_count": 100 - i} for i in range(40)]
    use(monkeypatch, FakeDB({"suburb_stats": [rows]}))
    r = client.get("/find")
    assert r.text.count('<option value="Suburb') == 40      # all, in the datalist
    assert r.text.count('name="areas"') == find.AREA_CHOICES  # top ones as pills



# ── prefilled links and attribution ──────────────────────────────────

SUBURBS = [[{"suburb": "kilimani", "property_count": 900},
            {"suburb": "south b", "property_count": 250}]]


def test_find_link_builds_prefilled_url():
    assert (find.find_link("langata", 2, 45000, "property")
            == "/find/results?quick=1&areas=langata&beds=2&budget=40-70&via=property")
    assert (find.find_link("karen", 6, 250000)
            == "/find/results?quick=1&areas=karen&beds=4&budget=120%2B")
    assert find.find_link() == "/find"
    assert find.find_link(None, None, None, "Bad Ref!") == "/find"


def test_budget_bucket_edges():
    assert find.budget_for(19999) == "u20"
    assert find.budget_for(20000) == "20-40"
    assert find.budget_for(120000) == "120+"
    assert find.budget_for(None) is None and find.budget_for("x") is None


def test_form_prefills_from_link(client, monkeypatch):
    use(monkeypatch, FakeDB({"suburb_stats": SUBURBS}))
    body = client.get("/find?areas=south+b&beds=2&budget=40-70&via=property").text
    assert 'value="south b" checked' in body
    assert 'name="budget" value="40-70" required checked' not in body  # not the first pill
    assert 'value="40-70" checked' in body
    assert 'name="beds" value="2" checked' in body
    assert 'name="beds" value="any" checked' not in body
    assert '<input type="hidden" name="via" value="property">' in body


def test_form_prefill_drops_unknown_areas_and_junk(client, monkeypatch):
    use(monkeypatch, FakeDB({"suburb_stats": SUBURBS}))
    body = client.get("/find?areas=atlantis&budget=lots&beds=9&via=<x>").text
    assert "atlantis" not in body.lower()
    assert 'name="beds" value="any" checked' in body
    assert 'name="via"' not in body


def test_prefilled_suburb_outside_top_pills_gets_a_pill(client, monkeypatch):
    many = [{"suburb": f"s{i:02d}", "property_count": 1000 - i} for i in range(30)]
    use(monkeypatch, FakeDB({"suburb_stats": [many]}))
    body = client.get("/find?areas=s29").text
    assert 'value="s29" checked' in body


def test_request_stores_ref_and_via(client, monkeypatch):
    db = use(monkeypatch, FakeDB())
    client.post("/find/request", data=dict(VALID, ref="fb-kilimani", via="property"),
                follow_redirects=False)
    row = db.inserted[0][1]
    assert row["ref"] == "fb-kilimani" and row["via"] == "property"


def test_request_without_tags_stores_no_tag_keys(client, monkeypatch):
    db = use(monkeypatch, FakeDB())
    client.post("/find/request", data=dict(VALID, ref="", via="DROP TABLE"),
                follow_redirects=False)
    row = db.inserted[0][1]
    assert "ref" not in row and "via" not in row


def test_request_survives_missing_tag_columns(client, monkeypatch):
    """ref/via columns not added yet (PGRST204): store the request anyway."""
    class NoColumn(FakeDB):
        def insert(self, row):
            if "ref" in row or "via" in row:
                err = Exception("Could not find the 'ref' column")
                err.code = "PGRST204"
                raise err
            return super().insert(row)
    db = use(monkeypatch, NoColumn())
    r = client.post("/find/request", data=dict(VALID, ref="tiktok"),
                    follow_redirects=False)
    assert r.status_code == 303
    assert db.inserted and "ref" not in db.inserted[0][1]


def test_results_carry_tags_and_change_link_keeps_answers(client, monkeypatch):
    use(monkeypatch, FakeDB())
    body = client.get("/find/results?where=abroad&areas=south+b&budget=40-70"
                      "&beds=2&when=month&ref=tiktok&via=facts").text
    assert '<input type="hidden" name="via" value="facts">' in body
    assert 'name="ref" value="tiktok"' in body
    assert ('href="/find?areas=south+b&amp;budget=40-70&amp;beds=2'
            '&amp;ref=tiktok&amp;via=facts"') in body


def test_header_link_everywhere_but_the_funnel(client, monkeypatch):
    from tests.test_web import FakeResult, PROP, use_db
    use_db(monkeypatch, {"properties": [FakeResult([PROP], count=1)]})
    assert 'class="header-cta" href="/find?via=header"' in client.get("/").text
    use_db(monkeypatch, {"properties": [FakeResult([PROP], count=1)],
                         "listings": [FakeResult([], count=0)]})
    assert 'class="header-cta"' in client.get("/property/5-bed-villa-abc123").text
    use(monkeypatch, FakeDB({"suburb_stats": SUBURBS}))
    assert 'class="header-cta"' not in client.get("/find").text


# ── property pages ─────────────────────────────────────────────────────

def _property(client, monkeypatch, category="rent", last_seen=None, status="active"):
    from datetime import datetime, timezone
    from tests.test_web import FakeResult, PROP, use_db
    seen = last_seen or datetime.now(timezone.utc).isoformat()
    p = dict(PROP, category=category, status=status, suburb="langata",
             bedrooms=2, price=45000)
    use_db(monkeypatch, {
        "properties": [FakeResult([p])],
        "listings": [FakeResult([{"source_id": 2, "url": "https://p24/x",
                                  "title": "t", "price": 45000,
                                  "status": "active", "last_seen": seen}])],
    })
    r = client.get("/property/5-bed-villa-abc123")
    assert r.status_code == 200
    return r.text


def test_rent_property_offers_prefilled_shortlist(client, monkeypatch):
    body = _property(client, monkeypatch)
    assert "Want more like this?" in body
    assert 'href="/find/results?quick=1&amp;areas=langata&amp;beds=2&amp;budget=40-70&amp;via=property"' in body
    assert "stale-banner" not in body


def test_stale_rent_property_says_so_and_offers_similar(client, monkeypatch):
    body = _property(client, monkeypatch, last_seen="2026-09-02T10:00:00+00:00")
    assert 'class="stale-banner"' in body
    assert "Last seen on the listing sites on 2 Sep 2026" in body
    assert "via=property-stale" in body
    assert "Want more like this?" not in body     # one ask, not two


def test_sale_property_has_no_rental_funnel(client, monkeypatch):
    body = _property(client, monkeypatch, category="sale",
                     last_seen="2026-09-02T10:00:00+00:00")
    assert 'class="stale-banner"' in body        # honesty applies to sales too
    assert "/find/results" not in body
    assert 'class="shortlist-cta"' not in body


def test_inactive_property_is_marked_stale(client, monkeypatch):
    body = _property(client, monkeypatch, status="inactive")
    assert 'class="stale-banner"' in body



def test_homepage_hero_button_replaces_header_button(client, monkeypatch):
    """With the hero showing, one button at the top, not two."""
    from tests.test_web import FakeResult, PROP, use_db
    use_db(monkeypatch, {"properties": [FakeResult([PROP], count=1)],
                         "suburb_adverts": [FakeResult([
                             {"adverts": 74597, "homes": 41271}])]})
    body = client.get("/").text
    assert 'href="/find?via=hero"' in body
    assert 'class="header-cta"' not in body



def test_form_enforces_the_area_cap_in_the_browser(client, monkeypatch):
    """The page says "pick up to 5"; it must stop a sixth, not just drop
    it on the server."""
    use(monkeypatch, FakeDB({"suburb_stats": SUBURBS}))
    body = client.get("/find").text
    assert "var max = 5;" in body
    assert "b.disabled = full && !b.checked" in body


# ── contact validation ─────────────────────────────────────────────────

@pytest.mark.parametrize("raw,want", [
    ("0712 345 678", "+254712345678"), ("0112345678", "+254112345678"),
    ("712345678", "+254712345678"), ("254712345678", "+254712345678"),
    ("+254 0712-345-678", "+254712345678"), ("+44 7700 900123", "+447700900123"),
    ("0044 7700 900123", "+447700900123"), ("+1 (415) 555-0100", "+14155550100"),
    ("TEST", None), ("", None), ("0712 345 67", None), ("0712 345 6789", None),
    ("07700 900123", None), ("+254 20 123 4567", None), ("0000000000", None),
])
def test_normalize_phone(raw, want):
    assert find.normalize_phone(raw) == want


def test_bad_email_is_refused_and_empty_is_fine(client, monkeypatch):
    db = use(monkeypatch, FakeDB())
    for bad in ("TEST", "a@b", "a b@c.com"):
        r = client.post("/find/request", data=dict(VALID, email=bad))
        assert r.status_code == 422 and "leave it empty" in r.text
    assert not db.inserted
    client.post("/find/request", data=dict(VALID, email=""), follow_redirects=False)
    assert len(db.inserted) == 1


# ── straight from an ad: only the area is known ────────────────────────

def test_ad_landing_puts_the_form_first_and_asks_beds_and_budget(client, monkeypatch):
    use(monkeypatch, FakeDB({"properties": [[prop(1, "Checked flat")]],
                             "listings": [[{"property_id": 1}]]}))
    body = client.get("/find/results?areas=langata&ref=gads-langata").text
    assert "Renting in Langata?" in body
    assert body.index('id="shortlist"') < body.index("Checked flat")
    assert body.count('type="radio" name="budget"') == len(find.BUDGETS)
    assert body.count('type="radio" name="beds"') == len(find.BEDS)
    assert "required checked" not in body   # nothing chosen for them
    assert 'name="ref" value="gads-langata"' in body


def test_answered_questions_keep_matches_first(client, monkeypatch):
    use(monkeypatch, FakeDB({"properties": [[prop(1, "Checked flat")]],
                             "listings": [[{"property_id": 1}]]}))
    body = client.get("/find/results?areas=south+b&budget=40-70&beds=2").text
    assert body.index("Checked flat") < body.index('id="shortlist"')
    assert 'type="radio"' not in body
    assert '<input type="hidden" name="budget" value="40-70">' in body


def test_ad_request_needs_beds_and_budget_and_keeps_the_choice(client, monkeypatch):
    db = use(monkeypatch, FakeDB())
    data = {"phone": "0712345678", "consent": "yes", "areas": ["langata"], "ask": "1"}
    r = client.post("/find/request", data=dict(data, beds="2"))
    assert r.status_code == 422 and db.inserted == []
    assert 'name="beds" value="2" required checked' in r.text
    r = client.post("/find/request", data=dict(data, beds="2", budget="40-70"),
                    follow_redirects=False)
    assert r.status_code == 303
    row = db.inserted[0][1]
    assert (row["bedrooms"], row["budget"], row["areas"]) == ("2", "40-70", ["langata"])


def test_form_error_is_shown_above_the_listings(client, monkeypatch):
    use(monkeypatch, FakeDB({"properties": [[prop(1, "Checked flat")]],
                             "listings": [[{"property_id": 1}]]}))
    body = client.post("/find/request", data=dict(VALID, phone="12")).text
    assert body.index("form-error") < body.index("Checked flat")


# ── budget buttons and the prefilled short form ────────────────────────

def test_budget_links_skip_budgets_nobody_rents_at():
    labels = [l for l, _ in find.budget_links("kilimani", 1, "segment", 45000, 140000)]
    assert labels == ["40k – 70k", "70k – 120k", "120k and up"]
    links = dict(find.budget_links("south b", None, "segment"))
    assert len(links) == len(find.BUDGETS)
    assert links["Under 20k"] == "/find/results?quick=1&areas=south+b&budget=u20&via=segment"


def test_quick_link_opens_the_short_form_already_filled_in(client, monkeypatch):
    use(monkeypatch, FakeDB({"properties": [[prop(1, "Checked flat")]],
                             "listings": [[{"property_id": 1}]]}))
    body = client.get("/find/results?quick=1&areas=south+b&beds=2&budget=40-70&via=segment").text
    assert body.index('id="shortlist"') < body.index("Checked flat")
    assert 'name="beds" value="2" required checked' in body
    assert 'name="budget" value="40-70" required checked' in body
    assert 'name="via" value="segment"' in body
    assert "fikia_ref" in body.split('id="shortlist"')[1]   # channel carried in


def test_short_form_without_an_area_asks_for_one(client, monkeypatch):
    db = use(monkeypatch, FakeDB())
    assert 'name="area_other" required' in client.get("/find/results").text
    assert 'name="area_other"' not in client.get("/find/results?areas=langata").text
    client.post("/find/request", data={"phone": "0712345678", "consent": "yes", "ask": "1",
                "beds": "1", "budget": "20-40", "area_other": "Ruaka"}, follow_redirects=False)
    assert db.inserted[0][1]["other_area"] == "Ruaka"
