"""tools/evaluate.py --pool-dir: a frozen time-split pool evaluated with no network and no real cache. The
expected numbers are worked out by hand; the end-to-end run uses a synthetic library whose right answer is known."""
import argparse
import copy
import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import evaluate as ev  # noqa: E402
import test_evaluate as te  # noqa: E402  (the synthetic library generator)


def cand(cid, sound, scene, conn, mode="new", measured=True, **kw):
    return {"id": cid, "mode": mode, "measured": measured, "parts": {"sound": sound, "scene": scene, "connection": conn}, **kw}


def test_ranking_numbers_match_a_hand_computed_example():
    # positives A, B; negatives X, Y, Z. AUC = share of (positive, negative) pairs the positive wins.
    scored = [cand("A", 90, 50, 80), cand("B", 60, 20, 10), cand("X", 70, 40, 50),
              cand("Y", 30, 60, 90, mode="known"), cand("Z", 50, 10, 20)]
    matched = {"A": ("h1", "isrc"), "B": ("h2", "isrc")}
    out = ev.ranking_numbers(scored, matched, reps=50)
    a = out["all_modes"]
    assert a["auc_sound"]["auc"] == pytest.approx(5 / 6)          # A beats 3, B beats 2, of 6 pairs
    assert a["auc_scene"]["auc"] == pytest.approx(3 / 6)
    assert a["auc_connection"]["auc"] == pytest.approx(2 / 6)
    # total = .5 sound + .25 scene + .25 connection: A 77.5, B 37.5 against X 57.5, Y 52.5, Z 32.5 -> A wins 3, B wins 1
    assert a["auc_total"]["auc"] == pytest.approx(4 / 6)
    assert (a["auc_total"]["n_pos"], a["auc_total"]["n_neg"]) == (2, 3)
    assert a["hit_at_25"] == {"hits": 2, "k": 5, "expected_by_chance": 2.0}      # 5 songs, all fit in "25"
    n = out["new_only"]                                              # Y is a known-mode song: dropped
    assert (n["auc_sound"]["n_pos"], n["auc_sound"]["n_neg"]) == (2, 2)
    assert n["auc_sound"]["auc"] == pytest.approx(3 / 4)             # A beats X, Z; B beats Z
    assert ev.ranking_numbers(scored, matched, reps=50) == out        # fixed seed: same numbers twice


def test_unmeasured_candidates_and_missing_parts_are_left_out():
    scored = [cand("A", 90, None, 80), cand("X", 70, 40, 50), cand("U", 99, 99, 99, measured=False),
              cand("N", None, 99, 99)]
    out = ev.ranking_numbers(scored, {"A": ("h1", "isrc"), "U": ("h2", "isrc")}, reps=10)["all_modes"]
    assert (out["auc_sound"]["n_pos"], out["auc_sound"]["n_neg"]) == (1, 1)   # U unmeasured, N has no sound
    assert out["auc_scene"]["auc"] is None                                     # no positive has a scene value


def lib_song(name, artist):
    return {"name": name, "artists": [artist], "sources": ["recent"], "feature_source": "official",
            "features": {"energy": .5}, "bass": {"low_end_share": .5}}


def test_matching_prefers_isrc_then_falls_back_to_normalised_title_and_artist():
    hold = {"h1": lib_song("Alpha", "A1"), "h2": lib_song("Beta (feat. Z)", "B-2"), "h3": lib_song("Gamma", "C"),
            "h4": lib_song("Delta", "D")}
    f = {"energy": .5}
    cands = {"c1": {"isrc": "X1", "title": "Alpha (Remastered)", "artist": "someone else", "measured": True, "features": f},  # ISRC wins
             "c2": {"isrc": "NOPE", "title": "Beta - Radio Edit", "artist": "b2", "measured": True, "features": f},        # name match
             "c4": {"isrc": "X4", "title": "Delta", "artist": "D", "measured": False, "features": None},
             "c9": {"isrc": "X9", "title": "Unrelated", "artist": "Q", "measured": True, "features": f}}
    m = ev.match_holdout(hold, cands, {"h1": "X1", "h4": "X4"})
    assert m == {"c1": ("h1", "isrc"), "c2": ("h2", "name"), "c4": ("h4", "isrc")}
    ref = {"r1": lib_song("Old", "R")}
    r = ev.recall_numbers(ref, hold, {**cands, "c4": {**cands["c4"], "artists": ["D"]},
                                      "c1": {**cands["c1"], "artists": ["A1"]}}, m)
    assert (r["holdout_songs"], r["in_pool"], r["in_pool_measured"], r["in_pool_unmeasured"]) == (4, 3, 2, 1)
    assert r["matched_by_isrc"] == 2 and r["matched_by_name_only"] == 1
    assert r["in_pool_share"] == 0.75
    assert r["holdout_artists"] == 4 and r["holdout_artists_new_to_reference"] == 4     # none is a reference artist


def test_the_harness_title_normaliser_matches_the_digs():
    import enrich_audio
    for s in ["Song (feat. X)", "Song - Remastered 2011", "Song [Explicit]", "Song ft. X", "Song with Y", "Plain", "A.B.C!"]:
        assert ev._norm(s) == enrich_audio.norm(s), s


# ─── end to end on a synthetic library and a hand-built frozen pool ───

def build(tmp_path, monkeypatch, n_hold_in_pool=10, n_name_only=2):
    import taste_profile
    monkeypatch.setattr(taste_profile, "N_INIT", 3)
    rng = np.random.default_rng(3)
    lib, pool = te.synthetic(rng)
    cache, pdir = tmp_path / "cache", tmp_path / "pool"
    cache.mkdir()
    pdir.mkdir()
    genres = {f"Artist {i}": {"rap": 3} for i in range(20)} | {f"Other {i}": {"rap": 3} for i in range(30)}
    chosen = ev.chosen_ids(lib, ev.HOLDOUTS["newest_lists_only"])
    ref = {i: t for i, t in lib.items() if i not in chosen}
    (cache / "enriched.json").write_text(json.dumps(lib))
    (cache / "isrc.json").write_text(json.dumps({i: f"ISRC-{i}" for i in lib}))
    (cache / "calibration_model.json").write_text("{}")
    hold_ids = sorted(chosen)
    for k, hid in enumerate(hold_ids[:n_hold_in_pool]):         # the pool contains 10 of the 30 holdout songs
        t = lib[hid]
        pool[f"dzH{k}"] = {"id": f"dzH{k}", "title": t["name"] if k >= n_name_only else t["name"] + " (Remastered)",
                           "artist": t["artists"][0], "artists": t["artists"], "features": t["features"],
                           "feature_source": "official", "bass": t["bass"], "mode": "new", "hop": 1, "measured": True,
                           "isrc": f"ISRC-{hid}" if k >= n_name_only else f"OTHER-{k}",
                           "links": [{"via": "Artist 1", "type": "related", "strength": 0.2}], "release_date": "2024-05-01"}
    for i, c in pool.items():
        c.setdefault("measured", True)
        c.setdefault("hop", 1)
        c.setdefault("isrc", f"P-{i}")
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        profile = taste_profile.build_profile(ref, genres, {})
    files = {"candidates.json": pool, "artist_genres.json": genres, "reference_profile.json": profile, "clips.json": [],
             "pool_provenance.json": {"holdout_rule": "newest_lists_only", "holdout_ids_digest": ev.ids_digest(chosen),
                                      "holdout_chosen": len(chosen), "gen_version": 1, "scoring_version": 1,
                                      "git_head": "abc", "dig_date": "2026-12-26", "clean": True,
                                      "n_candidates": len(pool), "n_measured": len(pool), "reference_songs": len(ref)}}
    for name, obj in files.items():
        (pdir / name).write_text(json.dumps(obj))
    return cache, pdir, lib, pool


def test_end_to_end_recall_and_ranking_on_a_known_pool(tmp_path, monkeypatch):
    cache, pdir, lib, pool = build(tmp_path, monkeypatch)
    rep = ev.run_pool(cache, pdir, reps=50)
    r = rep["recall"]
    assert r["holdout_songs"] == 30 and r["in_pool"] == 10 and r["in_pool_measured"] == 10
    assert r["in_pool_share"] == pytest.approx(1 / 3, abs=1e-4)
    assert r["matched_by_isrc"] == 8 and r["matched_by_name_only"] == 2
    assert r["by_mode_hop"] == {"new/hop1": 10}
    a = rep["ranking"]["all_modes"]
    assert (a["auc_sound"]["n_pos"], a["auc_sound"]["n_neg"]) == (10, 150)
    assert a["auc_sound"]["auc"] > 0.9                    # positives sound like the library (0.8), negatives do not (0.2)
    assert a["auc_sound"]["ci95"][0] <= a["auc_sound"]["auc"] <= a["auc_sound"]["ci95"][1]
    assert a["hit_at_25"]["hits"] >= 8
    t = rep["product_top25"]
    assert t["picks"] == 25 and t["holdout_songs_among_picks"] >= 8
    assert t["median_release_year"] in (2021.0, 2024.0) and t["share_before_2020"] == 0.0
    assert rep["pool"]["gen_version"] == 1 and rep["pool"]["clean"] is True
    text = ev.render_pool(rep)
    assert "10/30 holdout songs are in the pool" in text and "newest_lists_only" in text


def test_the_same_frozen_pool_gives_the_same_numbers_twice(tmp_path, monkeypatch):
    cache, pdir, *_ = build(tmp_path, monkeypatch)
    one = json.dumps(ev.run_pool(cache, pdir, reps=60), sort_keys=True)
    two = json.dumps(ev.run_pool(cache, pdir, reps=60), sort_keys=True)
    assert one == two


def test_a_pool_dug_for_another_holdout_is_refused(tmp_path, monkeypatch):
    cache, pdir, lib, _ = build(tmp_path, monkeypatch)
    lib2 = copy.deepcopy(lib)
    lib2["s0"]["sources"] = ["saved"]                         # the library's newest-lists-only set changed since the dig
    (cache / "enriched.json").write_text(json.dumps(lib2))
    with pytest.raises(ev.PoolMismatch):
        ev.run_pool(cache, pdir, reps=10)


def test_a_folder_that_is_not_a_pool_is_refused(tmp_path):
    with pytest.raises(FileNotFoundError, match="snapshot_pool"):
        ev.load_pool(tmp_path)


def test_a_degraded_or_unstamped_pool_is_flagged_in_the_report(tmp_path, monkeypatch):
    cache, pdir, *_ = build(tmp_path, monkeypatch)
    prov = json.loads((pdir / "pool_provenance.json").read_text())
    prov |= {"clean": False, "gen_version": None}
    (pdir / "pool_provenance.json").write_text(json.dumps(prov))
    text = ev.render_pool(ev.run_pool(cache, pdir, reps=10))
    assert "DEGRADED" in text and "no version stamps" in text


def args(cache, pdir, out, **kw):
    return argparse.Namespace(cache=cache, pool_dir=pdir, pool_out=out, pool_name=None, reps=30, check_pool=False,
                              compare_pool=None, **kw)


def test_pool_baseline_write_then_check_and_drift(tmp_path, monkeypatch, capsys):
    cache, pdir, _, pool = build(tmp_path, monkeypatch)
    out = tmp_path / "pool_baseline.json"
    ev._main_pool(args(cache, pdir, out))
    saved = json.loads(out.read_text())
    assert list(saved["pools"]) == ["newest_lists_only"]
    ev._main_pool(args(cache, pdir, out))                          # rewriting keeps one entry
    assert list(json.loads(out.read_text())["pools"]) == ["newest_lists_only"]
    with pytest.raises(SystemExit) as ok:
        a = args(cache, pdir, out)
        a.check_pool = True
        ev._main_pool(a)
    assert ok.value.code == 0 and "Pool baseline unchanged" in capsys.readouterr().out
    pool["dzH0"]["release_date"] = "2001-01-01"                    # change the pool: the check must notice
    (pdir / "candidates.json").write_text(json.dumps(pool))
    with pytest.raises(SystemExit) as bad:
        a = args(cache, pdir, out)
        a.check_pool = True
        ev._main_pool(a)
    assert bad.value.code == 1 and "Differs" in capsys.readouterr().out
    with pytest.raises(SystemExit) as none:
        a = args(cache, pdir, out)
        a.check_pool, a.pool_name = True, "never_saved"
        ev._main_pool(a)
    assert none.value.code == 1


def test_compare_two_pools_reports_the_difference(tmp_path, monkeypatch):
    cache, pdir, _, pool = build(tmp_path, monkeypatch)
    one = ev.run_pool(cache, pdir, reps=20)
    two = ev.run_pool(cache, pdir, reps=20)
    same = ev.compare_pools(one, two)
    assert all(v["abs_diff"] in (0, 0.0, None) for v in same.values())
    two["recall"] = {**two["recall"], "in_pool": 7}
    assert ev.compare_pools(one, two)["recall songs in pool"] == {"a": 10, "b": 7, "abs_diff": 3}


def test_without_pool_dir_the_default_run_is_the_old_one(monkeypatch, tmp_path):
    """main() must reach the old code path untouched when --pool-dir is absent (the real-cache proof is `--check`)."""
    called = {}
    monkeypatch.setattr(ev, "run", lambda *a, **k: called.setdefault("run", {"holdouts": [], "x": 1}) or {})
    monkeypatch.setattr(ev, "render", lambda rep: "")
    monkeypatch.setattr(ev, "_main_pool", lambda a: called.setdefault("pool", True))
    monkeypatch.setattr(sys, "argv", ["evaluate.py", "--out", str(tmp_path / "o.json")])
    ev.main()
    assert "run" in called and "pool" not in called
    assert json.loads((tmp_path / "o.json").read_text()) == {"holdouts": [], "x": 1}


def test_overlap_of_two_song_sets():
    assert ev.overlap({"a", "b", "c"}, {"b", "c", "d", "e"}) == (2, 0.667)
    assert ev.overlap(set(), {"x"}) == (0, 0.0)


def test_compare_flag_prints_the_overlap_of_two_pools(tmp_path, monkeypatch, capsys):
    cache, pdir, _, pool = build(tmp_path, monkeypatch)
    other = tmp_path / "pool2"
    other.mkdir()
    for f in ev.POOL_FILES:
        (other / f).write_text((pdir / f).read_text())
    a = args(cache, pdir, tmp_path / "o.json")
    a.compare_pool = other
    ev._main_pool(a)
    out = capsys.readouterr().out
    assert "Two digs of the same holdout" in out and "candidate songs in both" in out and "default top 25 in both" in out
    assert "(100% of the smaller set)" in out                       # identical pools overlap fully


def test_a_full_pool_reports_only_the_product_numbers(tmp_path, monkeypatch):
    cache, pdir, lib, pool = build(tmp_path, monkeypatch)
    prov = json.loads((pdir / "pool_provenance.json").read_text())
    prov |= {"holdout_rule": "none", "holdout_chosen": 0, "holdout_ids_digest": ev.ids_digest(set())}
    (pdir / "pool_provenance.json").write_text(json.dumps(prov))
    rep = ev.run_pool(cache, pdir, reps=10)
    assert rep["recall"] is None and rep["ranking"] is None and rep["product_top25"]["picks"] == 25
    text = ev.render_pool(rep)
    assert "FULL pool" in text and "median release year" in text
    assert set(ev.compare_pools(rep, rep)) == {"top25 median year", "top25 share <2020"}
