"""A MusicBrainz outage must degrade the run, not end it (N-11): after net.py's retries are spent, a 503, a
connection reset or a long pause leaves the affected artists without genres for this run only. Nothing is
remembered as "unknown artist", no empty-genres marker is written (so the next run asks again), the run says it
was partial, and a healthy MusicBrainz gives exactly the old results. No real request is ever made: the
`musicbrainz` calls go to an in-test fake, raising what net.get raises once its retries are used up."""
import json

import pytest
import requests

import artist_genres as AG
import candidates
import net
import progress as P
from frequency import catalog, db, provider_cache
from frequency.services import genres as mu_genres

N = 30                                           # artists; each has one track and one ISRC
NAMES = [f"Artist {i:02d}" for i in range(N)]
MBID = {n: f"00000000-0000-4000-8000-{i:012d}" for i, n in enumerate(NAMES)}
ISRC = {n: f"QZFAKE{i:07d}" for i, n in enumerate(NAMES)}
TAGS = {n: [{"name": "trap", "count": 5}, {"name": "not-a-genre", "count": 2}] for n in NAMES}
VOCAB = "trap\nindie rock\nhouse\n"


class Resp:
    def __init__(self, body=None, text="", status=200):
        self.status_code, self._body, self.text = status, body, text

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"musicbrainz returned {self.status_code}")


class FakeMB:
    """kind -> how to fail: 'ok' | '503' | 'reset' | 'paused'. `fail_calls` fails given call numbers
    (1-based, counted over the calls of one kind) whatever the mode says."""
    def __init__(self):
        self.mode = {}                           # per kind ('recording', 'artist', 'genre', 'isrc', 'rels')
        self.fail_calls = {}                     # kind -> set of call numbers that fail with a 503
        self.calls = {}
        self.unknown = set()                     # names MusicBrainz really doesn't have
        self.search_blind = set()                # names the name search can't find (e.g. ambiguous), though ISRC lookups can

    def get(self, service, url, params=None, **kw):
        assert service == "musicbrainz"
        path = url.split("/ws/2/")[1]
        q = (params or {}).get("query", "")
        kind = ("recording" if path == "recording" else "genre" if path.startswith("genre") else
                "isrc" if path.startswith("isrc/") else
                "rels" if path.startswith("artist/") else
                "genres_batch" if q.startswith("arid:") else "artist")
        self.calls[kind] = self.calls.get(kind, 0) + 1
        mode = "503" if self.calls[kind] in self.fail_calls.get(kind, ()) else self.mode.get(kind, "ok")
        if mode == "503":
            raise requests.HTTPError("musicbrainz returned 503")
        if mode == "reset":
            raise requests.ConnectionError("Connection reset by peer")
        if mode == "paused":
            raise net.ServicePaused("musicbrainz", 3600)
        if kind == "genre":
            return Resp(text=VOCAB)
        if kind == "recording":
            codes = [c for c in q[len("isrc:("):-1].split(" OR ") if c]
            who = {ISRC[n]: n for n in NAMES if n not in self.unknown}
            return Resp({"recordings": [{"isrcs": [c], "artist-credit": [{"name": who[c], "artist": {"id": MBID[who[c]], "name": who[c]}}]}
                                        for c in codes if c in who]})
        if kind == "isrc":
            code = path.split("/")[1]
            who = {ISRC[n]: n for n in NAMES if n not in self.unknown}
            n = who.get(code)
            return Resp({"recordings": [{"artist-credit": [{"name": n, "artist": {"id": MBID[n], "name": n}}]}]} if n else {}, status=200 if n else 404)
        if kind == "rels":
            return Resp({"relations": [{"artist": {"name": "Somebody Else"}}]})
        if kind == "genres_batch":
            ids = [p.split(":")[1] for p in q.split(" OR ")]
            by_id = {MBID[n]: n for n in NAMES}
            return Resp({"artists": [{"id": i, "name": by_id[i], "tags": TAGS[by_id[i]]} for i in ids if i in by_id]})
        names = [part.strip('"') for part in q[len("artist:("):-1].split(" OR ")]
        return Resp({"artists": [{"id": MBID[n], "name": n} for n in names if n in MBID and n not in self.unknown | self.search_blind]})


@pytest.fixture
def mb(tmp_path, monkeypatch):
    fake = FakeMB()
    monkeypatch.setattr(net, "get", fake.get)
    monkeypatch.setattr(AG, "CACHE", tmp_path)
    monkeypatch.setattr(AG, "ISRC_BATCH", 10)
    monkeypatch.setattr(AG, "ARTIST_BATCH", 10)
    monkeypatch.setattr(AG, "NAME_BATCH", 10)
    monkeypatch.setattr(AG, "_vocab", None)
    monkeypatch.setattr(candidates, "GENRE_RETRY_ROUNDS", 0)       # these tests are about one pass; the retry has its own tests
    facts = []
    monkeypatch.setattr(P, "fact", lambda text, key=None: facts.append((key, text)))
    for f in ("stage", "tick", "finish"):
        monkeypatch.setattr(P, f, lambda *a, **k: None)
    AG.reset_run_state()
    net._degraded.clear()
    fake.facts, fake.dir = facts, tmp_path
    (tmp_path / "tracks.json").write_text(json.dumps({f"s{i}": {"name": f"Song {i}", "artists": [n], "sources": []} for i, n in enumerate(NAMES)}))
    (tmp_path / "isrc.json").write_text(json.dumps({f"s{i}": ISRC[n] for i, n in enumerate(NAMES)}))
    yield fake
    AG.reset_run_state()
    net._degraded.clear()


def read(mb, name, default=None):
    p = mb.dir / name
    return json.loads(p.read_text()) if p.exists() else default


def dig_genres():
    AG.main()


def test_healthy_musicbrainz_resolves_everyone_and_reports_nothing(mb, capsys):
    dig_genres()
    assert len(read(mb, "artist_mbids.json")) == N
    assert all(g == {"trap": 5} for g in read(mb, "artist_genres.json").values())     # tags outside the genre list dropped
    assert net._degraded == {} and "WARNING" not in capsys.readouterr().out


@pytest.mark.parametrize("failure", ["503", "reset", "paused"])
def test_outage_forever_does_not_abort_and_remembers_nothing(mb, capsys, failure):
    mb.mode = {k: failure for k in ("recording", "genre", "isrc", "genres_batch", "artist")}
    dig_genres()                                                                # (must not raise)
    out = capsys.readouterr().out
    assert read(mb, "artist_mbids.json") == {}
    assert read(mb, "artist_genres.json", {}) == {}                             # no empty-genres marker: next run retries
    assert read(mb, "artist_unknown.json", {}) == {}                            # an outage is not "no such artist"
    assert net._degraded["genres"] == N
    assert out.count("WARNING") == 1 and "isn't answering" in out              # one warning per run, in plain words
    assert any(k == "mb_genres_degraded" and "next run will ask again" in t for k, t in mb.facts)
    assert sum(mb.calls.values()) == AG.MB_GIVE_UP                              # gave up after 3 failures: no hour-long retry storm


def test_outage_on_the_name_search_and_genre_step_only(mb):
    """Identities resolve through ISRCs; then MusicBrainz goes down for the genre lookups."""
    mb.mode = {"genre": "503", "genres_batch": "503"}
    dig_genres()
    assert len(read(mb, "artist_mbids.json")) == N
    assert read(mb, "artist_genres.json", {}) == {} and net._degraded["genres"] == N


def test_real_not_found_is_still_remembered_as_unknown(mb):
    mb.unknown = {NAMES[3], NAMES[4]}
    dig_genres()
    assert set(read(mb, "artist_unknown.json")) == {NAMES[3], NAMES[4]}
    assert NAMES[3] not in read(mb, "artist_mbids.json") and net._degraded == {}
    assert read(mb, "artist_genres.json")[NAMES[0]] == {"trap": 5}


def test_partial_outage_keeps_what_succeeded_and_recovers_the_rest(mb):
    """The second of three ISRC batches and the second of three genre batches fail, but never three in a row: the
    failed artists are found one by one afterwards; the 10 whose genres weren't fetched are left for the next run."""
    mb.fail_calls = {"recording": {2}, "genres_batch": {2}}
    dig_genres()
    assert len(read(mb, "artist_mbids.json")) == N                              # the one-by-one ISRC fallback covered batch 2
    done = read(mb, "artist_genres.json")
    assert len(done) == N - 10 and all(g == {"trap": 5} for g in done.values())
    assert net._degraded["genres"] == 10
    assert read(mb, "artist_unknown.json", {}) == {}
    mb.fail_calls = {}                                                          # next run: only the gap is asked
    AG.reset_run_state()
    before = mb.calls["genres_batch"]
    dig_genres()
    assert len(read(mb, "artist_genres.json")) == N and mb.calls["genres_batch"] == before + 1


def test_next_run_retries_what_the_outage_left_out(mb, capsys):
    mb.mode = {k: "503" for k in ("recording", "genre", "isrc", "genres_batch", "artist")}
    dig_genres()
    assert read(mb, "artist_genres.json", {}) == {}
    capsys.readouterr()
    mb.mode = {}                                                                # MusicBrainz is back; a new run
    AG.reset_run_state()
    net._degraded.clear()
    dig_genres()
    assert len(read(mb, "artist_mbids.json")) == N
    assert all(g == {"trap": 5} for g in read(mb, "artist_genres.json").values()) and len(read(mb, "artist_genres.json")) == N
    assert net._degraded == {} and "WARNING" not in capsys.readouterr().out


def test_outage_after_a_real_unknown_does_not_overwrite_the_memo(mb):
    mb.unknown = {NAMES[0]}
    dig_genres()
    memo = read(mb, "artist_unknown.json")
    assert set(memo) == {NAMES[0]}
    mb.mode = {k: "503" for k in ("recording", "genre", "isrc", "genres_batch", "artist")}
    (mb.dir / "artist_mbids.json").write_text("{}")
    (mb.dir / "artist_genres.json").write_text("{}")
    AG.reset_run_state()
    dig_genres()
    assert read(mb, "artist_unknown.json") == memo                              # unchanged: no new names remembered


def test_name_search_finding_nothing_after_a_failed_isrc_lookup_is_not_remembered(mb, monkeypatch):
    """The ISRC batch and the one-by-one fallback failed for these artists, then the name search (which can't find them
    anyway) answered "nothing": that is not evidence MusicBrainz lacks them, so no week-long memo."""
    monkeypatch.setattr(AG, "MB_GIVE_UP", 100)
    mb.fail_calls = {"recording": {1}, "isrc": set(range(1, 50))}
    mb.search_blind = set(NAMES[:10])
    dig_genres()
    assert read(mb, "artist_unknown.json", {}) == {}
    assert set(read(mb, "artist_mbids.json")) == set(NAMES[10:]) and net._degraded["genres"] == 10


def test_one_failure_in_a_row_does_not_stop_the_run_but_three_do(mb):
    mb.fail_calls = {"recording": {1, 2}}                                       # two failures, then success: still asking
    dig_genres()
    assert mb.calls["recording"] == 3 and len(read(mb, "artist_mbids.json")) == N


def test_a_paused_service_recovers_by_itself_after_the_pause(mb, monkeypatch):
    mb.mode = {"recording": "503"}
    for _ in range(AG.MB_GIVE_UP):
        AG.mb_try("recording", {"query": "isrc:(X)"})
    assert AG.mb_try("recording", {"query": "isrc:(X)"}) == (None, False) and mb.calls["recording"] == AG.MB_GIVE_UP
    AG._state["down_until"] = 0.0                                               # the pause has passed
    mb.mode = {}
    assert AG.mb_try("recording", {"query": "isrc:(QZFAKE0000000)"})[1] is True


# ── candidates.py: the genres of the chosen new songs, and seed relationships ──

def chosen_songs(n=N):
    return [{"artist": a, "isrc": ISRC[a]} for a in NAMES[:n]]


def test_candidate_genres_outage_leaves_no_empty_marker(mb):
    mbids, genres = {}, {}
    mb.mode = {k: "503" for k in ("recording", "genres_batch", "genre")}
    candidates.candidate_genres(chosen_songs(), mbids, genres)                  # (must not raise)
    assert genres == {} and mbids == {} and net._degraded["genres"] == N


def test_candidate_genres_real_not_found_is_still_an_empty_marker(mb):
    mb.unknown = {NAMES[1]}
    mbids, genres = {}, {}
    candidates.candidate_genres(chosen_songs(), mbids, genres)
    assert genres[NAMES[1]] == {} and genres[NAMES[0]] == {"trap": 5} and net._degraded == {}


def test_candidate_genres_partial_outage_then_recovery(mb):
    mbids, genres = {}, {}
    mb.fail_calls = {"recording": {2}, "genres_batch": {1}}
    candidates.candidate_genres(chosen_songs(), mbids, genres)
    assert NAMES[10] not in genres and NAMES[10] not in mbids                   # ISRC batch 2 failed: not marked empty
    assert NAMES[0] not in genres                                               # genre batch 1 failed: not marked empty either
    assert genres[NAMES[25]] == {"trap": 5}                                     # other batches fine
    mb.fail_calls = {}
    AG.reset_run_state()
    candidates.candidate_genres(chosen_songs(), mbids, genres)                  # next run: only the gaps are asked
    assert len(genres) == N and all(g == {"trap": 5} for g in genres.values())


def test_relationship_lookup_outage_skips_the_seed_and_is_not_cached(mb, monkeypatch):
    saved = {}
    monkeypatch.setattr(candidates, "N_SEEDS", 3)
    monkeypatch.setattr(candidates, "library", lambda *a: (None, None, None, {NAMES[0]: 3, NAMES[1]: 2, NAMES[2]: 1}, None))
    monkeypatch.setattr(candidates, "load", lambda name, default=None: {n: MBID[n] for n in NAMES} if name == "artist_mbids.json" else
                        ({} if name == "mb_relations.json" else {}))
    monkeypatch.setattr(candidates, "save", lambda name, obj: saved.__setitem__(name, dict(obj)))
    monkeypatch.setattr(candidates, "fan", lambda fn, items, **k: [])
    mb.fail_calls = {"rels": {2}}                                               # the second seed's lookup fails
    candidates.warm_relations()                                                 # (must not raise)
    assert set(saved["mb_relations.json"]) == {MBID[NAMES[0]], MBID[NAMES[2]]}  # the failed seed is not cached as "no relations"
    assert net._degraded["connections"] == 1
    assert any(k == "mb_connections_degraded" for k, _ in mb.facts)


# ── the multi-user path (frequency/services/genres.py) ──

@pytest.fixture
def library(mb):
    ids = {}
    with db.system() as cur:
        for n in NAMES:
            t = catalog.resolve_track(cur, title=f"Song {n}", artists=[n], ids={"spotify": f"sp-{n}"}, isrc=ISRC[n], source="t")
            cur.execute("SELECT artist_id FROM track_artists WHERE track_id = %s", (t,))
            ids[n] = cur.fetchone()["artist_id"]
    return ids


def rows(sql, *args):
    with db.system() as cur:
        cur.execute(sql, args)
        return cur.fetchall()


def test_shared_catalogue_outage_writes_nothing_and_remembers_nothing(mb, library):
    mb.mode = {k: "503" for k in ("recording", "genre", "isrc", "genres_batch", "artist")}
    stats = mu_genres.ensure(library.values())                                 # (must not raise)
    assert stats["unavailable"] == N and stats["resolved"] == 0 and stats["described"] == 0
    assert rows("SELECT count(*) AS n FROM artist_genres")[0]["n"] == 0
    assert rows("SELECT count(*) AS n FROM provider_cache WHERE provider IN ('mb_artist_unknown', 'mb_genres_none')")[0]["n"] == 0
    assert all(not provider_cache.fresh("mb_artist_unknown", str(a), 86400) for a in library.values())


def test_shared_catalogue_recovers_on_the_next_call(mb, library):
    mb.mode = {k: "503" for k in ("recording", "genre", "isrc", "genres_batch", "artist")}
    mu_genres.ensure(library.values())
    mb.mode = {}
    AG.reset_run_state()
    stats = mu_genres.ensure(library.values())
    assert stats["resolved"] == N and stats["described"] == N and stats.get("unavailable", 0) == 0
    assert rows("SELECT count(*) AS n FROM artist_genres WHERE genre = 'trap'")[0]["n"] == N


def test_shared_catalogue_real_unknown_is_still_remembered(mb, library):
    mb.unknown = {NAMES[0]}
    stats = mu_genres.ensure(library.values())
    assert stats["unknown"] == 1 and provider_cache.fresh("mb_artist_unknown", str(library[NAMES[0]]), 86400)


# ── N-20: a short outage costs seconds; skipped artists are asked again ──

def test_pause_grows_with_each_failed_attempt_and_resets_on_success(mb):
    waits = []
    for n in range(5):
        for _ in range(AG.MB_GIVE_UP if n == 0 else 1):                       # after a pause one failure closes it again
            AG._count_failure(requests.ConnectionError("down"))
        waits.append(round(AG.pause_remaining()))
        AG._state["down_until"] = 0.0                                         # the pause has passed
    assert waits == [30, 60, 120, 300, 300]
    mb.mode = {"rels": "ok"}
    assert AG.mb_try("artist/" + MBID[NAMES[0]], {"inc": "artist-rels"})[1] is True
    assert AG._state["trips"] == 0


def test_candidate_genres_asks_again_after_the_pause_and_recovers(mb, monkeypatch):
    monkeypatch.setattr(candidates, "GENRE_RETRY_ROUNDS", 3)
    mbids, genres = {}, {}
    mb.fail_calls = {"recording": {2}, "genres_batch": {1}}                   # the same outage as the one-pass test
    slept = []
    candidates.candidate_genres(chosen_songs(), mbids, genres, sleep=slept.append)
    assert len(genres) == N and all(g == {"trap": 5} for g in genres.values())
    assert slept and net._degraded.get("genres", 0) == 0                      # recovered inside this run: nothing is reported lost


def test_candidate_genres_gives_up_after_the_retry_rounds(mb, monkeypatch):
    monkeypatch.setattr(candidates, "GENRE_RETRY_ROUNDS", 2)
    mb.mode = {k: "503" for k in ("recording", "genres_batch", "genre")}
    slept = []
    candidates.candidate_genres(chosen_songs(), {}, {}, sleep=slept.append)    # (must not raise or loop forever)
    assert len(slept) == 2 and net._degraded["genres"] == N


# ── QA-3: only "MusicBrainz didn't answer" is an outage ──

def test_a_bug_in_our_own_code_is_not_reported_as_an_outage(mb, monkeypatch):
    def broken(*a, **k):
        raise ValueError("our own mistake")
    monkeypatch.setattr(net, "get", broken)
    with pytest.raises(ValueError):
        AG.mb_try("artist", {"query": "x"})


def test_an_unreadable_body_is_still_an_outage(mb, monkeypatch):
    class Bad(Resp):
        def json(self):
            raise ValueError("Expecting value")
    monkeypatch.setattr(net, "get", lambda *a, **k: Bad({}))
    assert AG.mb_try("artist", {"query": "x"}) == (None, False)
