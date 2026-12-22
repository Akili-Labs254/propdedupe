"""Web route tests: real HTTP requests against the app with a fake DB.

The fake Supabase client returns queued responses per table (popped in
call order), so tests exercise the actual FastAPI routing, form parsing,
template rendering, and redirect logic: the layers unit tests miss.
(The empty-string form bug that 422'd every search lived exactly there.)

Run: pytest tests/test_web.py
"""
import pytest
from fastapi.testclient import TestClient

import backend.web.routes as web_routes
import backend.web.segments as web_segments
import backend.web.admin as web_admin
import backend.api.routes.review as api_review
from backend.api.main import app


# ── fake supabase client ─────────────────────────────────────────────

class FakeResult:
    def __init__(self, data, count=None):
        self.data = data
        self.count = count if count is not None else len(data)


class FakeQuery:
    """Chainable stand-in for postgrest's request builder."""

    def __init__(self, pop_response):
        self._pop = pop_response
        self.not_ = self  # `.not_.is_(...)` chains back to us

    def __getattr__(self, name):
        # select/eq/gte/lte/ilike/is_/in_/order/range/limit/... → chain
        def method(*args, **kwargs):
            return self
        return method

    def execute(self):
        return self._pop()


class FakeClient:
    """responses: {table_name: [FakeResult, ...]} popped in call order."""

    def __init__(self, responses):
        self._responses = {k: list(v) for k, v in responses.items()}

    def table(self, name):
        def pop():
            queue = self._responses.get(name)
            assert queue, f"unexpected query on table '{name}'"
            item = queue.pop(0)
            if isinstance(item, Exception):   # e.g. PostgREST's PGRST103
                raise item
            return item
        return FakeQuery(pop)

    def rpc(self, *args, **kwargs):
        return FakeQuery(lambda: FakeResult([]))


@pytest.fixture
def client():
    return TestClient(app, raise_server_exceptions=False)


def use_db(monkeypatch, responses):
    db = FakeClient(responses)
    for mod in (web_routes, web_segments, web_admin, api_review):
        monkeypatch.setattr(mod, "get_client", lambda db=db: db)
    return db


PROP = {
    "id": 7, "title": "5 Bed Villa in Karen", "slug": "5-bed-villa-abc123",
    "price": 85000000, "price_min": 84000000, "price_max": 85000000,
    "location": "Karen", "suburb": "karen", "bedrooms": 5, "bathrooms": 4.0,
    "size_sqm": 400.0, "image_url": None, "source_count": 2,
    "status": "active",
}
STATS = {"suburb": "kilimani", "bedrooms": None, "is_suburb_total": True,
         "property_count": 42, "low_price": 8000000, "high_price": 120000000,
         "median_price": 35000000.0}


# ── home / search ────────────────────────────────────────────────────

def test_home_renders(client, monkeypatch):
    use_db(monkeypatch, {"properties": [FakeResult([PROP], count=1)],
                         "suburb_stats": [FakeResult([STATS]), FakeResult([STATS])]})
    r = client.get("/")
    assert r.status_code == 200
    assert "5 Bed Villa" in r.text
    assert "84,000,000" in r.text          # price range shown
    assert "/houses-for-sale/kilimani" in r.text  # suburb crawl path


def test_search_with_empty_form_fields(client, monkeypatch):
    """Regression: HTML forms submit '' for blank numeric fields; this
    used to 422 every search."""
    use_db(monkeypatch, {"properties": [FakeResult([], count=0)],
                         "suburb_stats": [FakeResult([])]})
    r = client.get("/?location=kilimani&bedrooms=&min_price=&max_price=")
    assert r.status_code == 200
    assert "No properties match" in r.text


def test_search_with_junk_numbers(client, monkeypatch):
    use_db(monkeypatch, {"properties": [FakeResult([], count=0)],
                         "suburb_stats": [FakeResult([])]})
    assert client.get("/?bedrooms=abc&min_price=-5").status_code == 200


# ── property pages ───────────────────────────────────────────────────

def test_property_page(client, monkeypatch):
    use_db(monkeypatch, {
        "properties": [FakeResult([PROP])],
        "listings": [FakeResult([{"source_id": 1, "url": "https://brk/x",
                                  "title": "t", "price": 85000000,
                                  "status": "active", "last_seen": "2026"}])],
    })
    r = client.get("/property/5-bed-villa-abc123")
    assert r.status_code == 200
    assert "BuyRentKenya" in r.text
    assert "application/ld+json" in r.text


def test_outbound_click_is_instrumented(client, monkeypatch):
    """The click-through to a source listing is the closest thing to a
    conversion this site has, and it was invisible until 2026-08."""
    use_db(monkeypatch, {
        "properties": [FakeResult([PROP])],
        "listings": [FakeResult([{"source_id": 2, "url": "https://p24/x",
                                  "title": "t", "price": 85000000,
                                  "status": "active", "last_seen": "2026"}])],
    })
    r = client.get("/property/5-bed-villa-abc123")
    assert r.status_code == 200
    assert 'data-source="property24"' in r.text     # link is tagged
    assert 'a.source-link' in r.text                # listener is present
    assert '"out/"' in r.text or "out/" in r.text   # event path


def test_retired_slug_redirects_301(client, monkeypatch):
    use_db(monkeypatch, {
        "properties": [FakeResult([]),                    # canonical miss
                       FakeResult([{"id": 7}])],          # target exists
        "property_slugs": [FakeResult([{"target_slug": "new-slug"}])],
    })
    r = client.get("/property/old-slug", follow_redirects=False)
    assert r.status_code == 301
    assert r.headers["location"] == "/property/new-slug"


def test_unknown_slug_404(client, monkeypatch):
    use_db(monkeypatch, {"properties": [FakeResult([])],
                         "property_slugs": [FakeResult([])]})
    assert client.get("/property/nope").status_code == 404


# ── segment pages ────────────────────────────────────────────────────

def test_segment_page(client, monkeypatch):
    use_db(monkeypatch, {
        "suburb_stats": [FakeResult([STATS]),      # stats
                         FakeResult([{"bedrooms": 3, "property_count": 11}]),
                         FakeResult([{"suburb": "lavington",
                                      "property_count": 30}])],  # neighbours
        "properties": [FakeResult([PROP], count=42)],
    })
    r = client.get("/houses-for-sale/kilimani")
    assert r.status_code == 200
    # "Homes", not "Houses": the URL prefix is frozen for SEO but the copy
    # had to change once apartments-for-sale entered the corpus. The page
    # must not claim to list houses while showing flats.
    assert "Homes for Sale in Kilimani" in r.text
    assert "median KSh 35,000,000" in r.text
    assert "/houses-for-sale/kilimani/3-bedroom" in r.text
    assert "Lavington" in r.text               # adjacency link mesh


def test_suburb_slug_roundtrip():
    """Multi-word suburbs must survive DB value → URL → DB value."""
    for name in ("kilimani", "ngong road", "spring valley", "south b",
                 "general mathenge drive", "nairobi cbd"):
        assert " " not in web_routes.suburb_slug(name)
        assert web_routes.suburb_from_slug(web_routes.suburb_slug(name)) == name


def test_suburb_from_slug_accepts_legacy_and_case():
    assert web_routes.suburb_from_slug("ngong road") == "ngong road"
    assert web_routes.suburb_from_slug("Ngong-Road") == "ngong road"


def test_multiword_segment_links_have_no_spaces(client, monkeypatch):
    """Regression: link builders dropped the raw suburb value into the
    path, producing '/houses-for-sale/ngong road', which Google indexed."""
    stats = dict(STATS, suburb="ngong road")
    use_db(monkeypatch, {
        "suburb_stats": [FakeResult([stats]),
                         FakeResult([{"bedrooms": 3, "property_count": 11}]),
                         FakeResult([{"suburb": "spring valley",
                                      "property_count": 30}])],
        "properties": [FakeResult([PROP], count=42)],
    })
    r = client.get("/houses-for-sale/ngong-road")
    assert r.status_code == 200
    assert "/houses-for-sale/ngong-road/3-bedroom" in r.text   # bed links
    assert "/houses-for-sale/spring-valley" in r.text          # neighbours
    assert "houses-for-sale/ngong road" not in r.text          # canonical
    assert "%20" not in r.text


def test_space_form_301s_to_slug(client, monkeypatch):
    """The URLs already in Search Console must redirect, not 404."""
    use_db(monkeypatch, {})
    r = client.get("/houses-for-sale/kiambu road", follow_redirects=False)
    assert r.status_code == 301
    assert r.headers["location"] == "/houses-for-sale/kiambu-road"

    r = client.get("/apartments-for-rent/spring valley/2-bedroom?page=3",
                   follow_redirects=False)
    assert r.status_code == 301
    assert r.headers["location"] == \
        "/apartments-for-rent/spring-valley/2-bedroom?page=3"


def test_mixed_case_301s_to_slug(client, monkeypatch):
    use_db(monkeypatch, {})
    r = client.get("/houses-for-sale/Karen", follow_redirects=False)
    assert r.status_code == 301
    assert r.headers["location"] == "/houses-for-sale/karen"


def test_punctuated_suburb_resolves_via_cache(client, monkeypatch):
    """A suburb whose slug isn't a plain space-swap ('st.mary road')
    falls back to the cached slug→suburb map instead of 404ing."""
    web_segments._SLUG_CACHE.clear()
    stats = dict(STATS, suburb="st.mary road")
    use_db(monkeypatch, {
        "suburb_stats": [FakeResult([]),                       # direct miss
                         FakeResult([{"suburb": "st.mary road"}]),  # map
                         FakeResult([stats]),                  # retry hit
                         FakeResult([]),                       # bed links
                         FakeResult([])],                      # neighbours
        "properties": [FakeResult([PROP], count=42)],
    })
    r = client.get("/houses-for-sale/st-mary-road")
    assert r.status_code == 200
    web_segments._SLUG_CACHE.clear()


def test_segment_below_threshold_serves_but_noindex(client, monkeypatch):
    """Regression: thin pages used to 404. Inventory crosses MIN_SEGMENT
    constantly, so a page Google indexed at 5 properties 404'd at 4, and
    our best search click landed on exactly that (city-park-drive, 2026-08).
    Now it serves with noindex."""
    use_db(monkeypatch, {
        "suburb_stats": [FakeResult([dict(STATS, property_count=3)]),
                         FakeResult([]),      # bed links
                         FakeResult([])],     # neighbours
        "properties": [FakeResult([PROP], count=3)],
    })
    r = client.get("/houses-for-sale/kilimani")
    assert r.status_code == 200
    assert 'name="robots" content="noindex' in r.text


def test_healthy_segment_is_indexable(client, monkeypatch):
    use_db(monkeypatch, {
        "suburb_stats": [FakeResult([STATS]), FakeResult([]), FakeResult([])],
        "properties": [FakeResult([PROP], count=42)],
    })
    r = client.get("/houses-for-sale/kilimani")
    assert r.status_code == 200
    assert "noindex" not in r.text


def test_unknown_suburb_still_404s(client, monkeypatch):
    """No stats row at all: the suburb doesn't exist. Must still 404,
    or every typo becomes a soft-200."""
    web_segments._SLUG_CACHE.clear()
    use_db(monkeypatch, {
        "suburb_stats": [FakeResult([]),      # direct miss
                         FakeResult([])],     # slug→suburb map, empty
    })
    assert client.get("/houses-for-sale/atlantis").status_code == 404
    web_segments._SLUG_CACHE.clear()


def test_zero_count_404s(client, monkeypatch):
    """Defensive: a stats row with property_count 0 is not a page."""
    web_segments._SLUG_CACHE.clear()
    use_db(monkeypatch, {
        "suburb_stats": [FakeResult([dict(STATS, property_count=0)]),
                         FakeResult([])],
    })
    assert client.get("/houses-for-sale/kilimani").status_code == 404
    web_segments._SLUG_CACHE.clear()


def test_bad_beds_segment_404(client, monkeypatch):
    use_db(monkeypatch, {})
    assert client.get("/houses-for-sale/kilimani/99-bedroom").status_code == 404
    assert client.get("/houses-for-sale/kilimani/blah").status_code == 404


# ── sitemap / robots ─────────────────────────────────────────────────

def test_sitemap(client, monkeypatch):
    use_db(monkeypatch, {
        # sale: totals + beds rows; rent: no totals → category skipped
        "suburb_stats": [FakeResult([STATS, {"suburb": "ngong road"}]),
                         FakeResult([{"suburb": "ngong road", "bedrooms": 3}]),
                         FakeResult([])],
        "properties": [FakeResult([{"slug": "abc-123"}])],
    })
    r = client.get("/sitemap.xml")
    assert r.status_code == 200
    assert "<loc>" in r.text
    assert "/houses-for-sale/kilimani</loc>" in r.text
    assert "/property/abc-123</loc>" in r.text
    # the sitemap is how Google found the space URLs in the first place
    assert "/houses-for-sale/ngong-road</loc>" in r.text
    assert "/houses-for-sale/ngong-road/3-bedroom</loc>" in r.text
    assert "ngong road" not in r.text


def test_sitemap_restricts_properties_to_multi_source(client, monkeypatch):
    """Crawl budget on a new domain is scarce: the sitemap carries segment
    pages plus only multi-source properties, not all ~28k detail pages.
    (GSC 2026-07-29: 1.13K indexed vs 28,249 discovered-not-indexed.)"""
    assert web_segments.SITEMAP_MULTI_SOURCE_ONLY is True

    captured = {}

    class RecordingQuery(FakeQuery):
        def gt(self, col, val):
            captured[col] = val
            return self

    real_table = FakeClient.table

    use_db(monkeypatch, {
        "suburb_stats": [FakeResult([STATS]), FakeResult([]), FakeResult([])],
        "properties": [FakeResult([{"slug": "abc-123"}])],
    })
    monkeypatch.setattr(
        FakeClient, "table",
        lambda self, name: (RecordingQuery(real_table(self, name)._pop)
                            if name == "properties" else real_table(self, name)))

    assert client.get("/sitemap.xml").status_code == 200
    assert captured.get("source_count") == 1   # .gt("source_count", 1)


# ── segment page sorting ─────────────────────────────────────────────

STATS_ROW = {"suburb": "westlands", "category": "sale", "bedrooms": 2,
             "property_count": 390, "median_price": 7500000,
             "low_price": 5000000, "high_price": 15000000,
             "is_suburb_total": False}


def _segment(client, monkeypatch, query):
    log = []
    real_table = FakeClient.table

    class Rec:
        def __init__(self, inner):
            self._inner, self.not_ = inner, self

        def order(self, col, desc=False):
            log.append(("order", col, desc)); return self

        def is_(self, col, val):
            log.append(("is_", col, val)); return self

        def __getattr__(self, name):
            return lambda *a, **k: self

        def execute(self):
            return self._inner.execute()

    use_db(monkeypatch, {
        "suburb_stats": [FakeResult([STATS_ROW]), FakeResult([]),
                         FakeResult([]), FakeResult([])],
        "properties": [FakeResult([PROP], count=390)],
    })
    monkeypatch.setattr(
        FakeClient, "table",
        lambda self, name: (Rec(real_table(self, name))
                            if name == "properties" else real_table(self, name)))
    r = client.get(query)
    assert r.status_code == 200, r.status_code
    return log, r.text


def test_segment_defaults_to_newest(client, monkeypatch):
    log, _ = _segment(client, monkeypatch, "/houses-for-sale/westlands/2-bedroom")
    assert ("order", "first_seen", True) in log


def test_segment_sorts_by_price(client, monkeypatch):
    """The Google Ads landing pages depend on this: an ad promising cheap
    apartments must not open on the most expensive ones."""
    log, _ = _segment(client, monkeypatch,
                      "/houses-for-sale/westlands/2-bedroom?sort=price_asc")
    assert ("order", "price", False) in log
    assert ("is_", "price", "null") in log      # POA excluded


def test_segment_rejects_unknown_sort(client, monkeypatch):
    log, _ = _segment(client, monkeypatch,
                      "/houses-for-sale/westlands/2-bedroom?sort=;drop")
    cols = [c for kind, c, _ in log if kind == "order"]
    assert cols == ["first_seen", "id"]


def test_segment_canonical_ignores_sort(client, monkeypatch):
    """Sorted variants must consolidate to the clean URL, or every segment
    page becomes three competing duplicates in the index."""
    _, body = _segment(client, monkeypatch,
                       "/houses-for-sale/westlands/2-bedroom?sort=price_desc")
    canon = body.split('rel="canonical" href="')[1].split('"')[0]
    assert canon.endswith("/houses-for-sale/westlands/2-bedroom")
    assert "sort=" not in canon


def test_segment_pagination_keeps_sort(client, monkeypatch):
    """Dropping sort on page 2 silently reverts the order mid-browse."""
    _, body = _segment(client, monkeypatch,
                       "/houses-for-sale/westlands/2-bedroom?sort=price_asc")
    assert "sort=price_asc" in body


# ── homepage indexing rules ──────────────────────────────────────────

def _home(client, monkeypatch, query="/"):
    use_db(monkeypatch, {
        "properties": [FakeResult([PROP], count=200)],
        "listings": [FakeResult([], count=0), FakeResult([], count=0)],
        "suburb_stats": [FakeResult([])],
    })
    r = client.get(query)
    assert r.status_code == 200
    return r.text


def test_bare_homepage_is_indexable(client, monkeypatch):
    body = _home(client, monkeypatch, "/")
    assert 'name="robots"' not in body
    assert 'rel="canonical"' in body


def test_rent_root_is_indexable(client, monkeypatch):
    """Both category roots are real pages, not search results."""
    body = _home(client, monkeypatch, "/?category=rent")
    assert 'name="robots"' not in body
    assert "/?category=rent" in body


def test_paginated_homepage_is_noindexed(client, monkeypatch):
    """Google indexed /?page=8&category=sale&location= and spent crawl
    budget there instead of on the property pages earning the clicks."""
    body = _home(client, monkeypatch, "/?page=8")
    assert 'content="noindex,follow"' in body


def test_filtered_homepage_is_noindexed(client, monkeypatch):
    """Filter combinations are effectively infinite and near-duplicate."""
    for q in ("/?location=Kilimani", "/?bedrooms=2", "/?max_price=9000000",
              "/?sort=price_asc"):
        assert 'content="noindex,follow"' in _home(client, monkeypatch, q), q


def test_noindex_still_follows(client, monkeypatch):
    """nofollow would strand the property pages behind a filtered view."""
    body = _home(client, monkeypatch, "/?bedrooms=3")
    assert "noindex,follow" in body
    assert "nofollow" not in body


def test_filtered_views_canonicalise_to_the_category_root(client, monkeypatch):
    body = _home(client, monkeypatch, "/?category=sale&location=Karen&page=3")
    assert 'rel="canonical"' in body
    assert "location=Karen" not in body.split('rel="canonical"')[1][:120]


# ── listing age badge ────────────────────────────────────────────────

def test_days_listed_handles_every_shape_postgrest_returns():
    """Supabase hands back ISO strings, sometimes Z-suffixed, sometimes
    naive. A crash here would 500 every card on the site."""
    from datetime import datetime, timedelta, timezone
    from backend.web.routes import days_listed
    now = datetime.now(timezone.utc)
    old = now - timedelta(days=12)

    assert days_listed(old.isoformat()) == 12
    assert days_listed(old.isoformat().replace("+00:00", "Z")) == 12
    assert days_listed(old.replace(tzinfo=None).isoformat()) == 12
    assert days_listed(now.isoformat()) == 0


def test_days_listed_refuses_junk_rather_than_raising():
    from backend.web.routes import days_listed
    for junk in (None, "", "not-a-date", 12345):
        assert days_listed(junk) is None, f"{junk!r} should be None"


def test_days_listed_never_returns_negative():
    """Clock skew or a future first_seen must not render 'seen for -1
    days': return None and let the template hide the badge."""
    from datetime import datetime, timedelta, timezone
    from backend.web.routes import days_listed
    future = datetime.now(timezone.utc) + timedelta(days=3)
    assert days_listed(future.isoformat()) is None


# ── sorting ──────────────────────────────────────────────────────────

class SortRecorder:
    """Wraps a FakeQuery, recording .order() and .is_() calls."""

    def __init__(self, inner, log):
        self._inner, self._log = inner, log
        self.not_ = self

    def order(self, col, desc=False):
        self._log.append(("order", col, desc))
        return self

    def is_(self, col, val):
        self._log.append(("is_", col, val))
        return self

    def __getattr__(self, name):
        return lambda *a, **k: self

    def execute(self):
        return self._inner.execute()


def _sorted_by(client, monkeypatch, query):
    log = []
    real_table = FakeClient.table
    use_db(monkeypatch, {
        "properties": [FakeResult([PROP], count=1)],
        "listings": [FakeResult([], count=0), FakeResult([], count=0)],
        "suburb_stats": [FakeResult([])],
    })
    monkeypatch.setattr(
        FakeClient, "table",
        lambda self, name: (SortRecorder(real_table(self, name), log)
                            if name == "properties" else real_table(self, name)))
    r = client.get(query)
    assert r.status_code == 200
    return log


def test_default_sort_is_newest(client, monkeypatch):
    log = _sorted_by(client, monkeypatch, "/")
    assert ("order", "first_seen", True) in log


def test_price_ascending(client, monkeypatch):
    log = _sorted_by(client, monkeypatch, "/?sort=price_asc")
    assert ("order", "price", False) in log


def test_price_descending(client, monkeypatch):
    log = _sorted_by(client, monkeypatch, "/?sort=price_desc")
    assert ("order", "price", True) in log


def test_price_sort_excludes_poa(client, monkeypatch):
    """Sorting by price with price IS NULL rows in the set fills page 1
    with properties showing no price. Someone who asked to sort by price
    wants prices."""
    log = _sorted_by(client, monkeypatch, "/?sort=price_asc")
    assert ("is_", "price", "null") in log


def test_newest_sort_keeps_poa(client, monkeypatch):
    log = _sorted_by(client, monkeypatch, "/")
    assert ("is_", "price", "null") not in log


def test_unknown_sort_falls_back_rather_than_500(client, monkeypatch):
    """?sort=; DROP TABLE and friends must not reach the query builder."""
    log = _sorted_by(client, monkeypatch, "/?sort=nonsense")
    ordered_cols = [col for kind, col, _ in log if kind == "order"]
    assert ordered_cols == ["first_seen", "id"], (
        f"unknown sort must fall back to the default, got {ordered_cols}")


def test_sort_survives_pagination(client, monkeypatch):
    """The pagination links are built in the template; dropping sort
    there would silently reset the order on page 2."""
    use_db(monkeypatch, {
        "properties": [FakeResult([PROP], count=200)],
        "listings": [FakeResult([], count=0), FakeResult([], count=0)],
        "suburb_stats": [FakeResult([])],
    })
    body = client.get("/?sort=price_asc").text
    assert "sort=price_asc" in body


# ── vanity CTA redirects ─────────────────────────────────────────────

def test_vanity_redirects_with_ref(client, monkeypatch):
    """TikTok strips referrers and viewers type the URL, so the path
    itself has to carry the attribution."""
    use_db(monkeypatch, {})
    r = client.get("/50k", follow_redirects=False)
    assert r.status_code == 302          # 302 not 301: destination may change
    assert "ref=tt-50k" in r.headers["location"]
    assert r.headers["location"].startswith("/?category=rent")


def test_vanity_appends_ref_correctly_without_query(client, monkeypatch):
    """A destination with no existing query string needs '?' not '&'."""
    use_db(monkeypatch, {})
    r = client.get("/karen", follow_redirects=False)
    assert r.headers["location"] == \
        "/apartments-for-rent/karen/3-bedroom?ref=tt-karen"


def test_vanity_is_case_insensitive(client, monkeypatch):
    """People type what they remember, not what you wrote."""
    use_db(monkeypatch, {})
    assert client.get("/50K", follow_redirects=False).status_code == 302


def test_unknown_vanity_code_404s(client, monkeypatch):
    use_db(monkeypatch, {})
    assert client.get("/nonsense", follow_redirects=False).status_code == 404


def test_every_vanity_code_resolves_and_has_a_unique_ref(client, monkeypatch):
    """A code is added per video, by hand, usually in a hurry the night
    before posting. Two codes sharing a ref tag would silently merge two
    videos' traffic in GoatCounter and the mistake would be invisible:
    the numbers would just be quietly wrong.
    """
    from backend.web.vanity import VANITY, destination
    use_db(monkeypatch, {})
    refs = [ref for _, ref in VANITY.values()]
    assert len(refs) == len(set(refs)), f"duplicate ref tag in VANITY: {refs}"
    for code in VANITY:
        assert code == code.lower(), f"{code} must be lowercase to be typeable"
        r = client.get(f"/{code}", follow_redirects=False)
        assert r.status_code == 302, code
        assert r.headers["location"] == destination(code)
        assert "ref=" in r.headers["location"], code


def test_vanity_does_not_shadow_real_routes(client, monkeypatch):
    """The catch-all is registered last. If that ever changes, these
    top-level routes get swallowed and the site breaks silently."""
    use_db(monkeypatch, {})
    r = client.get("/robots.txt")
    assert r.status_code == 200 and "Sitemap:" in r.text

    use_db(monkeypatch, {
        "suburb_stats": [FakeResult([STATS]), FakeResult([]), FakeResult([])],
        "properties": [FakeResult([PROP], count=42)],
    })
    assert client.get("/houses-for-sale/kilimani").status_code == 200


def test_robots(client, monkeypatch):
    use_db(monkeypatch, {})
    r = client.get("/robots.txt")
    assert r.status_code == 200
    assert "Sitemap:" in r.text
    assert "Disallow: /admin" in r.text


# ── admin review UI ──────────────────────────────────────────────────

def test_admin_requires_key(client, monkeypatch):
    monkeypatch.setenv("ADMIN_API_KEY", "sekrit")
    use_db(monkeypatch, {})
    assert client.get("/admin/review").status_code == 401
    assert client.get("/admin/review?key=wrong").status_code == 401


def test_admin_renders_queue(client, monkeypatch):
    monkeypatch.setenv("ADMIN_API_KEY", "sekrit")
    listing = {"id": 1, "source_id": 2, "title": "House A",
               "price": 350000000, "location": "Runda", "bedrooms": 5,
               "baths": 6.0, "image_url": None, "url": "https://p24/x",
               "status": "active"}
    match = {"id": 9, "listing_a_id": 1, "listing_b_id": 2, "score": 0.12,
             "tier": "review", "scope": "intra", "image_score": 0.0,
             "price_score": 0.0, "beds_score": 0.0, "baths_score": 0.0,
             "location_score": 0.0}
    use_db(monkeypatch, {
        "matches": [FakeResult([match], count=1)],
        "listings": [FakeResult([listing, dict(listing, id=2)])],
    })
    r = client.get("/admin/review?key=sekrit&scope=intra")
    assert r.status_code == 200
    assert "House A" in r.text
    assert 'name="decision_1_2"' in r.text        # batch radios, pair-keyed
    assert "/admin/review/batch" in r.text        # one form, one confirm


def test_admin_batch_apply(client, monkeypatch):
    monkeypatch.setenv("ADMIN_API_KEY", "sekrit")
    # dismiss path: fetch match (review tier) → update decision → update tier
    match = {"id": 9, "listing_a_id": 1, "listing_b_id": 2, "tier": "review"}
    use_db(monkeypatch, {
        # pair lookup → match fetch → tier update (+ decision upsert)
        "matches": [FakeResult([{"id": 9}]), FakeResult([match]),
                    FakeResult([match])],
        "review_decisions": [FakeResult([])],
    })
    r = client.post("/admin/review/batch", data={
        "key": "sekrit", "scope": "intra", "category": "rent", "page": "2",
        "decision_1_2": "dismiss", "decision_3_4": "skip",
    }, follow_redirects=False)
    assert r.status_code == 303
    loc = r.headers["location"]
    assert "applied=1" in loc and "failed=0" in loc
    assert "scope=intra" in loc and "category=rent" in loc and "page=2" in loc


def test_admin_batch_requires_key(client, monkeypatch):
    monkeypatch.setenv("ADMIN_API_KEY", "sekrit")
    use_db(monkeypatch, {})
    r = client.post("/admin/review/batch", data={"key": "wrong"},
                    follow_redirects=False)
    assert r.status_code == 401



# ── 24 Nov 2026 review ─────────────────────────────────────────────────

def _pgrst103():
    from postgrest.exceptions import APIError
    return APIError({"message": "Requested range not satisfiable",
                     "code": "PGRST103", "hint": None, "details": ""})


NO_TITLE_RENTAL = dict(PROP, title=None, category="rent", bedrooms=1,
                       location="Westlands", slug="property-westlands-dbea7e",
                       price=55300, price_min=55300, price_max=55300)


def test_rent_page_without_a_title_never_says_none(client, monkeypatch):
    """Live on 24 Nov: <title>None — Westlands | Fikia</title>, <h1>None</h1>."""
    use_db(monkeypatch, {
        "properties": [FakeResult([NO_TITLE_RENTAL])],
        "listings": [FakeResult([{"source_id": 2, "url": "https://p24/x",
                                  "title": None, "price": 55300,
                                  "status": "active", "last_seen": "2026"}])],
    })
    r = client.get("/property/property-westlands-dbea7e")
    assert r.status_code == 200
    assert ">None<" not in r.text
    assert "None —" not in r.text
    assert "1 Bedroom Apartment to Rent" in r.text


def test_card_without_a_title_never_says_none(client, monkeypatch):
    use_db(monkeypatch, {"properties": [FakeResult([NO_TITLE_RENTAL], count=1)],
                         "suburb_stats": [FakeResult([])]})
    r = client.get("/?category=rent")
    assert r.status_code == 200
    assert "<h2>None</h2>" not in r.text
    assert "1 Bedroom Apartment to Rent" in r.text


def test_display_title_prefers_the_real_title():
    assert web_routes.display_title(PROP) == "5 Bed Villa in Karen"
    assert web_routes.display_title(dict(PROP, title="  ")) == "5 Bedroom House for Sale"
    assert web_routes.display_title(dict(PROP, title=None, bedrooms=None)) == "House for Sale"


def test_home_page_past_the_end_redirects(client, monkeypatch):
    """Was a 500 on the live site (?page=99999)."""
    use_db(monkeypatch, {"properties": [_pgrst103()]})
    r = client.get("/?category=rent&page=99999", follow_redirects=False)
    assert r.status_code == 302
    assert "page=" not in r.headers["location"]
    assert "category=rent" in r.headers["location"]


def test_segment_page_past_the_end_redirects(client, monkeypatch):
    """Was a 500 on the live site (/apartments-for-rent/south-b?page=5000)."""
    use_db(monkeypatch, {"suburb_stats": [FakeResult([STATS])],
                         "properties": [_pgrst103()]})
    r = client.get("/houses-for-sale/kilimani?page=5000", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"].endswith("/houses-for-sale/kilimani")


def test_other_database_errors_still_surface(client, monkeypatch):
    from postgrest.exceptions import APIError
    use_db(monkeypatch, {"properties": [APIError({"message": "boom", "code": "XX000",
                                                  "hint": None, "details": ""})]})
    assert client.get("/?page=2").status_code == 500


def test_api_review_rejects_missing_and_wrong_keys(client, monkeypatch):
    monkeypatch.setattr(api_review, "ADMIN_KEY", "s3cret")
    use_db(monkeypatch, {})
    # The queue listing is public by design; the writes are not.
    for path in ("/review/1/merge", "/review/1/dismiss"):
        assert client.post(path).status_code == 401
        assert client.post(path, headers={"X-Admin-Key": "nope"}).status_code == 401
        assert client.post(path, headers={"X-Admin-Key": ""}).status_code == 401



def test_stats_reports_active_figures(client, monkeypatch):
    """Was erroring live: count="exact" with no .limit(1) also pulled up
    to 1,000 rows from each of three large tables."""
    import backend.api.routes.stats as api_stats
    db = FakeClient({
        "listings": [FakeResult([], count=100000), FakeResult([], count=60000)],
        "properties": [FakeResult([], count=65000), FakeResult([], count=40000)],
        "matches": [FakeResult([], count=90000)],
    })
    monkeypatch.setattr(api_stats, "get_client", lambda: db)
    body = client.get("/stats").json()
    assert body["active_listings"] == 60000
    assert body["active_properties"] == 40000
    assert body["active_dedup_rate_pct"] == 33.3
    assert body["dedup_rate_pct"] == 35.0


# ── segment pagination indexing (Dec 2026 GSC export) ────────────────

def test_sorted_segment_is_noindexed(client, monkeypatch):
    """The canonical alone didn't consolidate sorted variants: 95 ?sort=
    URLs were ranking on their own, ahead of the clean pages."""
    _, body = _segment(client, monkeypatch,
                       "/houses-for-sale/westlands/2-bedroom?sort=price_desc")
    assert 'content="noindex,follow"' in body


def test_default_order_segment_is_indexable(client, monkeypatch):
    _, body = _segment(client, monkeypatch, "/houses-for-sale/westlands/2-bedroom")
    assert "noindex" not in body


def test_paginated_segment_is_its_own_canonical(client, monkeypatch):
    """Page 3 lists different properties from page 1; canonicalising it
    to page 1 was a hint Google ignored."""
    _, body = _segment(client, monkeypatch,
                       "/houses-for-sale/westlands/2-bedroom?page=3")
    canon = body.split('rel="canonical" href="')[1].split('"')[0]
    assert canon.endswith("/houses-for-sale/westlands/2-bedroom?page=3")


def test_sorted_page_canonical_drops_sort_keeps_page(client, monkeypatch):
    _, body = _segment(client, monkeypatch,
                       "/houses-for-sale/westlands/2-bedroom?page=3&sort=price_asc")
    canon = body.split('rel="canonical" href="')[1].split('"')[0]
    assert canon.endswith("/2-bedroom?page=3")


def test_page_two_links_back_to_clean_url(client, monkeypatch):
    """?page=1 was being indexed as a duplicate of the clean page."""
    _, body = _segment(client, monkeypatch, "/houses-for-sale/westlands/2-bedroom?page=2")
    assert "?page=1" not in body
    assert 'href="/houses-for-sale/westlands/2-bedroom">&larr; Previous' in body


def test_sorted_pagination_is_nofollow_and_keeps_sort(client, monkeypatch):
    _, body = _segment(client, monkeypatch,
                       "/houses-for-sale/westlands/2-bedroom?page=2&sort=price_asc")
    assert 'href="/houses-for-sale/westlands/2-bedroom?sort=price_asc" rel="nofollow"' in body
    assert 'page=3&amp;sort=price_asc" rel="nofollow"' in body



# ── homepage popular searches ───────────────────────────────────────

def test_sale_homepage_links_rent_suburbs_with_search_wording(client, monkeypatch):
    """The default homepage is sale, but the rent pages carry the searches
    that matter: link both, in the words people type."""
    use_db(monkeypatch, {
        "properties": [FakeResult([PROP], count=1)],
        "suburb_stats": [FakeResult([{"suburb": "langata", "property_count": 704}]),
                         FakeResult([{"suburb": "karen", "property_count": 300}])],
    })
    body = client.get("/").text
    assert '<a href="/apartments-for-rent/langata">Apartments for rent in Langata</a>' in body
    assert '<a href="/houses-for-sale/karen">Homes for sale in Karen</a>' in body


def test_homepage_survives_missing_suburb_stats(client, monkeypatch):
    use_db(monkeypatch, {"properties": [FakeResult([PROP], count=1)]})
    r = client.get("/")
    assert r.status_code == 200
    assert 'class="popular"' not in r.text


# ── segment "what it costs" block ───────────────────────────────────

RENT_TOTAL = {"suburb": "langata", "category": "rent", "bedrooms": None,
              "is_suburb_total": True, "property_count": 704,
              "median_price": 45000, "low_price": 18000, "high_price": 150000}
BED_ROWS = [
    {"bedrooms": 1, "property_count": 120, "median_price": 25000,
     "low_price": 12000, "high_price": 45000},
    {"bedrooms": 2, "property_count": 300, "median_price": 40000,
     "low_price": 20000, "high_price": 80000},
    {"bedrooms": 3, "property_count": 200, "median_price": 65000,
     "low_price": 35000, "high_price": 150000},
]
NEIGHBOURS = [
    {"suburb": "karen", "property_count": 241, "median_price": 90000},
    {"suburb": "south c", "property_count": 80, "median_price": 30000},
]
ADVERTS = {"adverts": 1100, "homes": 704, "on_both": 52,
           "last_checked": "2026-11-25T04:10:00+00:00"}


def _facts(client, monkeypatch, query="/apartments-for-rent/langata",
           adverts=ADVERTS, neighbours=NEIGHBOURS):
    responses = {
        "suburb_stats": [FakeResult([RENT_TOTAL]), FakeResult(BED_ROWS),
                         FakeResult(neighbours)],
        "properties": [FakeResult([PROP], count=704)],
    }
    if adverts is not None:
        responses["suburb_adverts"] = [FakeResult([adverts] if adverts else [])]
    use_db(monkeypatch, responses)
    r = client.get(query)
    assert r.status_code == 200
    return r.text


def test_facts_block_states_median_and_repeats(client, monkeypatch):
    body = _facts(client, monkeypatch)
    assert "How much is rent in Langata?" in body
    assert "KSh 45,000 a month" in body
    assert "1,100 adverts" in body
    assert "396 of those (36%) repeated a" in body
    assert "52 are listed on both sites" in body
    assert "Last checked against the listing sites: 25 Nov 2026" in body


def test_facts_table_links_bedroom_pages(client, monkeypatch):
    body = _facts(client, monkeypatch)
    assert 'class="facts-table"' in body
    assert '<a href="/apartments-for-rent/langata/2-bedroom">2 bedroom</a>' in body
    assert "KSh 20K–80K" in body


def test_facts_names_cheaper_neighbours_only(client, monkeypatch):
    body = _facts(client, monkeypatch)
    facts = body.split('class="facts"')[1].split("</section>")[0]
    assert "Cheaper nearby:" in facts and "South C" in facts
    assert "Karen" not in facts          # dearer than Langata


def test_facts_without_matview_still_renders(client, monkeypatch):
    """suburb_adverts.sql not run yet: page and median still render, the
    advert sentence is simply absent."""
    body = _facts(client, monkeypatch, adverts=None)
    assert "KSh 45,000 a month" in body
    assert "adverts for them" not in body


def test_facts_hides_impossible_counts(client, monkeypatch):
    """Fewer adverts than homes means the matview is stale or mid-rebuild."""
    body = _facts(client, monkeypatch,
                  adverts={"adverts": 10, "homes": 704, "on_both": 0,
                           "last_checked": None})
    assert "adverts for them" not in body


def test_facts_only_on_default_view(client, monkeypatch):
    use_db(monkeypatch, {
        "suburb_stats": [FakeResult([RENT_TOTAL]), FakeResult(BED_ROWS),
                         FakeResult(NEIGHBOURS)],
        "properties": [FakeResult([PROP], count=704)],
    })
    for q in ("/apartments-for-rent/langata?sort=price_asc",
              "/apartments-for-rent/langata?page=2"):
        use_db(monkeypatch, {
            "suburb_stats": [FakeResult([RENT_TOTAL]), FakeResult(BED_ROWS),
                             FakeResult(NEIGHBOURS)],
            "properties": [FakeResult([PROP], count=704)],
        })
        body = client.get(q).text
        assert 'class="facts"' not in body, q


def test_sale_facts_say_asking_price(client, monkeypatch):
    total = dict(RENT_TOTAL, category="sale", median_price=22000000,
                 low_price=8000000, high_price=90000000)
    use_db(monkeypatch, {
        "suburb_stats": [FakeResult([total]), FakeResult([]), FakeResult([])],
        "properties": [FakeResult([PROP], count=704)],
        "suburb_adverts": [FakeResult([])],
    })
    body = client.get("/houses-for-sale/langata").text
    assert "Home prices in Langata" in body
    assert "median asking price" in body
    assert "a month" not in body.split('class="facts"')[1]


def test_ksh_short():
    from backend.web.routes import format_ksh_short
    assert format_ksh_short(45000) == "KSh 45K"
    assert format_ksh_short(42500) == "KSh 42.5K"
    assert format_ksh_short(1250000) == "KSh 1.25M"
    assert format_ksh_short(22000000) == "KSh 22M"
    assert format_ksh_short(None) == ""



# ── homepage aggregates: cheap and cached ───────────────────────────

def test_trust_numbers_come_from_the_matview_not_a_listings_count(client, monkeypatch):
    """Two exact counts over listings/properties ran on every homepage view
    (15 s measured). The hero now sums the suburb_adverts matview."""
    db = use_db(monkeypatch, {
        "properties": [FakeResult([PROP], count=1)],
        "suburb_adverts": [FakeResult([{"adverts": 1000, "homes": 600},
                                       {"adverts": 500, "homes": 400}])],
    })
    body = client.get("/").text
    assert "1,500 live adverts" in body
    assert "merge the 500" in body and "1,000 real properties" in body
    assert "listings" not in db._responses     # no listings query queued or made


def test_homepage_aggregates_are_cached_between_requests(client, monkeypatch):
    use_db(monkeypatch, {
        "properties": [FakeResult([PROP], count=1), FakeResult([PROP], count=1)],
        "suburb_adverts": [FakeResult([{"adverts": 1000, "homes": 600}])],
        "suburb_stats": [FakeResult([{"suburb": "langata", "property_count": 704}]),
                         FakeResult([{"suburb": "karen", "property_count": 300}])],
    })
    first = client.get("/").text
    second = client.get("/").text        # aggregate queues are empty now
    for body in (first, second):
        assert "Apartments for rent in Langata" in body
        assert "1,000 live adverts" in body


def test_a_failed_aggregate_is_not_cached(client, monkeypatch):
    from backend.web import routes
    calls = []

    def flaky():
        calls.append(1)
        raise RuntimeError("blip")
    assert routes.cached("k", flaky) is None
    assert routes.cached("k", flaky) is None
    assert len(calls) == 2
