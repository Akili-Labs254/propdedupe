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
    assert "No live matches yet" in r.text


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
    assert r.status_code == 303 and r.headers["location"] == "/find/thanks"
    (table, row), = db.inserted
    assert table == "shortlist_requests"
    assert row["phone"] == "0712 345 678"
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
    assert db.inserted[0][1]["phone"] == "+44 7700 900123"


def test_thanks_page(client):
    r = client.get("/find/thanks")
    assert r.status_code == 200 and 'content="noindex"' in r.text


# ── the way in ─────────────────────────────────────────────────────────

def test_rent_pages_link_to_find_and_sale_pages_dont(client, monkeypatch):
    from tests.test_web import FakeResult, PROP, use_db
    use_db(monkeypatch, {"properties": [FakeResult([PROP], count=1)],
                         "suburb_stats": [FakeResult([])]})
    assert 'href="/find"' in client.get("/?category=rent").text
    use_db(monkeypatch, {"properties": [FakeResult([PROP], count=1)],
                         "suburb_stats": [FakeResult([])]})
    assert 'href="/find"' not in client.get("/?category=sale").text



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
