"""/reports/{slug}: dated, snapshot data reports.

What matters: the page renders from the JSON on disk (never the live DB,
so a quoted number can't change under a journalist), unknown or
path-like slugs 404, the derived percentages are right, and the report
is in the sitemap.
"""
import pytest
from fastapi.testclient import TestClient

import backend.web.reports as reports
from backend.api.main import app

SLUG = "nairobi-rent-december-2026"


@pytest.fixture
def client():
    return TestClient(app, raise_server_exceptions=False)


def test_report_renders_without_touching_the_database(client, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("report pages must not query the database")
    for mod in ("backend.web.routes", "backend.web.segments"):
        monkeypatch.setattr(f"{mod}.get_client", boom)
    r = client.get(f"/reports/{SLUG}")
    assert r.status_code == 200
    assert "Half of Nairobi&#39;s rental adverts repeat a listing" in r.text
    assert "56,595" in r.text and "29,114" in r.text
    assert f'rel="canonical" href="' in r.text and f"/reports/{SLUG}" in r.text


def test_derived_percentages():
    r = reports.load_report(SLUG)
    s = r["snapshot"]
    assert s["rent_repeat_pct"] == 49      # (56595-29114)/56595
    assert s["sale_repeat_pct"] == 21
    top = r["repeats_by_suburb"][0]
    assert top["suburb"] == "kileleshwa" and top["repeat_pct"] == 63
    assert top["per_listing"] == 2.7
    meds = [row["median"] for row in r["two_bed"]]
    assert meds == sorted(meds)


def test_tables_link_to_live_segment_pages(client):
    body = client.get(f"/reports/{SLUG}").text
    assert 'href="/apartments-for-rent/kileleshwa"' in body
    assert 'href="/apartments-for-rent/spring-valley/2-bedroom"' in body
    assert 'href="/find?via=report"' in body


@pytest.mark.parametrize("bad", ["nope", "..%2F..%2Fapi%2Fmain", "nairobi-rent-december-2026.json"])
def test_unknown_or_path_like_slugs_404(client, bad):
    assert client.get(f"/reports/{bad}").status_code == 404


def test_report_is_in_the_sitemap(client, monkeypatch):
    from tests.test_web import FakeResult, use_db
    use_db(monkeypatch, {"suburb_stats": [FakeResult([]), FakeResult([])],
                         "properties": [FakeResult([])]})
    body = client.get("/sitemap.xml").text
    assert f"/reports/{SLUG}</loc>" in body
