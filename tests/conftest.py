import pytest


@pytest.fixture(autouse=True)
def _fresh_page_cache():
    """The web layer caches slow aggregates in-process for 10 minutes
    (routes.cached). Each test sets up its own fake data, so start every
    test with an empty cache or one test's numbers leak into the next."""
    from backend.web import routes
    routes._cache.clear()
    yield
    routes._cache.clear()
