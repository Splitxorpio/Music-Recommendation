"""Build a frozen, TIME-SPLIT candidate pool for the offline harness (finding #15).

    python tools/snapshot_pool.py --out /somewhere/private/newest_lists_only
    python tools/snapshot_pool.py --holdout not_long_term --out /somewhere/private/not_long_term
    python tools/evaluate.py --pool-dir /somewhere/private/newest_lists_only

Why. The saved cache/candidates.json was dug with the owner's NEWEST favourites as seeds, so it cannot say how
often a recommender would have found those favourites (pool recall), its connection links point at songs the
owner already chose, and a re-dig changes the pool at random (Deezer artist radio) so no change to the pool can
be judged against a moving target. This tool digs ONE pool as if the holdout songs had never been listened to,
then freezes it, so the harness can reuse it as often as it likes with no network.

What it does (all on a scratch copy; the real cache is only read)
  1. Copies the facts about artists and songs the dig reads (artist genres, MusicBrainz ids and relationships,
     calibration, earlier clip measurements) into a scratch cache folder. NOT copied: previews/, img/, Spotify
     tokens and cooldowns, and every Deezer / ReccoBeats-suggestion answer (so each dig asks the providers again
     and is a real, independent dig, not a replay of one cached radio draw).
  2. Removes the holdout songs from every library input the dig reads (enriched, tracks, features, isrc), so
     they can neither be seeds nor be excluded as "already yours".
  3. Rebuilds the fingerprint from the reference songs only, with the real taste_profile.build_profile().
  4. Runs the real dig, candidates.main(): gather (Deezer, MusicBrainz relations, ReccoBeats suggestions) and
     stage 2 (official values, genres, clips, bass). Live Deezer, ReccoBeats, MusicBrainz; Spotify is blocked.
  5. Freezes candidates.json, its stamp, the artist genres, the reference fingerprint, which candidates have a
     Deezer clip, and pool_provenance.json (rule, versions, git head, date, seeds, request counts, awake time,
     MusicBrainz degraded counts) into --out. It refuses to freeze a dig that lost more than 5% of its artists'
     genres (or connections) to a MusicBrainz outage unless --allow-degraded is given; then the provenance says
     `clean: false` and the harness prints a warning.

What it cannot do. One dig is one random draw (radio is random; `top` lists change daily); run the tool twice
with different --out folders to see how much two digs differ. Artist facts (genres, MusicBrainz ids) are carried
over from the real cache, because they describe artists, not the owner's listening; that also means fewer
MusicBrainz requests than a cold dig. Song measurements (bass, clip estimates) are carried over for songs both
digs contain, since a measurement of the same clip does not change.
"""
import argparse
import hashlib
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

COPIED = ("artist_genres.json", "artist_mbids.json", "artist_unknown.json", "isrc_tried.json",
          "mb_genre_vocabulary.json", "mb_relations.json", "calibration_model.json", "song_measurements.json")
SUPPORTED = ("newest_lists_only", "not_long_term")
MAX_DEGRADED = 0.05
FROZEN = ("candidates.json", "candidates_meta.json", "artist_genres.json", "pool_provenance.json",
          "reference_profile.json", "clips.json")


def awake_clock():
    """Seconds of awake time (macOS CLOCK_UPTIME_RAW stops while the Mac sleeps)."""
    return time.clock_gettime(time.CLOCK_UPTIME_RAW) if hasattr(time, "CLOCK_UPTIME_RAW") else time.monotonic()


def ids_digest(ids):
    return hashlib.sha256("\n".join(sorted(ids)).encode()).hexdigest()[:16]


def _read(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def prepare(real, work, rule_name):
    """Build the scratch cache `work` from the real cache `real` (read only). Returns the holdout facts.
    The caller must already have pointed FREQUENCY_CACHE (hence taste_profile.CACHE) at `work`."""
    import taste_profile
    work.mkdir(parents=True, exist_ok=True)
    enriched = _read(real / "enriched.json", {})
    chosen = ev.chosen_ids(enriched, ev.HOLDOUTS[rule_name])
    ref = {i: t for i, t in enriched.items() if i not in chosen}
    for name in COPIED:
        if (real / name).exists():
            shutil.copyfile(real / name, work / name)
    for name in ("tracks.json", "features.json", "isrc.json"):         # every library input the dig reads
        src = _read(real / name, {})
        (work / name).write_text(json.dumps({i: v for i, v in src.items() if i not in chosen}, indent=1))
    (work / "enriched.json").write_text(json.dumps(ref, indent=1))
    # taste_profile.correct_estimate picks the Deezer or iTunes calibration by whether previews/<id>.mp3 exists,
    # so reference songs that have a clip in the real cache get an empty marker file of the same name (the dig
    # itself never reads library clips).
    (work / "previews").mkdir(exist_ok=True)
    if (real / "previews").is_dir():
        for p in (real / "previews").glob("*.mp3"):
            if p.stem in ref:
                (work / "previews" / p.name).touch()
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        profile = taste_profile.build_profile(ref, _read(work / "artist_genres.json", {}))
    (work / "profile.json").write_text(json.dumps(profile, indent=1))
    return {"rule": rule_name, "chosen_ids": sorted(chosen), "reference_songs": len(ref),
            "worlds": len(profile["clusters"])}


def _sum_requests(metrics):
    return {k: v["requests"] for k, v in sorted(metrics["services"].items())}


def dig(work):
    """The real dig. Returns (net metrics, awake seconds). Spotify is made unreachable first."""
    import net
    import spotify_auth

    def refuse(*a, **k):
        raise RuntimeError("snapshot_pool never calls Spotify")
    spotify_auth.client = refuse
    spotify_auth.call = refuse
    import candidates
    t0 = time.time()
    a0 = awake_clock()
    candidates.main()
    return net.metrics(), awake_clock() - a0, time.time() - t0


def freeze(work, out, prep, metrics, awake_s, wall_s, allow_degraded=False):
    """Copy the dig's result into `out` with its provenance. Returns the provenance dict."""
    import candidates
    cands = _read(work / "candidates.json", {})
    genres = _read(work / "artist_genres.json", {})
    meta = _read(work / "candidates_meta.json", {})
    enriched = _read(work / "enriched.json", {})
    share = candidates.library(enriched, _read(work / "features.json", {}), _read(work / "isrc.json", {}))[3]
    measured = [c for c in cands.values() if c.get("measured")]
    artists = {c["artist"] for c in measured}
    lost = sorted(a for a in artists if a not in genres)               # an answered "no genres" is stored as {}
    seeds = sorted(share.items(), key=lambda kv: -kv[1])[:candidates.N_SEEDS]
    conn = metrics["degraded"].get("connections", 0)
    ratio = {"genres": len(lost) / max(1, len(artists)), "connections": conn / max(1, candidates.N_SEEDS)}
    clean = max(ratio.values()) <= MAX_DEGRADED
    clips = sorted(p.stem for p in (work / "previews").glob("dz*.mp3") if p.stat().st_size > 0)
    prov = {
        "holdout_rule": prep["rule"], "holdout_chosen": len(prep["chosen_ids"]),
        "holdout_ids_digest": ids_digest(prep["chosen_ids"]), "reference_songs": prep["reference_songs"],
        "worlds_in_reference_fingerprint": prep["worlds"],
        "gen_version": meta.get("gen_version"), "scoring_version": meta.get("scoring_version"),
        "git_head": meta.get("git_head"), "dig_date": meta.get("dig_date"),
        "frozen_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "n_candidates": len(cands), "n_measured": len(measured), "n_measured_artists": len(artists),
        "seeds": [{"artist": a, "share": round(s, 4)} for a, s in seeds], "n_library_artists": len(share),
        "degraded": {"genres_counter": metrics["degraded"].get("genres", 0), "connections_counter": conn,
                     "measured_artists_without_genres": len(lost), "ratio": {k: round(v, 4) for k, v in ratio.items()},
                     "threshold": MAX_DEGRADED},
        "clean": clean,
        "requests": _sum_requests(metrics),
        "requests_total": sum(v["requests"] for v in metrics["services"].values()),
        "caches": {k: {"hits": v["hits"], "misses": v["misses"]} for k, v in sorted(metrics["caches"].items())},
        "awake_s": round(awake_s, 1), "wall_s": round(wall_s, 1),
        "carried_from_real_cache": list(COPIED),
    }
    if not clean and not allow_degraded:
        raise SystemExit(f"NOT FROZEN: MusicBrainz left {len(lost)}/{len(artists)} artists without genres and "
                         f"{conn}/{candidates.N_SEEDS} seeds without connections (limit {MAX_DEGRADED:.0%}). "
                         f"Re-run after a pause, or pass --allow-degraded to freeze it flagged.")
    tmp = out.with_name(out.name + ".partial")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    for name in ("candidates.json", "candidates_meta.json", "artist_genres.json"):
        shutil.copyfile(work / name, tmp / name)
    shutil.copyfile(work / "profile.json", tmp / "reference_profile.json")
    (tmp / "clips.json").write_text(json.dumps(clips))
    (tmp / "pool_provenance.json").write_text(json.dumps(prov, indent=1, sort_keys=True) + "\n")
    shutil.rmtree(out, ignore_errors=True)
    tmp.rename(out)
    return prov


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--holdout", default="newest_lists_only", choices=SUPPORTED)
    ap.add_argument("--real-cache", type=Path, default=Path(os.environ.get("STAGE2_REAL_CACHE") or ROOT / "cache"),
                    help="the cache to read (never written)")
    ap.add_argument("--out", type=Path, help="folder for the frozen pool (default: cache/eval_pools/<holdout>)")
    ap.add_argument("--work", type=Path, help="scratch cache folder (default: next to --out, deleted when done)")
    ap.add_argument("--keep-work", action="store_true")
    ap.add_argument("--allow-degraded", action="store_true")
    a = ap.parse_args()
    out = (a.out or ROOT / "cache" / "eval_pools" / a.holdout).resolve()
    real = a.real_cache.resolve()
    work = (a.work or out.with_name(out.name + ".work")).resolve()
    if any(p == real or real in p.parents for p in (work, out)):
        sys.exit("refusing: --out/--work must not be inside the real cache")
    if work.exists():
        sys.exit(f"{work} exists; remove it or pass another --work")
    os.environ["FREQUENCY_CACHE"] = str(work)                 # before any project module is imported
    work.mkdir(parents=True)
    print(f"[snapshot] holdout {a.holdout}; scratch cache {work}")
    prep = prepare(real, work, a.holdout)
    print(f"[snapshot] holdout songs removed from every dig input: {len(prep['chosen_ids'])}; "
          f"reference {prep['reference_songs']} songs, {prep['worlds']} worlds")
    metrics, awake_s, wall_s = dig(work)
    prov = freeze(work, out, prep, metrics, awake_s, wall_s, a.allow_degraded)
    if not a.keep_work:
        shutil.rmtree(work, ignore_errors=True)
    print(f"[snapshot] frozen {prov['n_candidates']} candidates ({prov['n_measured']} measured) into {out}")
    print(f"[snapshot] {prov['requests_total']} requests {prov['requests']}; {prov['awake_s'] / 60:.1f} min awake "
          f"({prov['wall_s'] / 60:.1f} min wall); degraded {prov['degraded']}; clean={prov['clean']}")


if __name__ == "__main__":
    main()
