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
    (Both ARE measurable on a frozen time-split pool: see "Frozen time-split pool" below, `--pool-dir`.)
  * One user, a few dozen positives: the direction of a result is meaningful, its exact size less so. Every AUC
    comes with a bootstrap 95% interval.

Frozen time-split pool (`--pool-dir`, built by tools/snapshot_pool.py; finding #15)
    python tools/snapshot_pool.py --out POOL            # digs once, as if the holdout songs had never been played
    python tools/evaluate.py --pool-dir POOL            # prints the pool report, writes tools/evaluation_pool_baseline.json
    python tools/evaluate.py --pool-dir POOL --check-pool                 # exit 1 if that baseline entry would change
    python tools/evaluate.py --pool-dir POOL --compare-pool OTHER_POOL    # how far two digs of one holdout differ

  Without --pool-dir nothing above changes (same code path, same baseline file). With it, no network and no
  K-means: the pool, the artist genres and the reference fingerprint are read from the frozen folder, the library
  from --cache. Three groups of numbers, and what each can and cannot show:

  (a) Pool recall. Of the holdout songs (matched to pool candidates by ISRC, then by normalised title + lead
      artist), how many the pool contains, split into measured (the harness can score them) and unmeasured (found
      but never given traits, so invisible to the recommender); and what share of the holdout ARTISTS appear in
      the pool. It CAN show how much of what the owner went on to pick the dig could reach from older taste. It
      CANNOT show that the missing songs were findable: a song the owner picked may simply not be on Deezer, not
      be linked to any seed, or sit outside a list of 3 top songs per artist. It is also one random draw (radio is
      random); two digs of the same holdout differ (see --compare-pool).
  (b) Ranking among the pool's measured candidates. Positives are pool candidates that ARE holdout songs;
      negatives are the other measured candidates (songs nobody has said the owner likes or dislikes). AUC with a
      bootstrap 95% interval for sound, scene, CONNECTION and the shipped 50/25/25 total, and hit@25 against what
      chance would give. The connection part is evaluable here because the links were built from reference-only
      seeds. CANNOT show: that a high score means "will be liked" (positives are songs the owner picked, negatives
      are unknowns, some of which they might love); the numbers are conditional on a candidate having been chosen
      for measuring (the dig measures the best ~120 per bucket by a sound + connection pre-score, so the measured
      set is already filtered by two of the three parts, which flatters them and makes the comparison of parts
      with each other unfair); and the positives are few, so the intervals are wide. Songs by artists the
      reference already plays ("known" mode) carry a strong own-artist link, which lifts the connection AUC
      almost by construction; the `new_only` rows (candidates by artists new to the reference) are the fairer
      read of discovery.
  (c) Product-side numbers of the pool: the real rank() with the dashboard's defaults (25 picks, new artists,
      close): median release year, share released before 2020, distinct artists, and how many of the 25 are
      holdout songs. It shows what the pool lets the product put on screen; it says nothing about taste.
"""
import argparse
import hashlib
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


# ─── frozen time-split pool (see the module docstring) ───

POOL_OUT = Path(__file__).resolve().parent / "evaluation_pool_baseline.json"
NO_HOLDOUT = "none"                  # a "full" dig: the whole library as it is, nothing held out (product numbers only)
POOL_FILES = ("candidates.json", "artist_genres.json", "reference_profile.json", "clips.json", "pool_provenance.json")


class PoolMismatch(Exception):
    """The frozen pool was dug for a different holdout than the library now defines."""


def _norm(s):
    """Same as enrich_audio.norm (the dig's own title normaliser); copied so the harness needs no audio libraries.
    tests/test_pool_evaluate.py checks the two agree."""
    import re
    s = s.lower()
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", s)
    s = re.sub(r" - .*$", "", s)
    s = re.sub(r"\b(feat|ft|with)\b.*$", "", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _akey(name):
    import re
    return re.sub(r"[^a-z0-9]", "", name.lower())          # artist_genres.key


def ids_digest(ids):
    """Short fingerprint of a set of library song ids (how a pool remembers which holdout it was dug for)."""
    return hashlib.sha256("\n".join(sorted(ids)).encode()).hexdigest()[:16]


def load_pool(pool_dir):
    missing = [f for f in POOL_FILES if not (pool_dir / f).exists()]
    if missing:
        raise FileNotFoundError(f"{pool_dir} is not a frozen pool (missing {missing}); build one with tools/snapshot_pool.py")
    return {"candidates": json.loads((pool_dir / "candidates.json").read_text()),
            "artist_genres": json.loads((pool_dir / "artist_genres.json").read_text()),
            "profile": json.loads((pool_dir / "reference_profile.json").read_text()),
            "clips": set(json.loads((pool_dir / "clips.json").read_text())),
            "provenance": json.loads((pool_dir / "pool_provenance.json").read_text())}


def _isrcs(cache):
    """library song id -> ISRC (features.json first, then isrc.json), read-only."""
    out = {}
    for name in ("isrc.json", "features.json"):
        p = cache / name
        if p.exists():
            for i, v in json.loads(p.read_text()).items():
                code = v if isinstance(v, str) else (v or {}).get("isrc")
                if code:
                    out[i] = code
    return out


def match_holdout(hold, cands, hold_isrc):
    """{candidate id: (holdout id, 'isrc' | 'name')}. ISRC first, then normalised title + lead artist."""
    by_isrc = {code: i for i, code in hold_isrc.items() if i in hold}
    by_name = {(_norm(t["name"]), _akey(t["artists"][0])): i for i, t in hold.items()}
    out = {}
    for cid, c in cands.items():
        if c.get("isrc") and c["isrc"] in by_isrc:
            out[cid] = (by_isrc[c["isrc"]], "isrc")
        elif (_norm(c.get("title", "")), _akey(c.get("artist", ""))) in by_name:
            out[cid] = (by_name[(_norm(c["title"]), _akey(c["artist"]))], "name")
    return out


def recall_numbers(ref, hold, cands, matched):
    got = {}
    for cid, (hid, how) in matched.items():
        got.setdefault(hid, []).append((cid, how))
    measured = {h for h, v in got.items() if any(cands[c].get("measured") and cands[c].get("features") for c, _ in v)}
    by_how = {"isrc": sum(any(h == "isrc" for _, h in v) for v in got.values()),
              "name": sum(all(h == "name" for _, h in v) for v in got.values())}
    cell = {}
    for v in got.values():
        c = cands[v[0][0]]
        k = f"{c.get('mode')}/hop{c.get('hop')}"
        cell[k] = cell.get(k, 0) + 1
    ref_artists = {_akey(a) for t in ref.values() for a in t["artists"]}
    pool_artists = {_akey(a) for c in cands.values() for a in (c.get("artists") or [c.get("artist", "")])}
    hold_artists = {_akey(t["artists"][0]) for t in hold.values()}
    new_artists = hold_artists - ref_artists
    n = len(hold)
    return {"holdout_songs": n, "in_pool": len(got), "in_pool_share": round(len(got) / n, 4) if n else None,
            "in_pool_measured": len(measured), "in_pool_unmeasured": len(got) - len(measured),
            "matched_by_isrc": by_how["isrc"], "matched_by_name_only": by_how["name"], "by_mode_hop": dict(sorted(cell.items())),
            "holdout_artists": len(hold_artists), "holdout_artists_in_pool": len(hold_artists & pool_artists),
            "holdout_artists_new_to_reference": len(new_artists),
            "holdout_artists_new_in_pool": len(new_artists & pool_artists)}


def _auc_row(pos, neg, reps):
    a, lo, hi = bootstrap_auc(pos, neg, reps)
    return {"auc": a, "ci95": [lo, hi], "n_pos": len(pos), "n_neg": len(neg)}


def ranking_numbers(scored, matched, reps):
    """AUC (sound, scene, connection, shipped total) and hit@25 among the pool's measured candidates."""
    from recommend import WEIGHTS, total
    subsets = {"all_modes": lambda c: True, "new_only": lambda c: c.get("mode") == "new"}
    out = {}
    for name, keep in subsets.items():
        rows = [c for c in scored if c.get("measured") and c["parts"]["sound"] is not None and keep(c)]
        res = {}
        for part in ("sound", "scene", "connection", "total"):
            val = (lambda c: total(c["parts"], WEIGHTS)) if part == "total" else (lambda c, p=part: c["parts"][p])
            pairs = [(val(c), c["id"] in matched) for c in rows if val(c) is not None]
            pos, neg = [v for v, m in pairs if m], [v for v, m in pairs if not m]
            res[f"auc_{part}"] = _auc_row(pos, neg, reps)
            if part == "total":
                res["hit_at_25"] = hit_at_k(pos, neg)
        out[name] = res
    return out


def product_numbers(scored, profile, matched, detail=None):
    from recommend import rank
    top = rank(scored, profile, n=K)
    if detail is not None:
        detail["top25_isrc"] = {c["isrc"] for c in top}
    years = [int(c["release_date"][:4]) for c in top if c.get("release_date")]
    return {"picks": len(top), "distinct_artists": len({c["artist"] for c in top}),
            "median_release_year": float(np.median(years)) if years else None,
            "share_before_2020": round(sum(y < 2020 for y in years) / len(years), 4) if years else None,
            "holdout_songs_among_picks": sum(c["id"] in matched for c in top)}


def _clip_view(cache, clips):
    """A scratch folder holding empty `<id>.mp3` marker files for every library clip in the real cache and every
    candidate clip in the pool: taste_profile.correct_estimate chooses the Deezer or iTunes calibration by whether
    that file exists, so scoring needs the same answer the dig had (no audio is read)."""
    import tempfile
    view = Path(tempfile.mkdtemp(prefix="eval-clips-"))
    (view / "previews").mkdir()
    if (cache / "previews").is_dir():
        for p in (cache / "previews").glob("*.mp3"):
            (view / "previews" / p.name).touch()
    for cid in clips:
        (view / "previews" / f"{cid}.mp3").touch()
    return view


def run_pool(cache, pool_dir, reps=1000, detail=None):
    """The pool report (numbers only) for one frozen pool, against the library in `cache` (read only).
    `detail`, if a dict, receives the song-level sets that --compare-pool needs (never written to a baseline)."""
    import shutil
    sys.path.insert(0, str(ROOT))
    import recommend
    import taste_profile
    pool = load_pool(pool_dir)
    prov = pool["provenance"]
    rule_name = prov["holdout_rule"]
    enriched = json.loads((cache / "enriched.json").read_text())
    chosen = set() if rule_name == NO_HOLDOUT else chosen_ids(enriched, HOLDOUTS[rule_name])
    if ids_digest(chosen) != prov["holdout_ids_digest"]:
        raise PoolMismatch(f"the pool was dug for a different {rule_name} holdout than {cache} defines now "
                           f"({prov['holdout_chosen']} songs then, {len(chosen)} now): dig it again")
    ref, hold = (enriched, {}) if rule_name == NO_HOLDOUT else split(enriched, HOLDOUTS[rule_name])
    cands = pool["candidates"]
    matched = match_holdout(hold, cands, _isrcs(cache)) if hold else {}
    calibration = json.loads((cache / "calibration_model.json").read_text()) if (cache / "calibration_model.json").exists() else {}
    view = _clip_view(cache, pool["clips"])
    old = taste_profile.CACHE
    taste_profile.CACHE = view
    try:
        scored = recommend.score_all(cands, profile=pool["profile"], artist_genres=pool["artist_genres"], calibration=calibration)
    finally:
        taste_profile.CACHE = old
        shutil.rmtree(view, ignore_errors=True)
    report = {"holdout": rule_name, "bootstrap_reps": reps, "k": K,
              "pool": {k: prov.get(k) for k in ("gen_version", "scoring_version", "git_head", "dig_date", "clean",
                                                "n_candidates", "n_measured", "holdout_chosen", "reference_songs")},
              "recall": recall_numbers(ref, hold, cands, matched) if hold else None,
              "ranking": ranking_numbers(scored, matched, reps) if hold else None,
              "product_top25": product_numbers(scored, pool["profile"], matched, detail)}
    if detail is not None:
        detail["isrc"] = {c["isrc"] for c in cands.values() if c.get("isrc")}
        detail["measured_isrc"] = {c["isrc"] for c in cands.values() if c.get("measured") and c.get("isrc")}
    report["pool"]["scoring_version_now"] = recommend.SCORING_VERSION
    return report


def render_pool(rep):
    p, r = rep["pool"], rep["recall"]
    if r is None:                                   # a full dig: nothing was held out, so only the product numbers exist
        t = rep["product_top25"]
        return (f"Frozen FULL pool (no holdout): dug {p['dig_date']} with GEN_VERSION {p['gen_version']}, code {p['git_head']}; "
                f"{p['n_candidates']} candidates, {p['n_measured']} measured.\n"
                f"(c) Default top {t['picks']}: {t['distinct_artists']} artists, median release year {t['median_release_year']}, "
                f"{t['share_before_2020']} released before 2020." + ("" if p["clean"] else "\n!! DEGRADED dig."))
    lines = [f"Frozen pool for holdout '{rep['holdout']}': dug {p['dig_date']} with GEN_VERSION {p['gen_version']}, "
             f"SCORING_VERSION {p['scoring_version']} (now {p['scoring_version_now']}), code {p['git_head']}; "
             f"{p['n_candidates']} candidates, {p['n_measured']} measured; reference {p['reference_songs']} songs."]
    if not p["clean"]:
        lines.append("!! This dig was DEGRADED by a MusicBrainz outage (see pool_provenance.json): do not treat it as clean evidence.")
    if p["gen_version"] is None or p["scoring_version"] is None:
        lines.append("!! The pool has no version stamps.")
    lines += ["", f"(a) Recall: {r['in_pool']}/{r['holdout_songs']} holdout songs are in the pool "
                  f"({r['in_pool_measured']} measured, {r['in_pool_unmeasured']} not); by mode/hop {r['by_mode_hop']}.",
              f"    Holdout artists in the pool: {r['holdout_artists_in_pool']}/{r['holdout_artists']}; "
              f"new to the reference: {r['holdout_artists_new_in_pool']}/{r['holdout_artists_new_to_reference']}.",
              "", "(b) AUC among measured candidates (0.50 = coin flip) [95% CI], hit@25 (chance):"]
    for sub, res in rep["ranking"].items():
        row = []
        for part in ("sound", "scene", "connection", "total"):
            a = res[f"auc_{part}"]
            row.append(f"{part} {_f(a['auc'])} [{_f(a['ci95'][0])},{_f(a['ci95'][1])}]")
        hit = res["hit_at_25"] or {}
        lines.append(f"  {sub:10} n_pos {res['auc_total']['n_pos']:>3} n_neg {res['auc_total']['n_neg']:>4}   " + "  ".join(row)
                     + f"   hit@25 {hit.get('hits', '-')} ({hit.get('expected_by_chance', '-')})")
    t = rep["product_top25"]
    lines += ["", f"(c) Default top {t['picks']}: {t['distinct_artists']} artists, median release year {t['median_release_year']}, "
                 f"{t['share_before_2020']} released before 2020, {t['holdout_songs_among_picks']} are holdout songs."]
    return "\n".join(lines)


def compare_pools(a, b):
    """Plain table of how two digs of one holdout differ on the headline numbers (dig-to-dig noise)."""
    def pick(r):
        rk = r["ranking"]
        if rk is None:
            return {"top25 median year": r["product_top25"]["median_release_year"],
                    "top25 share <2020": r["product_top25"]["share_before_2020"]}
        return {"recall songs in pool": r["recall"]["in_pool"], "recall measured": r["recall"]["in_pool_measured"],
                "holdout artists in pool": r["recall"]["holdout_artists_in_pool"],
                "new artists in pool": r["recall"]["holdout_artists_new_in_pool"],
                "AUC sound (all)": rk["all_modes"]["auc_sound"]["auc"], "AUC scene (all)": rk["all_modes"]["auc_scene"]["auc"],
                "AUC connection (all)": rk["all_modes"]["auc_connection"]["auc"], "AUC total (all)": rk["all_modes"]["auc_total"]["auc"],
                "AUC connection (new only)": rk["new_only"]["auc_connection"]["auc"],
                "AUC total (new only)": rk["new_only"]["auc_total"]["auc"],
                "top25 median year": r["product_top25"]["median_release_year"],
                "top25 share <2020": r["product_top25"]["share_before_2020"],
                "top25 holdout songs": r["product_top25"]["holdout_songs_among_picks"]}
    pa, pb = pick(a), pick(b)
    return {k: {"a": pa[k], "b": pb[k], "abs_diff": None if pa[k] is None or pb[k] is None else round(abs(pa[k] - pb[k]), 4)}
            for k in pa}


def overlap(a, b):
    """How much two sets of songs have in common: (shared, share of the smaller set)."""
    shared = len(a & b)
    return shared, round(shared / max(1, min(len(a), len(b))), 3)


def _main_pool(a):
    detail = {}
    rep = run_pool(a.cache, a.pool_dir, a.reps, detail)
    print(render_pool(rep))
    name = a.pool_name or rep["holdout"]
    saved = json.loads(a.pool_out.read_text()) if a.pool_out.exists() else {}
    if a.compare_pool:
        other_detail = {}
        other = run_pool(a.cache, a.compare_pool, a.reps, other_detail)
        print("\nTwo digs of the same holdout (a = --pool-dir, b = --compare-pool):")
        for k, v in compare_pools(rep, other).items():
            print(f"  {k:28} {v['a']!s:>10} {v['b']!s:>10}   |diff| {v['abs_diff']}")
        for label, key_ in (("candidate songs", "isrc"), ("measured songs", "measured_isrc"), ("default top 25", "top25_isrc")):
            shared, share = overlap(detail[key_], other_detail[key_])
            print(f"  {label + ' in both':28} {shared:>10} ({share:.0%} of the smaller set)")
    if a.check_pool:
        old = saved.get("pools", {}).get(name)
        drift = None if old is None else [k for k in rep if k != "pool" and rep[k] != old.get(k)] + \
            [f"pool.{k}" for k in rep["pool"] if k not in ("git_head", "scoring_version_now") and rep["pool"][k] != old["pool"].get(k)]
        print("\nPool baseline unchanged." if old is not None and not drift else
              f"\nNo saved pool baseline named {name!r}." if old is None else f"\nDiffers from saved pool baseline in: {drift}")
        sys.exit(0 if old is not None and not drift else 1)
    saved.setdefault("pools", {})[name] = rep
    a.pool_out.write_text(json.dumps(saved, indent=1, sort_keys=True) + "\n")
    print(f"\nwrote pool baseline entry {name!r} to {a.pool_out}")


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
    ap.add_argument("--pool-dir", type=Path, help="evaluate a frozen time-split pool (tools/snapshot_pool.py) instead")
    ap.add_argument("--pool-name", help="key of this pool in the pool baseline (default: its holdout rule)")
    ap.add_argument("--pool-out", type=Path, default=POOL_OUT)
    ap.add_argument("--check-pool", action="store_true", help="with --pool-dir: compare with the saved pool baseline entry")
    ap.add_argument("--compare-pool", type=Path, help="with --pool-dir: a second pool of the same holdout, to show dig-to-dig noise")
    a = ap.parse_args()
    if a.pool_dir:
        return _main_pool(a)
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
