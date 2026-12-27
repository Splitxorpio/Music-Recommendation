"""tools/restage_pool.py without the network: undoing stage 2's marks, replaying the choice, and the cost count."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import restage_pool as rp  # noqa: E402


def pool_cands():
    base = {"mode": "new", "hop": 1, "artist": "A", "has_preview": True}
    return {
        "off_measured": {**base, "id": "off_measured", "features": {"energy": .5}, "feature_source": "official", "measured": True,
                         "bass": {"low_end_share": .6}, "spotify_url": "u", "spotify_id": "i", "spotify_exact": True},
        "est_measured": {**base, "id": "est_measured", "features": {"energy": .7}, "feature_source": "estimated_from_preview",
                         "measured": True, "bass": {"low_end_share": .4}},
        "no_clip": {**base, "id": "no_clip", "has_preview": False, "features": None, "feature_source": "no_data", "measured": True},
        "untouched": {**base, "id": "untouched", "features": None, "feature_source": "no_data"},
    }


def test_reset_undoes_stage_2_and_keeps_what_the_pool_measured():
    original = pool_cands()
    cands, store = rp.reset_measurements(original)
    o, e = cands["off_measured"], cands["est_measured"]
    assert o["features"] == {"energy": .5} and o["feature_source"] == "official"          # official values stay
    for k in rp.GENERATED:
        assert k not in o and k not in e
    assert e["features"] is None and e["feature_source"] == "no_data"                      # an estimate goes back to "unknown"
    assert store == {"off_measured": {"bass": {"low_end_share": .6}, "est": None},
                     "est_measured": {"bass": {"low_end_share": .4}, "est": {"energy": .7}}}   # reused measurements, nothing else
    assert "no_clip" not in store and "untouched" not in store
    assert original["est_measured"]["measured"] is True                                     # the input pool is not modified


def test_what_counts_as_an_analysis():
    c = pool_cands()
    assert not rp.needs_analysis(c["off_measured"])          # official values: nothing to send
    assert rp.needs_analysis(c["est_measured"])              # clip, no official values
    assert not rp.needs_analysis(c["no_clip"])               # nothing to analyse
    assert rp.needs_analysis(c["untouched"])


def test_plan_replays_the_choice_on_the_reset_pool(monkeypatch):
    import candidates
    import recommend
    seen = {}

    def fake_score_all(cands, profile=None, artist_genres=None, calibration=None):
        seen["features"] = {i: c["features"] for i, c in cands.items()}
        return [{**c, "parts": {"sound": None if c["features"] is None else 80.0, "scene": None, "connection": 10.0}}
                for c in cands.values()]
    monkeypatch.setattr(recommend, "score_all", fake_score_all)
    monkeypatch.setattr(candidates, "STAGE2_PER_BUCKET", 2)
    pool = {"candidates": pool_cands(), "profile": {}, "provenance": {"dig_date": "2026-12-26"}}
    ids, cands = rp.plan(pool, "baseline")
    assert seen["features"]["est_measured"] is None            # scored as it was BEFORE it was measured
    assert ids == ["off_measured", "est_measured"]            # 45 for the known sound, then the first of three ties at 30
    s = rp.summarise(pool, ids, cands, {"off_measured": ("h1", "isrc"), "untouched": ("h2", "isrc")})
    assert s == {"chosen": 2, "holdout_in_pool": 2, "holdout_chosen": 1, "analyses_needed": 1, "new_songs_vs_pool": 0}
