"""Security middleware (SPEC section 4, CONTRACTS section 12).

Only the app's own window may read from or write to the server: the Host must be the
local app, an Origin must be the app's own, Sec-Fetch-Site cross-site is refused,
writes need X-Daybook: 1, OPTIONS is refused, and no response ever carries a CORS header.
"""
from __future__ import annotations

import pytest
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from daybook import categories
from daybook.app import create_app
from daybook.text import has_forbidden_dash

WRITE_METHODS = ("POST", "PATCH", "PUT", "DELETE")


@pytest.fixture
def port(ctx) -> int:
    return ctx.listen_port


@pytest.fixture
def app(ctx):
    return create_app(ctx)


@pytest.fixture
def bare(app, port):
    """A client without the app's write headers."""
    return TestClient(app, base_url=f"http://127.0.0.1:{port}")


@pytest.fixture
def good(app, port):
    """A client that behaves like the app window."""
    tc = TestClient(app, base_url=f"http://127.0.0.1:{port}")
    tc.headers.update({"X-Daybook": "1", "X-Daybook-Client": "window-1"})
    return tc


def refused(response) -> bool:
    data = response.json()
    return (response.status_code == 403 and isinstance(data, dict) and data.get("error", "").startswith("Refused")
            and not has_forbidden_dash(data["error"]))


def cors_headers(response) -> list:
    return [k for k in response.headers if k.lower().startswith("access-control-")]


# ---------------------------------------------------------------------------
# Correct requests pass
# ---------------------------------------------------------------------------

def test_correct_requests_pass(good, bare, port, ctx):
    assert bare.get("/api/ping").status_code == 200
    assert bare.get("/api/ping", headers={"Host": f"localhost:{port}"}).status_code == 200
    assert bare.get("/api/ping", headers={"Host": f"LOCALHOST:{port}"}).status_code == 200
    assert bare.head("/").status_code == 200
    for site in ("same-origin", "none"):
        assert bare.get("/api/bootstrap", headers={"Sec-Fetch-Site": site}).status_code == 200
    for origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
        r = good.post("/api/tasks/quick", json={"text": "call AP"},
                      headers={"Origin": origin, "Sec-Fetch-Site": "same-origin"})
        assert r.status_code == 200, r.text
    assert good.patch("/api/settings", json={"theme": "dark"}).json()["settings"]["theme"] == "dark"
    assert len(ctx.store.get_day("2026-11-03")["blocks"]) == 2


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("host", [
    "evil.example", "evil.example:{port}", "127.0.0.1:{other}", "localhost:{other}", "127.0.0.1", "localhost",
    "localhost.evil.example:{port}", "127.0.0.1.evil.example:{port}", "0.0.0.0:{port}", "[::1]:{port}",
    "192.168.1.20:{port}", "",
])
def test_wrong_host_is_403(good, port, host):
    host = host.format(port=port, other=port + 1)
    assert refused(good.get("/api/ping", headers={"Host": host}))
    assert refused(good.get("/", headers={"Host": host}))
    assert refused(good.post("/api/tasks/quick", json={"text": "x"}, headers={"Host": host}))


@pytest.mark.parametrize("origin", [
    "http://evil.example", "null", "http://127.0.0.1:{other}", "http://localhost:{other}",
    "https://127.0.0.1:{port}", "http://localhost.evil.example:{port}", "http://127.0.0.1", "file://",
])
def test_foreign_origin_is_403(good, ctx, port, origin):
    origin = origin.format(port=port, other=port + 1)
    assert refused(good.get("/api/ping", headers={"Origin": origin}))
    assert refused(good.post("/api/tasks/quick", json={"text": "x"}, headers={"Origin": origin}))
    assert refused(good.post("/api/categories", json={"name": "Evil"}, headers={"Origin": origin}))
    assert ctx.store.get_day("2026-11-03")["blocks"] == []
    assert categories.list_categories(ctx) == []


@pytest.mark.parametrize("method", WRITE_METHODS)
def test_write_without_header_is_403(bare, ctx, method):
    for headers in ({}, {"X-Daybook": "0"}, {"X-Daybook": "yes"}, {"X-Daybook": ""}):
        r = bare.request(method, "/api/tasks/quick", json={"text": "call AP"}, headers=headers)
        assert refused(r), (method, headers, r.status_code)
    assert ctx.store.get_day("2026-11-03")["blocks"] == []


def test_refused_writes_change_nothing(bare, ctx):
    called = []
    ctx.shutdown = lambda: called.append(True)
    assert refused(bare.post("/api/quit"))
    assert refused(bare.post("/api/categories", json={"name": "Evil"}))
    assert refused(bare.patch("/api/settings", json={"sync_mode": "off"}))
    assert refused(bare.post("/api/days/2026-11-03/ops",
                             json={"ops": [{"op": "upsert", "base": None, "block": {"id": "a", "body": "x"}}]}))
    assert called == []
    assert categories.list_categories(ctx) == []
    assert ctx.settings.get("sync_mode") == "live"
    assert ctx.store.get_day("2026-11-03")["blocks"] == []


@pytest.mark.parametrize("site", ["cross-site", "Cross-Site", "same-site"])
def test_sec_fetch_site_cross_site_is_403(good, ctx, site):
    assert refused(good.get("/api/ping", headers={"Sec-Fetch-Site": site}))
    assert refused(good.get("/", headers={"Sec-Fetch-Site": site}))
    assert refused(good.get("/static/index.html", headers={"Sec-Fetch-Site": site}))
    assert refused(good.post("/api/tasks/quick", json={"text": "x"}, headers={"Sec-Fetch-Site": site}))
    assert ctx.store.get_day("2026-11-03")["blocks"] == []


def test_options_is_403(good, bare, port):
    preflight = {"Origin": f"http://127.0.0.1:{port}", "Access-Control-Request-Method": "POST",
                 "Access-Control-Request-Headers": "x-daybook, content-type"}
    for client in (good, bare):
        for path in ("/api/ping", "/api/tasks/quick", "/", "/static/index.html", "/api/nothing"):
            r = client.options(path, headers=preflight)
            assert refused(r)
            assert cors_headers(r) == []
        r = client.options("/api/ping", headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "GET"})
        assert refused(r) and cors_headers(r) == []


# ---------------------------------------------------------------------------
# Never any CORS header
# ---------------------------------------------------------------------------

def test_no_access_control_header_on_any_response(app, good, bare, port):
    @app.get("/api/test-cors-header")
    def leaky():
        return JSONResponse({"ok": True}, headers={"Access-Control-Allow-Origin": "*",
                                                   "Access-Control-Allow-Credentials": "true"})

    evil = {"Origin": "http://evil.example"}
    responses = [
        bare.get("/api/ping"), bare.get("/api/ping", headers=evil), bare.get("/"), bare.head("/"),
        bare.get("/static/index.html"), bare.get("/static/missing.js"), bare.get("/api/nothing"),
        bare.get("/api/days/not-a-date"), bare.get("/api/tasks/unknown"), bare.post("/api/quit"),
        bare.options("/api/ping"), good.get("/api/bootstrap"), good.post("/api/tasks/quick", json={"text": "x"}),
        good.post("/api/tasks/quick", json={}), good.patch("/api/settings", json={"theme": "neon"}),
        good.put("/api/ping"), good.get("/api/test-cors-header"),
        good.get("/api/test-cors-header", headers={"Origin": f"http://127.0.0.1:{port}"}),
    ]
    statuses = {r.status_code for r in responses}
    assert {200, 400, 403, 404, 405} <= statuses
    for r in responses:
        assert cors_headers(r) == [], (r.request.method, r.request.url, r.headers)
    assert good.get("/api/test-cors-header").json() == {"ok": True}


# ---------------------------------------------------------------------------
# Page and static files
# ---------------------------------------------------------------------------

def test_page_and_static_files_are_not_cached(bare):
    for path in ("/", "/static/index.html", "/static/js/api.js", "/static/css/app.css"):
        r = bare.get(path)
        assert r.status_code == 200, path
        assert r.headers["cache-control"] == "no-cache", path
    assert bare.get("/static/js/api.js").headers["content-type"].startswith("text/javascript")
    assert bare.get("/static/nope.js").headers["cache-control"] == "no-cache"
    assert "no-cache" not in bare.get("/api/ping").headers.get("cache-control", "")


def test_static_files_stay_inside_web(bare):
    for path in ("/static/../daybook/app.py", "/static/%2e%2e/daybook/app.py", "/static/..%5cdaybook%5capp.py"):
        r = bare.get(path)
        assert r.status_code == 404, path
        assert b"create_app" not in r.content


def test_writes_carry_the_window_id(good, bare, ctx):
    good.post("/api/tasks/quick", json={"text": "with id"})
    row = ctx.db.one("SELECT updated_by FROM blocks")
    assert row["updated_by"] == "window-1"
    tc = TestClient(good.app, base_url=str(good.base_url))
    tc.headers.update({"X-Daybook": "1"})
    tc.post("/api/tasks/quick", json={"text": "no id"})
    assert {r["updated_by"] for r in ctx.db.all("SELECT updated_by FROM blocks")} == {"window-1", "unknown"}


# ---------------------------------------------------------------------------
# A window of another copy of the app
# ---------------------------------------------------------------------------

# Message style: what happened, then the next step
OTHER_COPY = ("This window belongs to another copy of SAM Daybook. Close it, then start SAM Daybook from its desktop "
              "icon.")


def test_a_window_of_another_copy_is_refused(good, ctx):
    """A window names the database it was opened for (X-Daybook-Install, the install id from bootstrap). When its
    own server stopped and another copy of the app now serves on that port, the window's saves, crash journal
    replays, Quit and reads would reach the other copy's database: they are refused with 421 and one sentence, and
    change nothing. Without the header (bootstrap, the launcher's ping, scripts) a request goes on as before."""
    called = []
    ctx.shutdown = lambda: called.append(True)
    other = {"X-Daybook-Install": "e" * 32}
    for r in (good.post("/api/tasks/quick", json={"text": "typed in another copy's window"}, headers=other),
              good.post("/api/days/2026-11-03/ops", headers=other, json={"client_id": "w:p1:1", "ops": [
                  {"op": "upsert", "base": None, "block": {"id": "a", "body": "x"}}]}),
              good.post("/api/quit", headers=other), good.get("/api/days/2026-11-03", headers=other),
              good.patch("/api/settings", json={"theme": "dark"}, headers=other)):
        assert (r.status_code, r.json()) == (421, {"error": OTHER_COPY}), (r.request.method, r.request.url)
        assert cors_headers(r) == [] and not has_forbidden_dash(r.json()["error"])
    assert ctx.store.get_day("2026-11-03")["blocks"] == [] and called == []
    assert ctx.settings.get("theme") != "dark"
    mine = {"X-Daybook-Install": ctx.db.install_id()}
    assert good.post("/api/tasks/quick", json={"text": "call AP"}, headers=mine).status_code == 200
    assert good.post("/api/tasks/quick", json={"text": "no header"}).status_code == 200
    for path in ("/api/ping", "/api/bootstrap"):
        assert good.get(path).status_code == 200
    assert len(ctx.store.get_day("2026-11-03")["blocks"]) == 2
