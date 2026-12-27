"""History uploads can't exhaust the server (finding #11): zip bombs are stopped on real bytes read, parsing
happens off the event loop, a live run is refused before any work, chunked bodies can't dodge the size check."""
import io
import json
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fakes import providers
from frequency.api.app import create_app
from frequency.sources import SourceError, history_upload

ROOT = Path(__file__).resolve().parent.parent
PW = "correct horse battery"

# Builds a zip whose members expand to `mb` megabytes (kind: spaces = one valid JSON array of blanks,
# dicts = a flood of tiny objects), then parses it and reports the process's peak memory.
BOMB = r"""
import io, json, resource, sys, time, zipfile
sys.path.insert(0, sys.argv[1])
kind, mb = sys.argv[2], int(sys.argv[3])
buf, members = io.BytesIO(), 3
per = mb * 1024 * 1024 // members
with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
    for m in range(members):
        with z.open(f"Streaming_History_Audio_{m}.json", "w") as f:
            f.write(b"[")
            piece = b" " * (1 << 20) if kind == "spaces" else b"{}," * (1 << 18)
            for _ in range(per // len(piece)):
                f.write(piece)
            f.write(b"{}]" if kind == "dicts" else b"]")
data = buf.getvalue()
from frequency.sources import history_upload
UNIT = 1024 * 1024 if sys.platform == "darwin" else 1024      # ru_maxrss is bytes on macOS, KB on Linux
before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
t = time.time()
try:
    history_upload.parse([("history.zip", data)])
    out = "parsed"
except Exception as ex:
    out = type(ex).__name__
print(json.dumps({"zip_bytes": len(data), "out": out, "seconds": time.time() - t,
                  "peak_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / UNIT, "before_mb": before / UNIT}))
"""


def run_bomb(kind, mb):
    r = subprocess.run([sys.executable, "-c", BOMB, str(ROOT), kind, str(mb)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-500:]
    return json.loads(r.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("kind,mb", [("spaces", 570), ("dicts", 150)])
def test_zip_bomb_is_refused_within_200_mb(kind, mb):
    """A <1 MB zip that expands to hundreds of MB used to take 0.6-2.5 GB; now it is refused while reading."""
    res = run_bomb(kind, mb)
    assert res["zip_bytes"] < 1_000_000
    assert res["out"] == "SourceError", res
    assert res["peak_mb"] < 200, res


# ── the readers ──

def make_zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, b in members.items():
            z.writestr(name, b)
    return buf.getvalue()


def test_real_looking_history_still_parses_from_json_and_zip():
    raw = providers.history_upload(range(0, 3))
    plays = history_upload.parse([("h.json", raw)])
    assert plays and history_upload.parse([("h.zip", make_zip({"Spotify/Streaming_History_Audio_2026_0.json": raw}))]) == plays


def test_basic_account_data_format_passes_the_density_check():
    rows = [{"endTime": "2021-03-01 10:00", "artistName": "A", "trackName": "T", "msPlayed": 120000}] * 50
    assert len(history_upload.parse([("StreamingHistory_music_0.json", json.dumps(rows).encode())])) == 50


def test_member_over_the_limit_is_aborted_while_reading(monkeypatch):
    """The header's size is only a hint (the sum check passes here): the bytes actually produced are counted."""
    monkeypatch.setattr(history_upload, "MAX_MEMBER", 2 * 1024 * 1024)
    big = b"[" + b" " * (6 * 1024 * 1024) + b"]"
    with pytest.raises(SourceError, match="too large"):
        history_upload.parse([("h.zip", make_zip({"Streaming_History_Audio_0.json": big}))])
    with pytest.raises(SourceError, match="too large"):                      # a bare .json is held to the same limit
        history_upload.parse([("h.json", big)])


def test_total_across_members_is_capped(monkeypatch):
    monkeypatch.setattr(history_upload, "MAX_UNCOMPRESSED", 3 * 1024 * 1024)
    member = json.dumps([{"ts": "2026-01-01T00:00:00Z", "ms_played": 120000, "master_metadata_track_name": "t" * 60,
                          "master_metadata_album_artist_name": "a", "spotify_track_uri": ""}] * 12000).encode()
    assert len(member) > 1024 * 1024
    with pytest.raises(SourceError, match="too large"):
        history_upload.parse([("h.zip", make_zip({f"Streaming_History_Audio_{i}.json": member for i in range(4)}))])


def test_tiny_object_flood_is_refused_before_it_is_built():
    with pytest.raises(SourceError, match="doesn't look like"):
        history_upload.parse([("h.json", b"[" + b"{}," * 100_000 + b"{}]")])


# ── the endpoint ──

@pytest.fixture
def app():
    return create_app(serve_frontend=False)


def signup(c, email="a@x.com"):
    r = c.post("/api/v1/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201, r.text
    return r.json()["csrf_token"]


def post_upload(c, csrf, body, name="Streaming_History_Audio_2026.json"):
    return c.post("/api/v1/uploads/history", headers={"X-CSRF-Token": csrf, "Origin": "http://testserver"},
                  files={"file": (name, body, "application/json")})


def test_live_run_is_refused_before_the_file_is_looked_at(app, monkeypatch):
    c = TestClient(app, base_url="http://testserver")
    csrf = signup(c)
    assert post_upload(c, csrf, providers.history_upload(range(0, 3))).status_code == 202
    called = []
    monkeypatch.setattr(history_upload, "parse", lambda files: called.append(files) or [])
    r = post_upload(c, csrf, b"anything at all")
    assert r.status_code == 409 and called == []


def test_parsing_does_not_block_other_requests(app, monkeypatch):
    def slow(files):
        time.sleep(1.5)
        raise SourceError("slow and bad")
    monkeypatch.setattr(history_upload, "parse", slow)
    with TestClient(app, base_url="http://testserver") as c:        # one event loop shared by both calls
        csrf = signup(c)
        out = {}
        t = threading.Thread(target=lambda: out.update(r=post_upload(c, csrf, b"[]")))
        t.start()
        time.sleep(0.4)
        started = time.perf_counter()
        assert c.get("/api/v1/health").status_code in (200, 503)
        waited = time.perf_counter() - started
        t.join()
    assert out["r"].status_code == 400
    assert waited < 0.8, f"the health check waited {waited:.2f}s behind the parse"


def test_chunked_body_cannot_skip_the_size_check(app):
    c = TestClient(app, base_url="http://testserver")
    csrf = signup(c)

    def stream():
        yield b"--x\r\n"
        yield b"x" * 1000
    r = c.post("/api/v1/uploads/history", content=stream(),
               headers={"X-CSRF-Token": csrf, "Origin": "http://testserver", "Content-Type": "multipart/form-data; boundary=x"})
    assert r.status_code == 411 and "Content-Length" in r.json()["error"]
