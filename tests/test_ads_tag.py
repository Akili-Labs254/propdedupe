"""Google Ads tag: off unless configured, and a conversion is reported only
for a request that was really stored."""
import pytest
from fastapi.testclient import TestClient

from backend.api.main import app
from backend.web.routes import parse_ads_conversion, templates
from tests.test_find import VALID, FakeDB, use

SEND_TO = "AW-123/Ab_c-D"


@pytest.fixture
def client():
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def ads(monkeypatch):
    monkeypatch.setitem(templates.env.globals, "ADS", parse_ads_conversion(SEND_TO))


def test_parse():
    assert parse_ads_conversion(SEND_TO) == {"id": "AW-123", "send_to": SEND_TO}
    for bad in (None, "", "AW-123", "AW-123/x');alert(1)//"):
        assert parse_ads_conversion(bad) is None


def test_no_google_script_when_unconfigured(client, monkeypatch):
    monkeypatch.setitem(templates.env.globals, "ADS", None)
    body = client.get("/find/thanks?r=" + "a" * 32).text
    assert "googletagmanager" not in body and "gtag" not in body
    assert "Google Ads cookies" not in body


def test_stored_request_reports_one_conversion(client, monkeypatch, ads):
    db = use(monkeypatch, FakeDB())
    r = client.post("/find/request", data=VALID, follow_redirects=False)
    assert db.inserted
    body = client.get(r.headers["location"]).text
    assert body.count("'conversion'") == 1 and SEND_TO in body
    assert "gtm.js?id=AW-123" in body
    assert body.index("'consent', 'default'") < body.index("'js', new Date")


def test_bots_and_direct_visits_report_nothing(client, monkeypatch, ads):
    db = use(monkeypatch, FakeDB())
    r = client.post("/find/request", data=dict(VALID, website="spam"),
                    follow_redirects=False)
    assert not db.inserted
    for url in (r.headers["location"], "/find/thanks", "/find/thanks?r=<x>"):
        assert "'conversion'" not in client.get(url).text
