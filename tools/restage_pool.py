"""Re-run stage 2 of a dig (which candidates to measure, and measuring them) on a SAVED candidate list, under a
chosen budget rule (candidates.choose variants), so budgets can be compared on the same gathered pool (paired).

    python tools/restage_pool.py --pool-dir POOL --variant v1_prior --out OUT [--plan-only]

Why. Two digs of the same code share only about 75% of their candidates, so comparing budgets across digs drowns in
dig-to-dig noise. The gather step (Deezer related artists, radio, MusicBrainz relations) is the random part; stage 2
is deterministic given the candidate list. A frozen pool (tools/snapshot_pool.py) keeps the whole list, so stage 2 can
be replayed on it without asking any provider to gather again.

What it does
  1. Takes the frozen pool's candidates and undoes stage 2's own marks: `measured`, `bass`, clip estimates and Spotify
     fields are removed (a clip-estimated song goes back to "no official values"). Songs the baseline measured keep
     their bass / estimate in work/song_measurements.json, which stage 2 itself reuses ("never re-measure a song").
     That is the ONLY reuse: a song measured under the baseline is not measured again under the variant; songs the
     variant newly chooses are measured for real (Deezer preview, bass, ReccoBeats analysis when no official values,
     MusicBrainz genres for new artists). Official ReccoBeats values are kept as saved (they were fetched in the
     gather step), so no gather request is repeated and no Spotify request is ever made.
  2. Runs candidates.stage2() with the variant, with the recency window anchored to the pool's own dig date.
  3. Asks MusicBrainz again for missing genres (as snapshot_pool does) and freezes the result as a new pool folder
     the harness can evaluate (`evaluate.py --pool-dir`), with provenance: variant, requests, analyses sent and
     reused, awake time.
`--plan-only` makes no request at all: it prints which songs the variant WOULD measure and how many analyses that
needs, which is also how the baseline rule is checked against the saved pool (it must choose what the pool measured).
"""
import argparse
import contextlib
import io
import json
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import evaluate as ev  # noqa: E402
import snapshot_pool as sp  # noqa: E402

VARIANTS = ("baseline", "v1_prior", "v2_reserved", "v3_bigger")
GENERATED = ("measured", "bass", "spotify_url", "spotify_id", "spotify_exact")


def reset_measurements(cands):
    """(candidates before stage 2 measured anything, {id: {"bass", "est"}} of what the pool had measured).
    Official values stay; a song whose values were estimated from its clip goes back to no_data."""
    out, store = {}, {}
    for cid, c in cands.items():
        c = dict(c)
        est = c.get("feature_source") == "estimated_from_preview"
        if c.get("measured") and (c.get("bass") or est):
            store[cid] = {"bass": c.get("bass"), "est": c.get("features") if est else None}
        for k in GENERATED:
            c.pop(k, None)
        if est:
            c["features"], c["feature_source"] = None, "no_data"
        out[cid] = c
    return out, store


def needs_analysis(c):
    """A chosen song stage 2 would have to send to ReccoBeats: no official values, but a clip to analyse."""
    return c.get("feature_source") != "official" and bool(c.get("has_preview"))


def plan(pool, variant, calibration=None, today=None):
    """Offline: the ids `variant` would measure on this pool, with no request to anyone. Needs the harness's
    FREQUENCY_CACHE-free scoring path (artist genres and calibration passed in, nothing read from a cache)."""
    import candidates
    import recommend
    cands, _ = reset_measurements(pool["candidates"])
    with contextlib.redirect_stdout(io.StringIO()):
        scored = {c["id"]: c for c in recommend.score_all(cands, profile=pool["profile"], artist_genres={},
                                                          calibration=calibration or {})}
        chosen = candidates.choose(cands, scored, variant, today or pool["provenance"].get("dig_date"))
    return [c["id"] for c in chosen], cands


def summarise(pool, chosen_ids, cands, matched):
    """What a choice means for the holdout: how many holdout songs in the pool it measures, and what it costs."""
    ids = set(chosen_ids)
    chosen = [cands[i] for i in chosen_ids]
    return {"chosen": len(ids), "holdout_in_pool": len({h for h, _ in matched.values()}),
            "holdout_chosen": len({h for cid, (h, _) in matched.items() if cid in ids}),
            "analyses_needed": sum(needs_analysis(c) for c in chosen),
            "new_songs_vs_pool": len(ids - {i for i, c in pool["candidates"].items() if c.get("measured")})}


def restage(pool_dir, variant, out, work, real_cache, tries=3, pause_s=90):
    """Run stage 2 for real (provider requests for newly chosen songs only) and freeze the result."""
    import artist_genres
    import candidates
    import net
    import spotify_auth

    def refuse(*a, **k):
        raise RuntimeError("restage_pool never calls Spotify")
    spotify_auth.client = refuse
    spotify_auth.call = refuse
    pool = ev.load_pool(pool_dir)
    prov = pool["provenance"]
    cands, store = reset_measurements(pool["candidates"])
    work.mkdir(parents=True, exist_ok=True)
    (work / "previews").mkdir(exist_ok=True)
    for name, obj in (("candidates.json", cands), ("profile.json", pool["profile"]), ("artist_genres.json", pool["artist_genres"]),
                      ("artist_mbids.json", {}), ("song_measurements.json", store)):
        (work / name).write_text(json.dumps(obj))
    if (real_cache / "calibration_model.json").exists():
        shutil.copyfile(real_cache / "calibration_model.json", work / "calibration_model.json")
    candidates.BUDGET_VARIANT = variant
    t0, a0 = time.time(), sp.awake_clock()
    candidates.stage2(cands, pool["profile"], today=prov.get("dig_date"))
    phases = [{**sp._delta(sp._flat(net.metrics()), sp._flat({"services": {}, "caches": {}, "degraded": {}})),
               "awake_s": round(sp.awake_clock() - a0, 1), "wall_s": round(time.time() - t0, 1)}]
    d = sp.degradation(work)
    for _ in range(1, tries):
        if d["lost"] == 0:
            break
        print(f"[restage] MusicBrainz left {d['lost']}/{d['artists']} artists without genres; waiting {pause_s} s")
        time.sleep(pause_s)
        artist_genres.reset_run_state()
        before = sp._flat(net.metrics())
        t1, a1 = time.time(), sp.awake_clock()
        sp.top_up_genres(work)
        phases.append({**sp._delta(sp._flat(net.metrics()), before), "awake_s": round(sp.awake_clock() - a1, 1),
                       "wall_s": round(time.time() - t1, 1)})
        d = sp.degradation(work)
    final = json.loads((work / "candidates.json").read_text())
    clips = sorted(set(pool["clips"]) | {p.stem for p in (work / "previews").glob("dz*.mp3") if p.stat().st_size > 0})
    measured = [c for c in final.values() if c.get("measured")]
    analyses_sent = sum(ph["requests"].get("reccobeats_upload", 0) for ph in phases)
    requests = {}
    for ph in phases:
        for k, v in ph["requests"].items():
            requests[k] = requests.get(k, 0) + v
    reused = sum(1 for c in measured if c["id"] in store)
    meta = json.loads((work / "candidates_meta.json").read_text())
    new = {**prov, "restaged_from": str(pool_dir.name), "budget_variant": variant, "gen_version": meta.get("gen_version"),
           "git_head": meta.get("git_head"), "n_candidates": len(final), "n_measured": len(measured),
           "n_measured_artists": d["artists"], "clean": d["ratio"] <= sp.MAX_DEGRADED, "frozen_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "degraded": {"measured_artists_without_genres": d["lost"], "ratio": {"genres": round(d["ratio"], 4)},
                        "threshold": sp.MAX_DEGRADED},
           "restage": {"requests": dict(sorted(requests.items())), "requests_total": sum(requests.values()),
                       "analyses_sent": analyses_sent, "songs_reused_from_pool": reused,
                       "songs_measured_new": len(measured) - reused,
                       "analyses_needed_by_choice": sum(needs_analysis(c) for c in measured),
                       "awake_s": round(sum(ph["awake_s"] for ph in phases), 1), "runs": len(phases)}}
    tmp = out.with_name(out.name + ".partial")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    for name in ("candidates.json", "candidates_meta.json", "artist_genres.json"):
        shutil.copyfile(work / name, tmp / name)
    (tmp / "reference_profile.json").write_text(json.dumps(pool["profile"]))
    (tmp / "clips.json").write_text(json.dumps(clips))
    (tmp / "pool_provenance.json").write_text(json.dumps(new, indent=1, sort_keys=True) + "\n")
    shutil.rmtree(out, ignore_errors=True)
    tmp.rename(out)
    return new


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--pool-dir", type=Path, required=True)
    ap.add_argument("--variant", choices=VARIANTS, required=True)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--work", type=Path)
    ap.add_argument("--real-cache", type=Path, default=Path(os.environ.get("STAGE2_REAL_CACHE") or ROOT / "cache"))
    ap.add_argument("--plan-only", action="store_true", help="no request: print what the variant would measure")
    ap.add_argument("--keep-work", action="store_true")
    a = ap.parse_args()
    if a.plan_only:
        pool = ev.load_pool(a.pool_dir)
        cal = json.loads((a.real_cache / "calibration_model.json").read_text()) if (a.real_cache / "calibration_model.json").exists() else {}
        ids, cands = plan(pool, a.variant, cal)
        print(json.dumps(summarise(pool, ids, cands, {}), sort_keys=True))
        return
    if not a.out:
        sys.exit("--out is required (unless --plan-only)")
    out = a.out.resolve()
    work = (a.work or out.with_name(out.name + ".work")).resolve()
    real = a.real_cache.resolve()
    if any(p == real or real in p.parents for p in (work, out)):
        sys.exit("refusing: --out/--work must not be inside the real cache")
    if work.exists():
        sys.exit(f"{work} exists; remove it or pass another --work")
    os.environ["FREQUENCY_CACHE"] = str(work)                 # before any project module is imported
    new = restage(a.pool_dir.resolve(), a.variant, out, work, real)
    if not a.keep_work:
        shutil.rmtree(work, ignore_errors=True)
    r = new["restage"]
    print(f"[restage] {a.variant}: {new['n_measured']} measured ({r['songs_reused_from_pool']} reused from the pool, "
          f"{r['songs_measured_new']} new); {r['analyses_sent']} analyses sent; {r['requests_total']} requests {r['requests']}; "
          f"{r['awake_s'] / 60:.1f} min awake; clean={new['clean']}")


if __name__ == "__main__":
    main()
