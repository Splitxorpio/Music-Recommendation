"""A Deezer or ReccoBeats failure must be visible and must never be kept as a finished answer (N-15, N-12, N-19).

Before: every failed Deezer request in a dig became "nothing found", so with Deezer down the dig saved a hollow
candidates.json and every later run reused it; an unreadable Deezer body was remembered as "not found" for a day; one
failed ReccoBeats batch marked 40 songs "no data" for good (each then cost a clip analysis); a repeated dig picked a
different set of songs to measure. No real request is ever made: providers are in-test fakes and the cache is a tmp dir."""
import json

import pytest
import requests

import candidates
import deezer
import net
import progress as P

TRAITS = {"acousticness": 0.2, "danceability": 0.6, "energy": 0.7, "instrumentalness": 0.0, "liveness": 0.1,
          "loudness": -6.0, "speechiness": 0.05, "valence": 0.4, "tempo": 130.0}


class Resp:
    def __init__(self, body=None, status=200, bad_json=False):
        self.status_code, self._body, self._bad = status, body, bad_json
        self.ok = status < 400

    def json(self):
        if self._bad:
            raise ValueError("Expecting value: line 1 column 1")
        return self._body


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(candidates, "CACHE", tmp_path)
    monkeypatch.setattr(deezer, "FILE", tmp_path / "deezer_cache.json")
    monkeypatch.setattr(deezer, "_store", None)
    monkeypatch.setattr(deezer, "_backend", None)
    for f in ("stage", "tick", "finish", "cover", "fact"):
        monkeypatch.setattr(P, f, lambda *a, **k: None)
    monkeypatch.setattr(candidates, "save_dz", lambda: None)
    net._degraded.clear()
    yield tmp_path
    net._degraded.clear()


# ── an unreadable Deezer answer is a failure, not "not found" ──

def test_unreadable_deezer_answer_raises_and_is_not_remembered(cache, monkeypatch):
    monkeypatch.setattr(net, "get", lambda *a, **k: Resp(bad_json=True, status=200))
    with pytest.raises(net.UnreadableAnswer):
        deezer.get("track/1")
    assert deezer._load() == {}                                  # nothing stored, so nothing is "not found for a day"


def test_deezer_not_found_is_still_remembered(cache, monkeypatch):
    monkeypatch.setattr(net, "get", lambda *a, **k: Resp({"error": {"code": 800, "message": "no data"}}))
    assert deezer.get("track/2") is None
    assert deezer._load()["track/2?"]["v"] is None


# ── the health count ──

def test_health_stops_a_dig_when_many_requests_failed():
    h = candidates.Health()
    h.note([{"ok": 1}] * 10 + [requests.ConnectionError("down")] * 5)
    with pytest.raises(candidates.DigIncomplete) as e:
        h.check()
    assert "5 of 15" in str(e.value) and "ConnectionError" in str(e.value)
    assert net._degraded["deezer"] == 5


def test_health_ignores_a_blip_or_two():
    h = candidates.Health()
    h.note([{"ok": 1}] * 3 + [requests.ConnectionError("blip")] * 2)       # 40 %, but only 2 failures
    h.check()


def test_health_ignores_a_small_share():
    h = candidates.Health()
    h.note([{"ok": 1}] * 40 + [requests.ConnectionError("x")] * 4)         # 4 failures, 9 %
    h.check()


# ── a whole dig ──

def library(n=6):
    enriched = {f"s{i}": {"name": f"Song {i}", "artists": [f"Artist {i}"], "sources": ["top_short_term"]} for i in range(n)}
    return enriched, {}, {f"s{i}": f"ISRCLIB{i:04d}" for i in range(n)}


def fake_deezer(down=()):
    """Healthy Deezer for the library above, except for the artists in `down`, whose requests fail.
    Ids: artist i is 900+i, its new song is 7000+i, its library song's ISRC is ISRCLIB000i."""
    def dz(path, fresh=False, **params):
        parts = path.split("/")
        if path.startswith("track/isrc:"):
            who = int(path[-4:])
        elif parts[0] == "artist":
            who = int(parts[1]) - 900
        else:
            who = int(parts[1]) - 7000
        if who in down:
            raise requests.ConnectionError("Deezer is down")
        if path.startswith("track/isrc:"):
            return {"id": 5000 + who, "artist": {"id": 900 + who, "name": f"Artist {who}"}, "contributors": []}
        if parts[0] == "artist" and parts[2] in ("related", "radio"):
            return {"data": []}
        if parts[0] == "artist" and parts[2] == "top":
            return {"data": [{"id": 7000 + who, "title": f"New {who}", "rank": 10,
                              "artist": {"id": 900 + who, "name": f"Artist {who}"}}]}
        return {"isrc": f"NEW{who:08d}", "release_date": "2024-05-01", "album": {"title": "A"}, "duration": 100,
                "preview": "https://example.test/p.mp3", "contributors": [{"name": f"Artist {who}"}]}
    return dz


def dig(monkeypatch, dz):
    monkeypatch.setattr(candidates, "dz", dz)
    enriched, features, isrc_map = library()
    return candidates.gather(enriched, features, isrc_map, None, use_relations=False, mbids={}, rel_cache={}, recco_cache={})


def test_a_healthy_dig_still_works(cache, monkeypatch):
    pool = dig(monkeypatch, fake_deezer())
    assert len(pool) == 6 and net._degraded.get("deezer", 0) == 0


def test_dig_with_deezer_down_is_refused_and_no_pool_is_saved(cache, monkeypatch):
    enriched, features, isrc_map = library()
    for name, obj in (("enriched.json", enriched), ("features.json", features), ("isrc.json", isrc_map), ("profile.json", {})):
        (cache / name).write_text(json.dumps(obj))
    monkeypatch.setattr(candidates, "dz", fake_deezer(down=range(6)))
    with pytest.raises(candidates.DigIncomplete):
        candidates.main()
    assert not (cache / "candidates.json").exists()                # a resumed run will dig again


def test_a_few_failures_are_counted_and_the_pool_is_kept(cache, monkeypatch):
    pool = dig(monkeypatch, fake_deezer(down={0}))                  # 1 of 6 artists fails: 1 failure
    # 1 failure only: below MIN_FAILED, so the pool is kept, and the failure is counted in the run report
    assert len(pool) == 5 and net._degraded["deezer"] >= 1
    assert candidates.pool_meta(pool)["deezer_degraded"] >= 1


# ── ReccoBeats official lookups ──

def cand(i, **kw):
    return {"id": f"dz{i}", "isrc": f"ISRC{i:08d}", **kw}


def official_row(isrc, **kw):
    return {"isrc": isrc, "href": f"https://open.spotify.com/track/sp{isrc}", **TRAITS, **kw}


def test_failed_lookup_leaves_songs_pending_and_asks_again_next_time(cache, monkeypatch):
    cands = {f"dz{i}": cand(i) for i in range(3)}
    monkeypatch.setattr(net, "get", lambda *a, **k: (_ for _ in ()).throw(requests.ConnectionError("down")))
    candidates.official_features(cands)
    for c in cands.values():
        assert "features" not in c and c["lookup_failed"] and c["feature_source"] == "no_data"
    assert net._degraded["official_lookups"] == 3
    assert not (cache / "official_store.json").read_text().strip("{}\n ")   # nothing remembered as "no official data"

    monkeypatch.setattr(net, "get", lambda *a, **k: Resp({"content": [official_row(c["isrc"]) for c in cands.values()]}))
    candidates.official_features(cands)                              # same pool, healthy ReccoBeats
    for c in cands.values():
        assert c["feature_source"] == "official" and c["features"]["energy"] == 0.7 and "lookup_failed" not in c


def test_a_real_not_found_is_still_no_data(cache, monkeypatch):
    cands = {"dz1": cand(1)}
    monkeypatch.setattr(net, "get", lambda *a, **k: Resp({"content": []}))
    candidates.official_features(cands)
    assert cands["dz1"]["features"] is None and cands["dz1"]["feature_source"] == "no_data"
    assert "lookup_failed" not in cands["dz1"]


def test_partial_official_row_is_not_taken_as_official(cache, monkeypatch):
    cands = {"dz1": cand(1), "dz2": cand(2)}
    broken = {"isrc": cands["dz1"]["isrc"], "energy": 0.5}               # a row with holes: would block estimation for good
    monkeypatch.setattr(net, "get", lambda *a, **k: Resp({"content": [broken, official_row(cands["dz2"]["isrc"])]}))
    candidates.official_features(cands)
    assert cands["dz1"]["feature_source"] == "no_data" and cands["dz1"]["features"] is None
    assert cands["dz2"]["feature_source"] == "official"
    assert net._stats["reccobeats"]["invalid_responses"] >= 1


def test_no_clip_analysis_is_spent_on_a_song_whose_lookup_failed(cache, monkeypatch):
    clip = cache / "previews"
    clip.mkdir()
    (clip / "dz1.mp3").write_bytes(b"x")
    monkeypatch.setattr(candidates, "PREVIEWS", clip)
    monkeypatch.setattr(candidates, "_measured", {})
    monkeypatch.setattr(candidates, "bass_from_clip", lambda p: {"low_end_share": 0.2})
    spent = []
    monkeypatch.setattr(candidates, "analyse_clip", lambda p: spent.append(p) or TRAITS)
    c = {"id": "dz1", "feature_source": "no_data", "lookup_failed": True}
    assert candidates.measure_clip(c) == ({"low_end_share": 0.2}, None) and spent == []
    c2 = {"id": "dz1", "feature_source": "no_data"}
    candidates._measured.clear()
    assert candidates.measure_clip(c2)[1] == TRAITS and len(spent) == 1     # a genuine "no official data" still gets one


# ── N-12: a clip link that stops working gets one fresh link ──

def http_error(code):
    r = requests.Response()
    r.status_code = code
    return requests.HTTPError(f"{code}", response=r)


def test_dead_clip_link_is_refreshed_once(cache, monkeypatch):
    monkeypatch.setattr(candidates, "PREVIEWS", cache)
    monkeypatch.setattr(candidates, "_measured", {})
    monkeypatch.setattr(candidates, "preview_url", lambda c: "https://cdn.test/old")
    monkeypatch.setattr(deezer, "get", lambda path, fresh=False, **k: {"preview": "https://cdn.test/new"})
    tried = []

    def fetch(path, url, service):
        tried.append(url)
        if url.endswith("old"):
            raise http_error(403)
        path.write_bytes(b"clip")
    monkeypatch.setattr(candidates, "fetch_clip", fetch)
    monkeypatch.setattr(candidates, "bass_from_clip", lambda p: {"low_end_share": 0.1})
    candidates.measure_clip({"id": "dz9", "deezer_id": 9, "feature_source": "official"})
    assert tried == ["https://cdn.test/old", "https://cdn.test/new"]


def test_clip_link_failure_is_not_retried_forever(cache, monkeypatch):
    monkeypatch.setattr(candidates, "PREVIEWS", cache)
    monkeypatch.setattr(candidates, "_measured", {})
    monkeypatch.setattr(candidates, "preview_url", lambda c: "https://cdn.test/old")
    monkeypatch.setattr(deezer, "get", lambda path, fresh=False, **k: {"preview": "https://cdn.test/old"})   # same link again
    calls = []
    monkeypatch.setattr(candidates, "fetch_clip", lambda p, u, s: calls.append(u) or (_ for _ in ()).throw(http_error(403)))
    with pytest.raises(requests.HTTPError):
        candidates.measure_clip({"id": "dz9", "deezer_id": 9, "feature_source": "official"})
    assert len(calls) == 1


# ── N-19: the songs picked for measuring stay picked ──

def test_resumed_dig_keeps_its_picked_songs(monkeypatch):
    monkeypatch.setattr(candidates, "STAGE2_PER_BUCKET", 3)
    cands = {f"dz{i}": {"id": f"dz{i}", "mode": "new", "hop": 1} for i in range(10)}
    quality = {f"dz{i}": 100 - i for i in range(10)}                        # dz0 best
    monkeypatch.setattr(candidates, "score_all", lambda c, p: [{"id": k, "parts": {"sound": quality[k], "connection": 50}} for k in c])
    first = {c["id"] for c in candidates.pick_for_measuring(cands, {})}
    assert first == {"dz0", "dz1", "dz2"}
    quality.update({"dz9": 1000, "dz8": 999})                                # pre-scores change (estimates arrived)
    again = {c["id"] for c in candidates.pick_for_measuring(cands, {})}
    assert again == first                                                    # not 5 different songs
    fresh = {k: {kk: vv for kk, vv in c.items() if kk != "picked"} for k, c in cands.items()}
    assert {c["id"] for c in candidates.pick_for_measuring(fresh, {})} == {"dz9", "dz8", "dz0"}   # a new pool chooses afresh


def test_clip_server_error_is_not_treated_as_a_dead_link(cache, monkeypatch):
    monkeypatch.setattr(candidates, "PREVIEWS", cache)
    monkeypatch.setattr(candidates, "_measured", {})
    monkeypatch.setattr(candidates, "preview_url", lambda c: "https://cdn.test/old")
    asked = []
    monkeypatch.setattr(deezer, "get", lambda *a, **k: asked.append(1) or {"preview": "https://cdn.test/new"})
    monkeypatch.setattr(candidates, "fetch_clip", lambda p, u, s: (_ for _ in ()).throw(http_error(503)))
    with pytest.raises(requests.HTTPError):
        candidates.measure_clip({"id": "dz9", "deezer_id": 9, "feature_source": "official"})
    assert asked == []                                           # a CDN outage is not fixed by a new link


# ── the library's own official lookup (check_coverage) ──

def test_library_lookup_reports_failed_batches_and_ignores_rows_with_holes(cache, monkeypatch):
    import check_coverage
    monkeypatch.setattr(check_coverage, "BATCH", 2)
    ids = ["a1", "a2", "b1", "b2"]
    good = {"href": "https://open.spotify.com/track/a1", **TRAITS}
    partial = {"href": "https://open.spotify.com/track/a2", "energy": 0.4}

    def get(service, url, params=None, **k):
        if "b1" in params["ids"]:
            raise requests.ConnectionError("down")
        return Resp({"content": [good, partial]})
    monkeypatch.setattr(net, "get", get)
    monkeypatch.setattr(Resp, "raise_for_status", lambda self: None, raising=False)
    found = check_coverage.fetch_features(ids)
    assert set(found) == {"a1"}                                  # a2 had holes; b1 and b2 were never answered
    assert net._degraded["official_library"] == 2
