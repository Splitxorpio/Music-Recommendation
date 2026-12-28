"""Provider data is validated before it is stored (finding #10): a ReccoBeats clip analysis that is empty,
partial, non-numeric, not finite or out of range is rejected, never written to the shared catalogue, and a
burst of them opens the breaker. `remeasure` finds estimates stored before that check existed."""
import argparse
import copy
import datetime
import time

import pytest

import enrich_audio
import net
from frequency import catalog, cli, db
from frequency.services import measure

GOOD = {"acousticness": 0.12, "danceability": 0.61, "energy": 0.8, "instrumentalness": 0.01, "liveness": 0.2,
        "loudness": -6.5, "speechiness": 0.05, "valence": 0.4, "tempo": 128.0}


def corrupt(**changes):
    d = copy.deepcopy(GOOD)
    for k, v in changes.items():
        if v is KeyError:
            d.pop(k)
        else:
            d[k] = v
    return d


BAD = {
    "empty object": {},
    "not an object": [GOOD],
    "missing trait": corrupt(tempo=KeyError),
    "null trait": corrupt(energy=None),
    "string value": corrupt(energy="0.8"),
    "boolean value": corrupt(energy=True),
    "NaN": corrupt(valence=float("nan")),
    "infinity": corrupt(loudness=float("inf")),
    "fraction above 1": corrupt(energy=1.7),
    "negative fraction": corrupt(acousticness=-0.2),
    "loudness far too loud": corrupt(loudness=40.0),
    "loudness far too quiet": corrupt(loudness=-300.0),
    "tempo too high": corrupt(tempo=400.0),
    "negative tempo": corrupt(tempo=-1.0),
}


class FakeResponse:
    def __init__(self, body, status=200, text_body=None):
        self.status_code, self._body, self.content = status, body, (text_body or b"")

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


@pytest.fixture
def clip(tmp_path):
    p = tmp_path / "x.mp3"
    p.write_bytes(b"not really audio")
    return p


@pytest.fixture(autouse=True)
def calm_service(monkeypatch):
    """Each test starts with a closed-and-empty breaker for the upload service and no audit-log writes."""
    sv = net._services["reccobeats_upload"]
    sv.invalid.clear()
    sv.closed_until = 0.0
    monkeypatch.setattr(net, "analysed", lambda *a, **k: None)
    yield sv
    sv.invalid.clear()
    sv.closed_until = 0.0


def answer(monkeypatch, body, status=200):
    monkeypatch.setattr(net, "post", lambda *a, **k: FakeResponse(body, status))


# ── the validator ──

def test_a_good_analysis_has_no_problems():
    assert enrich_audio.validate_traits(GOOD) == []
    assert enrich_audio.validate_traits({**GOOD, "key": 5, "mode": 1, "id": "extra"}) == []   # extras are fine


def test_boundary_values_are_accepted():
    assert enrich_audio.validate_traits({**GOOD, "energy": 0, "valence": 1, "loudness": 0.0, "tempo": 250}) == []


@pytest.mark.parametrize("name", BAD)
def test_corrupt_answers_have_problems(name):
    assert enrich_audio.validate_traits(BAD[name]), name


# ── analyse_clip (single-user and shared path both call it) ──

def test_valid_answer_passes_through(monkeypatch, clip):
    answer(monkeypatch, GOOD)
    assert enrich_audio.analyse_clip(clip) == GOOD


@pytest.mark.parametrize("name", BAD)
def test_corrupt_answer_is_rejected_as_no_estimate(monkeypatch, clip, name):
    answer(monkeypatch, BAD[name])
    assert enrich_audio.analyse_clip(clip) is None


def test_body_that_is_not_json_is_rejected_not_a_crash(monkeypatch, clip):
    answer(monkeypatch, ValueError("Expecting value"))
    assert enrich_audio.analyse_clip(clip) is None


def test_http_error_is_still_no_estimate(monkeypatch, clip):
    answer(monkeypatch, GOOD, status=500)
    assert enrich_audio.analyse_clip(clip) is None


def test_single_user_measure_one_treats_a_rejection_as_no_estimate(monkeypatch, clip):
    answer(monkeypatch, {})
    monkeypatch.setattr(enrich_audio, "download", lambda i, m: clip)
    monkeypatch.setattr(enrich_audio, "bass_from_clip", lambda c: {"low_end_share": 0.1})
    assert enrich_audio.measure_one("sp1", {}, True, True) == ({"low_end_share": 0.1}, None)


# ── the breaker ──

def test_burst_of_rejections_opens_the_breaker(monkeypatch, clip, calm_service):
    answer(monkeypatch, {})
    for _ in range(net.INVALID_TRIP - 1):
        enrich_audio.analyse_clip(clip)
    assert calm_service.closed_until == 0.0
    enrich_audio.analyse_clip(clip)
    assert calm_service.closed_until > time.monotonic() + net.INVALID_COOLDOWN - 5
    assert net._stats["reccobeats_upload"]["invalid_responses"] >= net.INVALID_TRIP


def test_old_rejections_do_not_count(calm_service):
    now = time.monotonic()
    calm_service.invalid.extend([now - net.INVALID_WINDOW - 5] * (net.INVALID_TRIP - 1))
    assert net.invalid_response("reccobeats_upload") is False
    assert calm_service.closed_until == 0.0


# ── the shared job: nothing is written for a rejected answer ──

def new_track(name="Song"):
    with db.system() as cur:
        return catalog.resolve_track(cur, title=name, artists=["Artist"], ids={"spotify": f"sp-{name}"}, source="t")


def rows(track_id, kind="clip_estimate"):
    with db.system() as cur:
        cur.execute("SELECT * FROM track_measurements WHERE track_id = %s AND kind = %s ORDER BY id", (track_id, kind))
        return cur.fetchall()


@pytest.fixture
def job_env(monkeypatch, clip):
    monkeypatch.setattr(measure, "find_clip", lambda t: (clip, "deezer"))
    monkeypatch.setattr(enrich_audio, "bass_from_clip", lambda c: {"low_end_share": 0.2})
    monkeypatch.setattr(measure, "evict_clip", lambda t, p: None)


@pytest.mark.parametrize("name", BAD)
def test_job_stores_nothing_for_a_corrupt_answer_and_fails_for_retry(monkeypatch, job_env, name):
    t = new_track()
    answer(monkeypatch, BAD[name])
    with pytest.raises(RuntimeError):
        measure.run_measure_track({"payload": {"track_id": t}})
    assert rows(t) == []                                  # no estimate, so the song still counts as missing
    assert t in measure.missing([t])


def test_job_stores_a_valid_answer(monkeypatch, job_env):
    t = new_track()
    answer(monkeypatch, GOOD)
    assert measure.run_measure_track({"payload": {"track_id": t}})["outcome"] == "measured"
    [r] = rows(t)
    assert r["values"] == GOOD and r["confidence"] in ("estimated", "unvalidated", "low_confidence")


def test_last_gate_in_the_job_refuses_a_partial_even_if_analyse_clip_let_it_through(monkeypatch, job_env):
    t = new_track()
    monkeypatch.setattr(enrich_audio, "analyse_clip", lambda c: {"energy": 0.5, "id": "x"})
    with pytest.raises(RuntimeError):
        measure.run_measure_track({"payload": {"track_id": t}})
    assert rows(t) == []


# ── remeasure ──

def plant(track, values, when=None):
    with db.system() as cur:
        mid = catalog.record_measurement(cur, track, "clip_estimate", "reccobeats_analysis", values,
                                         confidence="unvalidated", clip_source="deezer")
        if when:
            cur.execute("UPDATE track_measurements SET measured_at = %s WHERE id = %s", (when, mid))
    return mid


def remeasure(**kw):
    cli.cmd_remeasure(argparse.Namespace(since=kw.get("since"), dry_run=kw.get("dry_run", False)))


def live_jobs():
    with db.system() as cur:
        cur.execute("SELECT idempotency_key FROM jobs WHERE kind = 'measure_track' AND status IN ('queued', 'running', 'retry_wait')")
        return {r["idempotency_key"] for r in cur.fetchall()}


def test_remeasure_finds_retires_and_requeues_only_the_bad_rows(capsys):
    empty, partial, fine, old = (new_track(n) for n in ("empty", "partial", "fine", "old"))
    plant(empty, {})
    plant(partial, {"energy": 0.5, "tempo": 120})
    fine_id = plant(fine, GOOD)
    plant(old, {}, when="2020-01-01")

    remeasure(dry_run=True)                                       # lists, changes nothing
    assert "3 clip estimate" in capsys.readouterr().out
    assert len(rows(empty)) == 1 and rows(empty)[0]["superseded_at"] is None and not live_jobs()

    remeasure(since=datetime.date(2024, 1, 1))      # the 2020 row is outside --since
    assert live_jobs() == {f"measure:{empty}", f"measure:{partial}"}
    with db.system() as cur:
        cur.execute("SELECT track_id, flags FROM track_measurements WHERE superseded_at IS NOT NULL ORDER BY id")
        done = cur.fetchall()
    assert [d["track_id"] for d in done] == [empty, partial] and all("rejected_invalid" in d["flags"] for d in done)
    assert rows(fine)[0]["id"] == fine_id and rows(fine)[0]["superseded_at"] is None
    assert [r for r in rows(old) if r["superseded_at"] is None]   # untouched by --since

    remeasure()                                                   # without --since the old one is found too
    assert f"measure:{old}" in live_jobs()


def test_remeasure_with_nothing_wrong_does_nothing(capsys):
    plant(new_track("ok"), GOOD)
    remeasure()
    assert "0 clip estimate" in capsys.readouterr().out and not live_jobs()


def test_a_retired_poisoned_row_is_replaced_by_a_good_measurement(monkeypatch, job_env):
    t = new_track()
    plant(t, {})
    remeasure()
    answer(monkeypatch, GOOD)
    measure.run_measure_track({"payload": {"track_id": t}})
    current = [r for r in rows(t) if r["superseded_at"] is None]
    assert len(current) == 1 and current[0]["values"] == GOOD


# ── N-2 / N-3: the other places provider values come in ──

def test_validator_can_check_only_some_traits():
    no_tempo = {k: v for k, v in GOOD.items() if k != "tempo"}
    assert enrich_audio.validate_traits(no_tempo)                                       # tempo is required by default
    assert enrich_audio.validate_traits(no_tempo, keys=[k for k in GOOD if k != "tempo"]) == []
    assert enrich_audio.validate_traits({**no_tempo, "energy": 3}, keys=["energy"])


def test_calibration_never_receives_a_partial_analysis(monkeypatch, clip):
    import calibrate
    answer(monkeypatch, {"energy": 0.5})                                                # what a poisoned answer looks like
    assert calibrate.analyse(clip, "audio/mpeg") is None
    answer(monkeypatch, GOOD)
    assert calibrate.analyse(clip, "audio/mpeg") == GOOD


class OkResponse(FakeResponse):
    ok = True


def official_answer(monkeypatch, row):
    monkeypatch.setattr(net, "get", lambda *a, **k: OkResponse({"content": [row]}))


def official_track(name):
    with db.system() as cur:
        t = catalog.resolve_track(cur, title=name, artists=["Artist"], ids={"spotify": f"sp-{name}"}, source="t")
    return t, f"https://open.spotify.com/track/sp-{name}"


def test_partial_official_row_is_not_stored_so_the_song_can_still_be_estimated(monkeypatch):
    t, href = official_track("PartialOfficial")
    official_answer(monkeypatch, {"href": href, "energy": 0.5})                         # holes: would have blocked estimation forever
    assert measure.official([t]) == {}
    assert rows(t, "official") == []
    assert t in measure.missing([t])


def test_complete_official_row_is_still_stored(monkeypatch):
    t, href = official_track("CompleteOfficial")
    official_answer(monkeypatch, {"href": href, "id": "r1", **GOOD})
    assert measure.official([t])[t]["energy"] == GOOD["energy"]
    assert len(rows(t, "official")) == 1


def test_legacy_import_skips_rows_with_holes():
    from frequency import legacy_import
    assert legacy_import._usable({**GOOD, "key": 5, "mode": 1})
    assert not legacy_import._usable({})
    assert not legacy_import._usable(corrupt(energy=None))
