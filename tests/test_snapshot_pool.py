"""tools/snapshot_pool.py without the network: the holdout is removed from every input the dig reads, the
fingerprint is rebuilt from the reference only, private/provider files are not copied, and a dig that lost too
many genres to a MusicBrainz outage is not frozen as clean."""
import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import evaluate as ev  # noqa: E402
import snapshot_pool as sp  # noqa: E402

TRAITS = ["energy", "danceability", "valence", "acousticness", "speechiness", "instrumentalness", "liveness"]


def make_real_cache(root, n=120, n_new=30, seed=0):
    rng = np.random.default_rng(seed)
    enriched, features, isrc, tracks = {}, {}, {}, {}
    for i in range(n):
        sid = f"s{i}"
        newest = i < n_new
        f = {k: float(np.clip(rng.normal(0.5, 0.2), 0, 1)) for k in TRAITS}
        f |= {"tempo": float(rng.normal(120, 20)), "loudness": float(rng.normal(-8, 2))}
        enriched[sid] = {"name": f"Song {i}", "artists": [f"Artist {i if newest else i % 15}"],
                         "sources": ["top_short_term"] if newest else ["saved", "top_long_term"],
                         "feature_source": "official", "features": f, "bass": {"low_end_share": float(rng.uniform(.2, .8))}}
        features[sid] = {"isrc": f"ISRC{i}"}
        isrc[sid] = f"ISRC{i}"
        tracks[sid] = {"name": f"Song {i}", "artists": [f"Artist {i if newest else i % 15}"], "isrc": f"ISRC{i}"}
    for name, obj in (("enriched.json", enriched), ("features.json", features), ("isrc.json", isrc),
                      ("tracks.json", tracks), ("artist_genres.json", {"Artist 1": {"rap": 3}}),
                      ("artist_mbids.json", {"Artist 1": "mb-1"}), ("calibration_model.json", {}),
                      ("song_measurements.json", {"dz9": {"bass": None, "est": None}}),
                      ("deezer_cache.json", {"x": 1}), ("recco_suggestions.json", {"y": 1}),
                      ("candidates.json", {"dz1": {}}), ("spotify_cooldowns.json", {}), (".spotify_token", {"t": 1})):
        (root / name).write_text(json.dumps(obj))
    (root / "previews").mkdir()
    for sid in ("s0", "s50", "dz5"):                              # a holdout song, a reference song, a candidate
        (root / "previews" / f"{sid}.mp3").write_bytes(b"audio")
    return enriched


@pytest.fixture
def work_env(tmp_path, monkeypatch):
    import taste_profile
    monkeypatch.setattr(taste_profile, "CACHE", tmp_path / "work")
    monkeypatch.setattr(taste_profile, "N_INIT", 3)
    real = tmp_path / "real"
    real.mkdir()
    return real, tmp_path / "work"


def test_prepare_removes_the_holdout_from_every_input_and_rebuilds_the_fingerprint(work_env):
    real, work = work_env
    enriched = make_real_cache(real)
    prep = sp.prepare(real, work, "newest_lists_only")
    gone = {i for i, t in enriched.items() if t["sources"] == ["top_short_term"]}
    assert set(prep["chosen_ids"]) == gone and len(gone) == 30
    for name in ("enriched.json", "tracks.json", "features.json", "isrc.json"):
        have = set(json.loads((work / name).read_text()))
        assert not have & gone, name
        assert have == set(enriched) - gone, name
    profile = json.loads((work / "profile.json").read_text())
    assert set(profile["track_clusters"]) <= set(enriched) - gone                    # built from the reference only
    assert prep["reference_songs"] == 90
    # the real cache is untouched
    assert set(json.loads((real / "enriched.json").read_text())) == set(enriched)


def test_prepare_copies_only_the_whitelisted_facts_and_no_private_files(work_env):
    real, work = work_env
    make_real_cache(real)
    sp.prepare(real, work, "not_long_term")
    names = {p.name for p in work.iterdir()}
    assert {"artist_genres.json", "artist_mbids.json", "calibration_model.json", "song_measurements.json"} <= names
    for banned in (".spotify_token", "spotify_cooldowns.json", "deezer_cache.json", "recco_suggestions.json",
                   "candidates.json"):
        assert banned not in names
    markers = {p.name: p.stat().st_size for p in (work / "previews").iterdir()}
    assert markers == {"s50.mp3": 0}                       # an empty marker for a reference song's clip; no audio, no candidates


def test_prepare_supports_the_other_rule_and_rejects_unknown_ones(work_env):
    real, work = work_env
    make_real_cache(real)
    prep = sp.prepare(real, work, "not_long_term")
    assert len(prep["chosen_ids"]) == 30
    with pytest.raises(KeyError):
        sp.prepare(real, work / "x", "no_such_rule")


def _work_with_pool(work, n_artists=20, missing=0):
    work.mkdir(parents=True, exist_ok=True)
    (work / "previews").mkdir(exist_ok=True)
    (work / "previews" / "dz1.mp3").write_bytes(b"clip")
    (work / "previews" / "dz2.mp3").write_bytes(b"")                  # an empty marker is not a clip
    cands = {f"dz{i}": {"id": f"dz{i}", "artist": f"Cand {i}", "measured": True} for i in range(n_artists)}
    (work / "candidates.json").write_text(json.dumps(cands))
    (work / "candidates_meta.json").write_text(json.dumps({"gen_version": 1, "scoring_version": 1, "git_head": "abc",
                                                           "dig_date": "2026-12-26"}))
    (work / "artist_genres.json").write_text(json.dumps({f"Cand {i}": {"rap": 1} for i in range(n_artists - missing)}))
    (work / "enriched.json").write_text(json.dumps({"s1": {"name": "x", "artists": ["A"], "sources": ["saved"]}}))
    (work / "features.json").write_text("{}")
    (work / "isrc.json").write_text("{}")
    (work / "profile.json").write_text(json.dumps({"clusters": []}))


def phase(deezer=7, reccobeats=2, connections=0, lost=0):
    return {"attempt": 1, "requests": {"deezer": deezer, "reccobeats": reccobeats}, "caches": {"clips": [3, 4]},
            "degraded": {"genres": lost, "connections": connections}, "awake_s": 12.3, "wall_s": 15.0,
            "genres_lost_after": lost, "artists": 20}


PHASES = [phase()]
PREP = {"rule": "newest_lists_only", "chosen_ids": ["a", "b"], "reference_songs": 1, "worlds": 3}


def test_freeze_writes_the_pool_and_its_provenance(tmp_path):
    work, out = tmp_path / "w", tmp_path / "pool"
    _work_with_pool(work)
    prov = sp.freeze(work, out, PREP, PHASES)
    assert {p.name for p in out.iterdir()} == set(sp.FROZEN)
    assert json.loads((out / "pool_provenance.json").read_text()) == prov
    assert prov["clean"] is True and prov["requests_total"] == 9 and prov["requests"] == {"deezer": 7, "reccobeats": 2}
    assert prov["awake_s"] == 12.3 and prov["runs"] == 1 and prov["caches"] == {"clips": {"hits": 3, "misses": 4}}
    assert prov["holdout_rule"] == "newest_lists_only" and prov["holdout_chosen"] == 2
    assert prov["gen_version"] == 1 and prov["scoring_version"] == 1 and prov["git_head"] == "abc"
    assert prov["holdout_ids_digest"] == ev.ids_digest(["b", "a"])         # order does not matter
    assert json.loads((out / "clips.json").read_text()) == ["dz1"]
    assert json.loads((out / "candidates.json").read_text()) == json.loads((work / "candidates.json").read_text())
    assert not (tmp_path / "pool.partial").exists()


def test_a_dig_that_lost_too_many_genres_is_not_frozen_as_clean(tmp_path):
    work, out = tmp_path / "w", tmp_path / "pool"
    _work_with_pool(work, n_artists=20, missing=2)                          # 10% of the measured artists have no genres
    with pytest.raises(SystemExit, match="NOT FROZEN"):
        sp.freeze(work, out, PREP, PHASES)
    assert not out.exists()
    prov = sp.freeze(work, out, PREP, PHASES, allow_degraded=True)
    assert prov["clean"] is False and prov["degraded"]["measured_artists_without_genres"] == 2
    _work_with_pool(tmp_path / "w2", n_artists=40, missing=2)               # 5% exactly is allowed
    assert sp.freeze(tmp_path / "w2", tmp_path / "pool2", PREP, PHASES)["clean"] is True


def test_lost_connections_count_too(tmp_path):
    work = tmp_path / "w"
    _work_with_pool(work)
    with pytest.raises(SystemExit, match="NOT FROZEN"):
        sp.freeze(work, tmp_path / "pool", PREP, [phase(connections=3)])          # 3 of 25 seeds


def test_the_dig_cannot_reach_spotify(monkeypatch, tmp_path):
    import candidates
    import spotify_auth
    monkeypatch.setattr(spotify_auth, "client", spotify_auth.client)        # restored by monkeypatch afterwards
    monkeypatch.setattr(spotify_auth, "call", spotify_auth.call)
    seen = {}

    def fake_main():
        try:
            spotify_auth.client()
        except RuntimeError as ex:
            seen["blocked"] = str(ex)
    monkeypatch.setattr(candidates, "main", fake_main)
    sp.dig(tmp_path, tries=1)
    assert "never calls Spotify" in seen["blocked"]


def test_requests_add_up_over_runs_of_the_dig(tmp_path):
    work = tmp_path / "w"
    _work_with_pool(work)
    prov = sp.freeze(work, tmp_path / "pool", PREP, [phase(deezer=7), phase(deezer=3, reccobeats=1)])
    assert prov["requests"] == {"deezer": 10, "reccobeats": 3} and prov["runs"] == 2 and prov["awake_s"] == 24.6


def test_the_dig_asks_again_after_a_pause_for_the_missing_genres_only(tmp_path, monkeypatch):
    import candidates
    import spotify_auth
    monkeypatch.setattr(spotify_auth, "client", spotify_auth.client)
    monkeypatch.setattr(spotify_auth, "call", spotify_auth.call)
    monkeypatch.setattr(candidates, "CACHE", tmp_path / "w")        # top_up_genres saves through candidates.save
    work = tmp_path / "w"
    _work_with_pool(work, n_artists=20, missing=3)
    mains, asked = [], []
    monkeypatch.setattr(candidates, "main", lambda: mains.append(1))

    def fake_genres(need, mbids, genres):                           # MusicBrainz answers the second time
        asked.append(sorted(c["artist"] for c in need))
        for c in need:
            genres[c["artist"]] = {"rap": 1}
    monkeypatch.setattr(candidates, "candidate_genres", fake_genres)
    slept = []
    phases = sp.dig(work, tries=3, pause_s=7, sleep=slept.append)
    assert len(mains) == 1                                          # the dig itself is NOT repeated (it would re-pick songs)
    assert asked == [["Cand 17", "Cand 18", "Cand 19"]] and slept == [7]
    assert [(p["what"], p["genres_lost_after"]) for p in phases] == [("dig", 3), ("genre top-up", 0)]
    assert json.loads((work / "snapshot_phases.json").read_text()) == phases
    assert set(json.loads((work / "artist_genres.json").read_text())) == {f"Cand {i}" for i in range(20)}
    # one try only: no second round, whatever was lost
    _work_with_pool(tmp_path / "w2", n_artists=20, missing=3)
    assert len(sp.dig(tmp_path / "w2", tries=1, sleep=slept.append)) == 1


def test_a_full_dig_removes_nothing(work_env):
    real, work = work_env
    enriched = make_real_cache(real)
    prep = sp.prepare(real, work, "none")
    assert prep["chosen_ids"] == [] and prep["reference_songs"] == len(enriched)
    assert set(json.loads((work / "enriched.json").read_text())) == set(enriched)
    assert set(json.loads((work / "tracks.json").read_text())) == set(enriched)
