"""Offline evaluation of the recommender: does each scoring part rank the user's newer favourites above
songs they never picked?  (Gap analysis P0 #2.)

    python tools/evaluate.py                       # reads cache/, prints the report, writes tools/evaluation_baseline.json
    python tools/evaluate.py --cache /some/cache   # another cache folder (same layout as cache/)
    python tools/evaluate.py --check               # exit 1 if the saved baseline would change (no write)

No network, no database, no writes outside the output file. Runs in well under a minute.

How it works
  Time-split holdout. Library songs that only ever appear in the newest listening lists (this-month top songs,
  recently played) are the "newer favourites": the holdout. A fingerprint is rebuilt from everything else with the
  real taste_profile.build_profile(), so nothing about the holdout leaks into it. Each holdout song is then scored
  by the real recommend.score_all() next to the candidate songs the digger found, and we ask how often a holdout
  song outranks a candidate (AUC: 0.5 = coin flip, 1.0 = always) and how many land in a top 25 (hit@25).
  The positives are songs the user really chose; the negatives are candidates nobody has chosen yet, so AUC
  measures "looks like things the user picked", not "will be liked". It is a floor on usefulness, not a
  satisfaction score.

  Controls. A holdout of random library songs of the same size, repeated, is the "can the scores see taste at
  all" reference: a part that does worse on newer favourites than on random songs is describing old taste.

What it cannot measure (stated, not hidden)
  * The connection part (artist links): holdout songs have no links, and the saved pool was dug with the holdout
    songs as seeds, so the pool is not time-split. Connection is reported as not evaluable.
  * Pool recall is an upper bound for the same reason (see `pool_recall`).
  * One user, a few dozen positives: the direction of a result is meaningful, its exact size less so. Every AUC
    comes with a bootstrap 95% interval.
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
OUT = Path(__file__).resolve().parent / "evaluation_baseline.json"

NEWEST = {"top_short_term", "recent"}
HOLDOUTS = {                                    # name -> rule on a song's set of listening lists
    "newest_lists_only":   lambda s: bool(s) and s <= NEWEST,
    "this_month_top_only": lambda s: s == {"top_short_term"},
    "recently_played_only": lambda s: s == {"recent"},
    "not_long_term":       lambda s: bool(s & NEWEST) and "top_long_term" not in s,
}
MIN_HOLDOUT = 15                                 # below this an AUC is noise; reported but flagged
K = 25
WEIGHTS = {"sound": 0.5, "scene": 0.25}          # the shipped 50/25/25 blend without the connection part


# ─── metrics (pure) ───

def auc(pos, neg):
    """P(a random positive scores above a random negative); ties count half. None if either side is empty."""
    pos, neg = np.asarray(pos, float), np.asarray(neg, float)
    if not len(pos) or not len(neg):
        return None
    from scipy.stats import rankdata
    r = rankdata(np.concatenate([pos, neg]))
    return float((r[:len(pos)].sum() - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)))


def bootstrap_auc(pos, neg, reps=1000, seed=0):
    """(auc, low, high): percentile 95% interval from resampling both sides with replacement."""
    a = auc(pos, neg)
    if a is None:
        return None, None, None
    rng = np.random.default_rng(seed)
    pos, neg = np.asarray(pos, float), np.asarray(neg, float)
    vals = [auc(rng.choice(pos, len(pos)), rng.choice(neg, len(neg))) for _ in range(reps)]
    return a, float(np.percentile(vals, 2.5)), float(np.percentile(vals, 97.5))


def hit_at_k(scores_pos, scores_neg, k=K):
    """How many positives are in the top k of the combined list, and how many a random list would hold."""
    allv = [(s, 1) for s in scores_pos] + [(s, 0) for s in scores_neg]
    if not allv:
        return None
    order = sorted(allv, key=lambda x: -x[0])[:k]
    return {"hits": int(sum(p for _, p in order)), "k": min(k, len(allv)),
            "expected_by_chance": round(min(k, len(allv)) * len(scores_pos) / len(allv), 2)}


# ─── data ───

def load_cache(cache):
    def read(name, default):
        p = cache / name
        return json.loads(p.read_text()) if p.exists() else default
    return {"enriched": read("enriched.json", {}), "candidates": read("candidates.json", {}),
            "artist_genres": read("artist_genres.json", {}), "calibration": read("calibration_model.json", {})}


def _song_key(t):
    return (t["name"].lower().strip(), (t["artists"] or [""])[0].lower().strip())


def usable(t):
    return bool(t.get("features")) and bool((t.get("bass") or {}).get("low_end_share") is not None)


def chosen_ids(enriched, rule):
    """Every library song a holdout rule picks (before `split` drops the unusable ones and twin releases)."""
    return {i for i, t in enriched.items() if rule(set(t["sources"]))}


def split(enriched, rule=None, ids=None):
    """(reference, holdout) as dicts of enriched songs. A holdout song is dropped if another release of the same
    song (same title and lead artist) is in the reference, and every holdout song must have traits and bass."""
    chosen = set(ids) if ids is not None else chosen_ids(enriched, rule)
    hold = {i: t for i, t in enriched.items() if i in chosen}
    ref = {i: t for i, t in enriched.items() if i not in chosen}
    ref_keys = {_song_key(t) for t in ref.values()}
    hold = {i: t for i, t in hold.items() if usable(t) and _song_key(t) not in ref_keys}
    ref = {i: t for i, t in ref.items() if i not in chosen}
    return ref, hold


def as_candidate(i, t):
    """A library song in the shape recommend.score_all() expects (no links: the connection part is not evaluated)."""
    return {"id": i, "title": t["name"], "artist": t["artists"][0], "artists": t["artists"], "features": t["features"],
            "feature_source": t["feature_source"], "bass": t["bass"], "links": [], "mode": "holdout"}


def pool_of(candidates):
    return {i: c for i, c in candidates.items() if usable(c)}


# ─── evaluation ───

def _score(ref, hold, pool, data):
    import taste_profile
    from recommend import score_all
    import contextlib, io
    with contextlib.redirect_stdout(io.StringIO()):
        profile = taste_profile.build_profile(ref, data["artist_genres"], data["calibration"])
    items = {**{i: as_candidate(i, t) for i, t in hold.items()}, **pool}
    scored = score_all(items, profile=profile, artist_genres=data["artist_genres"], calibration=data["calibration"])
    out = {"pos": {"sound": [], "scene": [], "total": []}, "neg": {"sound": [], "scene": [], "total": []}}
    miss = {"pos_scene_none": 0, "neg_scene_none": 0, "neg_scene_inferred": 0}
    for c in scored:
        side = "pos" if c["mode"] == "holdout" else "neg"
        parts = c["parts"]
        if parts["sound"] is not None:
            out[side]["sound"].append(parts["sound"])
        if parts["scene"] is not None:
            out[side]["scene"].append(parts["scene"])
        else:
            miss[f"{side}_scene_none"] += 1
        if side == "neg" and c.get("scene_inferred"):
            miss["neg_scene_inferred"] += 1
        out[side]["total"].append((parts, c))
    return profile, out, miss, scored


def _weighted(parts):
    from recommend import total
    return total({k: parts.get(k) for k in WEIGHTS}, WEIGHTS)


def evaluate_holdout(name, ref, hold, pool, data, reps=1000):
    profile, out, miss, scored = _score(ref, hold, pool, data)
    res = {"holdout": name, "reference_songs": len(ref), "holdout_songs": len(hold), "pool_songs": len(pool),
           "small_sample": len(hold) < MIN_HOLDOUT, "worlds": len(profile["clusters"]), "scene_missing": miss}
    for part in ("sound", "scene"):
        a, lo, hi = bootstrap_auc(out["pos"][part], out["neg"][part], reps)
        res[f"auc_{part}"] = {"auc": a, "ci95": [lo, hi], "n_pos": len(out["pos"][part]), "n_neg": len(out["neg"][part])}
    pos_t = [_weighted(p) for p, _ in out["pos"]["total"]]
    neg_t = [_weighted(p) for p, _ in out["neg"]["total"]]
    a, lo, hi = bootstrap_auc(pos_t, neg_t, reps)
    res["auc_blend_sound_scene"] = {"auc": a, "ci95": [lo, hi], "n_pos": len(pos_t), "n_neg": len(neg_t)}
    res["hit_at_25"] = {"blend": hit_at_k(pos_t, neg_t),
                        "sound_only": hit_at_k(out["pos"]["sound"], out["neg"]["sound"]),
                        "scene_only": hit_at_k(out["pos"]["scene"], out["neg"]["scene"])}
    # What the blend would put in front of the user from the pool alone: how varied and how old.
    ranked = sorted(((_weighted(p), c) for p, c in out["neg"]["total"]), key=lambda x: -x[0])[:K]
    years = [int(c["release_date"][:4]) for _, c in ranked if c.get("release_date")]
    res["top25_from_pool"] = {"distinct_artists": len({c["artist"] for _, c in ranked}),
                              "median_release_year": float(np.median(years)) if years else None,
                              "share_before_2020": round(sum(y < 2020 for y in years) / len(years), 2) if years else None}
    return res


def pool_recall(ref, hold, candidates):
    """Share of holdout songs whose lead artist is NOT in the reference but is in the candidate pool.
    UPPER BOUND: the saved pool was dug using the whole library (holdout songs included) as seeds."""
    ref_artists = {a for t in ref.values() for a in t["artists"]}
    pool_artists = {a for c in candidates.values() for a in c.get("artists", [c["artist"]])}
    new = [t for t in hold.values() if t["artists"][0] not in ref_artists]
    return {"holdout_songs_by_new_artists": len(new),
            "in_pool": sum(t["artists"][0] in pool_artists for t in new),
            "caveat": "upper bound: the pool was dug with the holdout songs as seeds"}


def random_control(enriched, size, pool, data, repeats=8, seed=0, reps=200):
    rng = np.random.default_rng(seed)
    eligible = [i for i, t in enriched.items() if usable(t)]
    aucs = {"sound": [], "scene": []}
    for _ in range(repeats):
        ids = set(rng.choice(eligible, size=min(size, len(eligible)), replace=False).tolist())
        ref, hold = split(enriched, ids=ids)
        _, out, _, _ = _score(ref, hold, pool, data)
        for part in aucs:
            a = auc(out["pos"][part], out["neg"][part])
            if a is not None:
                aucs[part].append(a)
    return {"repeats": repeats, "holdout_size_each": size,
            **{f"auc_{p}_mean": float(np.mean(v)) if v else None for p, v in aucs.items()},
            **{f"auc_{p}_sd": float(np.std(v)) if v else None for p, v in aucs.items()}}


def run(cache, n_init=20, reps=1000, repeats=8):
    os.environ["FREQUENCY_CACHE"] = str(cache)
    os.environ.setdefault("FREQUENCY_N_INIT", str(n_init))      # fewer K-means restarts: same worlds, much faster
    sys.path.insert(0, str(ROOT))
    data = load_cache(cache)
    enriched = data["enriched"]
    pool = pool_of(data["candidates"])
    report = {"n_library_songs": len(enriched), "n_library_usable": sum(usable(t) for t in enriched.values()),
              "n_candidates": len(data["candidates"]), "n_pool_measured": len(pool), "k": K,
              "weights_blend": WEIGHTS, "kmeans_restarts": int(os.environ["FREQUENCY_N_INIT"]),
              "bootstrap_reps": reps, "holdouts": [], "connection": "not evaluable (see module docstring)"}
    biggest = 0
    for name, rule in HOLDOUTS.items():
        ref, hold = split(enriched, rule)
        biggest = max(biggest, len(hold))
        res = evaluate_holdout(name, ref, hold, pool, data, reps)
        res["pool_recall"] = pool_recall(ref, hold, data["candidates"])
        report["holdouts"].append(res)
    report["random_control"] = random_control(enriched, report["holdouts"][0]["holdout_songs"] or 40, pool, data, repeats)
    try:
        report["git_head"] = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                                            text=True, timeout=10).stdout.strip() or None
    except Exception:                       # noqa: BLE001 - provenance is optional
        report["git_head"] = None
    return report


def _f(x):
    return "  n/a " if x is None else f"{x:.2f}"


def render(rep):
    lines = [f"Library {rep['n_library_songs']} songs ({rep['n_library_usable']} with traits+bass); candidate pool "
             f"{rep['n_candidates']} ({rep['n_pool_measured']} fully measured).  AUC: 0.50 = coin flip.", ""]
    lines.append(f"{'holdout':24}{'n':>4}  {'sound AUC [95% CI]':24}{'scene AUC [95% CI]':24}{'blend':>6}  hit@25 (chance)")
    for h in rep["holdouts"]:
        s, c = h["auc_sound"], h["auc_scene"]
        hit = h["hit_at_25"]["blend"] or {}
        flag = "  (small sample)" if h["small_sample"] else ""
        lines.append(f"{h['holdout']:24}{h['holdout_songs']:>4}  "
                     f"{_f(s['auc'])} [{_f(s['ci95'][0])},{_f(s['ci95'][1])}]   "
                     f"{_f(c['auc'])} [{_f(c['ci95'][0])},{_f(c['ci95'][1])}]   {_f(h['auc_blend_sound_scene']['auc'])}  "
                     f"{hit.get('hits', '-')} ({hit.get('expected_by_chance', '-')}){flag}")
    r = rep["random_control"]
    lines += ["", f"Control, {r['repeats']} random library holdouts of {r['holdout_size_each']} songs: "
              f"sound {_f(r['auc_sound_mean'])} ± {_f(r['auc_sound_sd'])}, scene {_f(r['auc_scene_mean'])} ± {_f(r['auc_scene_sd'])}"]
    h0 = rep["holdouts"][0]
    t = h0["top25_from_pool"]
    lines.append(f"Top 25 the blend would pick from the pool ({h0['holdout']}): {t['distinct_artists']} artists, "
                 f"median release year {t['median_release_year']}, {t['share_before_2020']} released before 2020")
    pr = h0["pool_recall"]
    lines.append(f"Pool recall (upper bound): {pr['in_pool']}/{pr['holdout_songs_by_new_artists']} holdout songs by artists "
                 f"new to the reference are in the pool")
    lines.append(f"Scene unknown: {h0['scene_missing']}")
    lines.append(f"Connection: {rep['connection']}")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cache", type=Path, default=ROOT / "cache")
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--n-init", type=int, default=20)
    ap.add_argument("--reps", type=int, default=1000)
    ap.add_argument("--check", action="store_true", help="compare with the saved baseline instead of writing it")
    a = ap.parse_args()
    rep = run(a.cache, a.n_init, a.reps)
    print(render(rep))
    text = json.dumps(rep, indent=1, sort_keys=True) + "\n"
    if a.check:
        saved = json.loads(a.out.read_text()) if a.out.exists() else {}
        drift = [k for k in rep if k != "git_head" and rep[k] != saved.get(k)]
        print("\nBaseline unchanged." if not drift else f"\nDiffers from saved baseline in: {drift}")
        sys.exit(1 if drift else 0)
    a.out.write_text(text)
    print(f"\nwrote {a.out.relative_to(ROOT) if a.out.is_relative_to(ROOT) else a.out}")


if __name__ == "__main__":
    main()
