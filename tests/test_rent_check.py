"""/rent-checker: a wrong verdict costs someone money, so what matters is
that the bands are right, that thin data gets no verdict, and that messy
input is read correctly or refused, never guessed at."""
import pytest
from fastapi.testclient import TestClient

import backend.web.rent_check as rc
from backend.api.main import app
from backend.web import routes
from tests.test_find import FakeDB

AREAS = [{"suburb": "langata", "property_count": 738},
         {"suburb": "tiny", "property_count": 6}]
RENTS = list(range(30_000, 70_000, 400))      # 100 adverts, 30,000 to 69,600
URL = "/rent-checker/result?area=langata&beds=2&rent="


@pytest.fixture
def client(monkeypatch):
    routes._cache.clear()
    db = FakeDB({"suburb_stats": [AREAS],
                 "properties": [[{"price": r} for r in RENTS]]})
    monkeypatch.setattr(rc, "get_client", lambda: db)
    yield TestClient(app, raise_server_exceptions=False)
    routes._cache.clear()


@pytest.mark.parametrize("raw,want", [
    ("65000", 65000), ("65,000", 65000), ("65k", 65000), ("65 K", 65000),
    ("KSh 65,000", 65000), ("Kshs. 65000/=", 65000), ("kes65000", 65000),
    ("62.5k", 62500), ("65", None), ("", None), (None, None), ("abc", None),
    ("65000-70000", None), ("99999999", None), ("-65000", None),
])
def test_parse_rent(raw, want):
    assert rc.parse_rent(raw) == want


@pytest.mark.parametrize("rent,verdict", [
    (20_000, "very_low"), (35_000, "low"), (40_000, "normal"),
    (50_000, "normal"), (60_000, "normal"), (60_400, "high"),
    (68_000, "high"), (90_000, "very_high"),
])
def test_bands(rent, verdict):
    assert rc.judge(rent, RENTS)["verdict"] == verdict


def test_same_rent_everywhere_is_normal():
    r = rc.judge(40_000, [40_000] * 30)
    assert (r["verdict"], r["cheaper_pct"], r["dearer_pct"]) == ("normal", 0, 0)


def test_thin_data_gets_no_verdict(client, monkeypatch):
    assert rc.judge(50_000, RENTS[:rc.MIN_ADVERTS - 1]) is None
    monkeypatch.setattr(rc, "fetch_rents", lambda *a: [50_000] * 3)
    r = client.get(URL + "50000")
    assert r.status_code == 200
    assert "We can't say for this one" in r.text and "normal rent" not in r.text


def test_reads_every_page_of_rents():
    db = FakeDB({"properties": [[{"price": 1}] * rc.PAGE, [{"price": 2}] * 5]})
    assert len(rc.fetch_rents(db, "westlands", 2)) == rc.PAGE + 5


def test_form_lists_only_areas_with_enough_adverts(client):
    body = client.get("/rent-checker?area=langata&beds=2").text
    assert '<option value="langata" selected>Langata' in body
    assert "tiny" not in body
    assert 'value="2" required checked' in body
    assert "noindex" not in body


def test_high_rent_offers_one_at_the_normal_price(client):
    r = client.get(URL + "65k")
    assert r.status_code == 200
    assert "KSh 65,000 is on the high side" in r.text
    assert "<strong>KSh 40,000</strong>" in r.text
    assert "<strong>KSh 60,000</strong>" in r.text
    # budget comes from the median (50,000), not from the rent they quoted
    assert "areas=langata&amp;beds=2&amp;budget=40-70&amp;via=rent-checker" in r.text
    assert "noindex" in r.text


def test_suspiciously_cheap_warns_before_paying(client):
    assert "before you pay anything" in client.get(URL + "15000").text


@pytest.mark.parametrize("query", [
    "area=langata&beds=2&rent=65", "area=langata&beds=2", "beds=2&rent=65000",
    "area=langata&beds=9&rent=65000", "area=%3Cscript%3E&beds=2&rent=65000",
])
def test_bad_input_asks_again(client, query):
    r = client.get("/rent-checker/result?" + query)
    assert r.status_code == 422
    assert 'class="form-error"' in r.text and "<script>alert" not in r.text


def test_check_link():
    assert rc.check_link("south b", 2, 45000.0) == "/rent-checker/result?area=south+b&beds=2&rent=45000"
    assert rc.check_link("south b", 2) == "/rent-checker?area=south+b&beds=2"
    assert rc.check_link(None, 2, 45000) is None
    assert rc.check_link("karen", 7, 45000) is None
    assert rc.check_link("karen", None, 45000) is None


@pytest.mark.parametrize("path,href", [
    ("/apartments-for-rent/langata", "/rent-checker?area=langata"),
    ("/apartments-for-rent/langata/2-bedroom", "/rent-checker?area=langata&amp;beds=2"),
    ("/apartments-for-rent/langata/6-bedroom", "/rent-checker?area=langata"),
])
def test_suburb_pages_link_to_the_checker(monkeypatch, path, href):
    import backend.web.segments as segments
    stats = {"suburb": "langata", "property_count": 300, "bedrooms": 2,
             "median_price": 45000, "low_price": 30000, "high_price": 65000}

    class DB(FakeDB):
        def execute(self):
            from types import SimpleNamespace
            rows = [stats] if self._table == "suburb_stats" else []
            return SimpleNamespace(data=rows, count=300)
    segments._SLUG_CACHE.clear()
    monkeypatch.setattr(segments, "get_client", lambda: DB())
    r = TestClient(app, raise_server_exceptions=False).get(path)
    segments._SLUG_CACHE.clear()
    assert r.status_code == 200
    assert f'href="{href}"' in r.text


def test_stylesheet_url_changes_with_its_content(client):
    """Returning visitors must not get new HTML with cached old CSS."""
    import hashlib
    import re
    css = open("backend/web/static/style.css", "rb").read()
    v = re.search(r'/static/style\.css\?v=(\w+)"', client.get("/rent-checker").text)
    assert v and v.group(1) == hashlib.sha256(css).hexdigest()[:10]
