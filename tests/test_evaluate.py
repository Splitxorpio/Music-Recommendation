"""tools/evaluate.py: the metric maths, the holdout split (no leakage) and a synthetic end-to-end run whose
right answer is known."""
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import evaluate as ev  # noqa: E402


def test_auc_known_values():
    assert ev.auc([3, 4], [1, 2]) == 1.0
    assert ev.auc([1, 2], [3, 4]) == 0.0
    assert ev.auc([1, 3], [2, 4]) == 0.25
    assert ev.auc([5, 5], [5, 5]) == 0.5                       # ties count half
    assert ev.auc([], [1]) is None and ev.auc([1], []) is None


def test_auc_matches_brute_force():
    rng = np.random.default_rng(1)
    p, n = rng.integers(0, 10, 30), rng.integers(0, 10, 40)
    brute = np.mean([(a > b) + 0.5 * (a == b) for a in p for b in n])
    assert ev.auc(p, n) == pytest.approx(brute)


def test_bootstrap_interval_brackets_estimate_and_is_reproducible():
    rng = np.random.default_rng(2)
    p, n = rng.normal(1, 1, 60), rng.normal(0, 1, 90)
    a, lo, hi = ev.bootstrap_auc(p, n, reps=300)
    assert lo < a < hi and 0.5 < lo
    assert ev.bootstrap_auc(p, n, reps=300) == (a, lo, hi)
    assert ev.bootstrap_auc([], [1]) == (None, None, None)


def test_hit_at_k():
    h = ev.hit_at_k([10, 9, 1], [8, 7, 6, 5], k=3)
    assert h == {"hits": 2, "k": 3, "expected_by_chance": round(3 * 3 / 7, 2)}
    assert ev.hit_at_k([], [], k=3) is None


def song(name, artist, sources, f=0.5, bass=0.7, rng=None):
    jitter = (lambda: float(rng.normal(0, 0.03))) if rng is not None else (lambda: 0.0)   # real traits never have zero spread
    feats = {k: min(1.0, max(0.0, f + jitter())) for k in ["energy", "danceability", "valence", "acousticness",
                                                           "speechiness", "instrumentalness", "liveness"]}
    feats |= {"tempo": 120.0 + 100 * (f - 0.5) + 50 * jitter(), "loudness": -8.0 + 10 * (f - 0.5) + 5 * jitter()}
    return {"name": name, "artists": [artist], "sources": sources, "feature_source": "official", "features": feats,
            "bass": {"low_end_share": bass}}


def test_split_holds_out_only_newest_and_drops_twin_releases():
    lib = {"a": song("Old", "X", ["saved", "top_long_term"]),
           "b": song("New", "Y", ["top_short_term"]),
           "c": song("Twin", "Z", ["recent"]),                 # the same song also in the reference under another id
           "d": song("Twin", "Z", ["saved"]),
           "e": song("Mixed", "W", ["recent", "saved"]),
           "f": dict(song("NoBass", "V", ["recent"]), bass=None)}
    ref, hold = ev.split(lib, ev.HOLDOUTS["newest_lists_only"])
    assert set(hold) == {"b"}                                  # c has a twin, e is also saved, f has no bass
    assert set(ref) == {"a", "d", "e"} and not set(ref) & set(hold)   # newest-list songs never stay in the reference


def synthetic(rng, n_lib=140, n_new=30, n_pool=150):
    """Library near feature value 0.8; the newest favourites too; the candidate pool near 0.2. A scorer that
    sees taste must put the newest favourites above the pool."""
    lib = {}
    for i in range(n_lib):
        srcs = ["top_short_term"] if i < n_new else ["saved", "top_long_term"]
        lib[f"s{i}"] = song(f"Song {i}", f"Artist {i % 20}", srcs, f=float(np.clip(rng.normal(0.8, 0.05), 0, 1)),
                            bass=float(np.clip(rng.normal(0.8, 0.03), 0, 1)), rng=rng)
    pool = {}
    for i in range(n_pool):
        s = song(f"Cand {i}", f"Other {i % 30}", [], f=float(np.clip(rng.normal(0.2, 0.05), 0, 1)),
                 bass=float(np.clip(rng.normal(0.4, 0.03), 0, 1)), rng=rng)
        pool[f"dz{i}"] = {"id": f"dz{i}", "title": s["name"], "artist": s["artists"][0], "artists": s["artists"],
                          "features": s["features"], "feature_source": "official", "bass": s["bass"], "mode": "new",
                          "links": [{"via": "Artist 1", "type": "related", "strength": 0.1}], "release_date": "2021-05-01"}
    return lib, pool


def test_end_to_end_on_synthetic_data_with_a_known_answer(monkeypatch, tmp_path):
    rng = np.random.default_rng(3)
    lib, pool = synthetic(rng)
    import json
    (tmp_path / "enriched.json").write_text(json.dumps(lib))
    (tmp_path / "candidates.json").write_text(json.dumps(pool))
    (tmp_path / "artist_genres.json").write_text(json.dumps({f"Artist {i}": {"rap": 3} for i in range(20)}
                                                            | {f"Other {i}": {"rap": 3} for i in range(30)}))
    monkeypatch.setenv("FREQUENCY_CACHE", str(tmp_path))
    rep = ev.run(tmp_path, n_init=5, reps=50, repeats=2)
    h = next(x for x in rep["holdouts"] if x["holdout"] == "newest_lists_only")
    assert h["holdout_songs"] == 30 and h["pool_songs"] == 150
    assert h["auc_sound"]["auc"] > 0.9                         # the scorer can see taste when taste is there
    assert h["auc_sound"]["ci95"][0] <= h["auc_sound"]["auc"] <= h["auc_sound"]["ci95"][1]
    assert h["hit_at_25"]["sound_only"]["hits"] >= 20          # chance would be ~4
    assert h["small_sample"] is False
    assert rep["connection"].startswith("not evaluable")
    assert "newest_lists_only" in ev.render(rep)
