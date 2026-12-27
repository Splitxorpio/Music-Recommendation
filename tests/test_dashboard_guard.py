"""The local dashboard refuses requests that don't come from its own page (finding #11): a web page the owner
happens to visit must not be able to start a re-dig (spends provider quota), and DNS rebinding must not read /api."""
import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

import dashboard


# ── the pure check ──

@pytest.mark.parametrize("host,origin", [
    ("127.0.0.1:8050", None),                               # curl, same-origin GET
    ("127.0.0.1:8050", "http://127.0.0.1:8050"),            # the page's own POST
    ("localhost:8050", "http://localhost:8050"),
    ("[::1]:8050", "http://[::1]:8050"),
    ("127.0.0.1", None),
    ("LOCALHOST:8050", "http://localhost:8050"),
    ("127.0.0.1:5173", "http://127.0.0.1:5173"),            # `npm run dev`: the proxy keeps the page's Host and Origin
])
def test_own_page_is_allowed(host, origin):
    assert dashboard.request_allowed(host, origin)[0]


@pytest.mark.parametrize("host,origin", [
    (None, None),
    ("", None),
    ("evil.example", None),                                 # DNS rebinding: attacker's name resolving to 127.0.0.1
    ("evil.example:8050", "http://evil.example:8050"),
    ("127.0.0.1.evil.example:8050", None),
    ("localhost.evil.example", None),
    ("192.168.1.5:8050", None),
    ("127.0.0.1:8050", "https://evil.example"),             # cross-site POST
    ("127.0.0.1:8050", "http://localhost:8050"),            # a different host name is a different origin
    ("127.0.0.1:8050", "http://127.0.0.1:3000"),            # another local app
    ("127.0.0.1:8050", "null"),                             # sandboxed iframe / file://
    ("127.0.0.1:8050", "http://127.0.0.1:8050.evil.example"),
    ("127.0.0.1:8050", "http://127.0.0.1:8050/path"),
])
def test_other_requests_are_refused(host, origin):
    ok, why = dashboard.request_allowed(host, origin)
    assert not ok and why


def test_listed_origin_is_allowed_only_when_configured():
    assert not dashboard.request_allowed("127.0.0.1:8050", "http://127.0.0.1:5173")[0]
    assert dashboard.request_allowed("127.0.0.1:8050", "http://127.0.0.1:5173", ["http://127.0.0.1:5173/", " "])[0]
    assert not dashboard.request_allowed("127.0.0.1:8050", "http://evil.example", ["http://127.0.0.1:5173"])[0]
    assert not dashboard.request_allowed("evil.example", "http://127.0.0.1:5173", ["http://127.0.0.1:5173"])[0]   # Host still must be loopback


# ── a real server on an ephemeral port ──

@pytest.fixture
def server(monkeypatch):
    started = []
    monkeypatch.setattr(dashboard, "start_pipeline", lambda refresh=False: started.append(refresh))   # never spawn pipeline.py
    monkeypatch.setattr(dashboard, "pipeline_status", lambda: {"running": bool(started), "ready": False})
    monkeypatch.setattr(dashboard, "get_data", lambda: None)                                          # never load or score real data
    monkeypatch.delenv("FREQUENCY_ALLOWED_ORIGINS", raising=False)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], started
    srv.shutdown()
    srv.server_close()


def call(port, method, path, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.putrequest(method, path, skip_host="Host" in (headers or {}))
    for k, v in (headers or {}).items():
        c.putheader(k, v)
    c.putheader("Content-Length", "0")
    c.endheaders()
    r = c.getresponse()
    return r.status, r.read()


def test_cross_site_post_is_refused_and_starts_nothing(server):
    port, started = server
    status, body = call(port, "POST", "/api/pipeline/start?refresh=1", {"Origin": "https://evil.example"})
    assert status == 403 and b"forbidden" in body
    assert started == []


def test_post_from_another_local_port_is_refused(server):
    port, started = server
    assert call(port, "POST", "/api/pipeline/start", {"Origin": "http://127.0.0.1:3000"})[0] == 403
    assert started == []


def test_own_page_post_starts_the_run(server):
    port, started = server
    status, body = call(port, "POST", "/api/pipeline/start?refresh=1", {"Origin": f"http://127.0.0.1:{port}"})
    assert status == 200 and started == [True]
    assert json.loads(body)["running"] is True


def test_post_without_origin_still_works_for_tools(server):
    port, started = server
    assert call(port, "POST", "/api/pipeline/start")[0] == 200 and started == [False]


def test_rebinding_host_cannot_read_the_api(server):
    port, _ = server
    for path in ("/api/pipeline", "/api/profile", "/api/recommendations?n=5", "/img?u=x", "/"):
        assert call(port, "GET", path, {"Host": f"evil.example:{port}"})[0] == 403, path


def test_normal_get_is_unchanged(server):
    port, _ = server
    assert call(port, "GET", "/api/pipeline")[0] == 200
    assert call(port, "GET", "/api/profile")[0] == 409            # no analysis yet (get_data stubbed to None)


def test_listed_dev_origin_works_through_the_environment(server, monkeypatch):
    port, started = server
    hdr = {"Origin": "http://127.0.0.1:5173"}
    assert call(port, "POST", "/api/pipeline/start", hdr)[0] == 403
    monkeypatch.setenv("FREQUENCY_ALLOWED_ORIGINS", "http://127.0.0.1:5173")
    assert call(port, "POST", "/api/pipeline/start", hdr)[0] == 200
