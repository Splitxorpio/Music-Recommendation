"""Overlapping runs must not deadlock while registering their candidate songs (gap analysis A-7 / P-4).

The old stage_gather resolved ~1,300 candidates in one transaction (with network calls inside), taking
advisory locks in each run's own order. test_old_shape_deadlocks keeps that shape as a control, so these tests
prove the harness can see the failure, not just that the new code avoids it."""
import threading

import psycopg.errors
import pytest

from frequency import catalog, db
from frequency.services import pipeline


def cand(n, artist):
    return {"deezer_id": 1000 + n, "title": f"Song {n}", "artist": artist, "artist_dz": hash(artist) % 10_000,
            "artists": [artist], "isrc": f"USAAA{n:07d}", "duration": 180}


def pool(n=200, artists=7):
    return {f"dz{1000 + i}": cand(i, f"Artist {i % artists}") for i in range(n)}


def test_old_shape_deadlocks():
    """Two transactions taking the same two song locks in opposite order: PostgreSQL aborts one of them."""
    barrier = threading.Barrier(2, timeout=10)
    errors = []

    def run(first, second):
        try:
            with db.system() as cur:
                catalog.resolve_track(cur, first["title"], [first["artist"]], ids={"deezer": first["deezer_id"]}, isrc=first["isrc"], source="t")
                barrier.wait()
                catalog.resolve_track(cur, second["title"], [second["artist"]], ids={"deezer": second["deezer_id"]}, isrc=second["isrc"], source="t")
        except Exception as e:                      # noqa: BLE001 - collected and asserted on below
            errors.append(e)

    a, b = cand(1, "Artist A"), cand(2, "Artist B")
    ts = [threading.Thread(target=run, args=(a, b)), threading.Thread(target=run, args=(b, a))]
    [t.start() for t in ts]
    [t.join(30) for t in ts]
    assert any(isinstance(e, psycopg.errors.DeadlockDetected) for e in errors), errors


@pytest.mark.parametrize("round_", range(3))
def test_overlapping_runs_do_not_deadlock(monkeypatch, round_):
    import deezer
    monkeypatch.setattr(deezer, "get", lambda *a, **k: {"album": {"cover_xl": "https://example.test/c.jpg"}})
    forward = pool()
    backward = dict(reversed(list(pool().items())))             # the same songs, the other run's order
    errors, start = [], threading.Barrier(2, timeout=10)

    def run(c):
        try:
            start.wait()
            pipeline.register_candidates(c)
        except Exception as e:                       # noqa: BLE001
            errors.append(e)

    ts = [threading.Thread(target=run, args=(forward,)), threading.Thread(target=run, args=(backward,))]
    [t.start() for t in ts]
    [t.join(60) for t in ts]
    assert not errors, errors
    assert {c["track_id"] for c in forward.values()} == {c["track_id"] for c in backward.values()}
    assert len({c["track_id"] for c in forward.values()}) == len(forward)       # one track per song, no duplicates
    with db.system() as cur:
        cur.execute("SELECT count(*) AS n FROM tracks")
        assert cur.fetchone()["n"] == len(forward)


def test_no_network_call_inside_a_transaction(monkeypatch):
    import deezer
    inside = []
    real_system = db.system
    depth = threading.local()

    from contextlib import contextmanager

    @contextmanager
    def tracked():
        depth.n = getattr(depth, "n", 0) + 1
        try:
            with real_system() as cur:
                yield cur
        finally:
            depth.n -= 1

    def fake_get(*a, **k):
        inside.append(getattr(depth, "n", 0))
        return {"album": {}}

    monkeypatch.setattr(db, "system", tracked)
    monkeypatch.setattr(deezer, "get", fake_get)
    pipeline.register_candidates(pool(60))
    assert inside and not any(inside), "deezer.get was called while a transaction was open"


def test_transactions_are_small(monkeypatch):
    import deezer
    monkeypatch.setattr(deezer, "get", lambda *a, **k: {})
    sizes = []
    real = pipeline._register_batch
    monkeypatch.setattr(pipeline, "_register_batch", lambda batch, covers: (sizes.append(len(batch)), real(batch, covers))[1])
    pipeline.register_candidates(pool(120), batch_size=50)
    assert sizes == [50, 50, 20]


def test_deadlock_victim_batch_is_retried(monkeypatch):
    import deezer
    monkeypatch.setattr(deezer, "get", lambda *a, **k: {})
    monkeypatch.setattr(pipeline.time, "sleep", lambda s: None)
    real, calls = pipeline._register_batch, {"n": 0}

    def flaky(batch, covers):
        calls["n"] += 1
        if calls["n"] == 1:
            raise psycopg.errors.DeadlockDetected("simulated")
        return real(batch, covers)

    monkeypatch.setattr(pipeline, "_register_batch", flaky)
    c = pool(30)
    pipeline.register_candidates(c)
    assert calls["n"] == 2 and all("track_id" in v for v in c.values())


def test_persistent_deadlock_is_raised_not_hidden(monkeypatch):
    import deezer
    monkeypatch.setattr(deezer, "get", lambda *a, **k: {})
    monkeypatch.setattr(pipeline.time, "sleep", lambda s: None)

    def always(batch, covers):
        raise psycopg.errors.DeadlockDetected("simulated")

    monkeypatch.setattr(pipeline, "_register_batch", always)
    with pytest.raises(psycopg.errors.DeadlockDetected):
        pipeline.register_candidates(pool(10))
