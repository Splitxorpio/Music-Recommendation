# Evaluating the recommender

`python tools/evaluate.py` answers one question offline, in about 2 seconds, with no network and no database:
**does each scoring part rank the songs you recently chose above candidates you never picked?**
Run it before and after any change to `recommend.py`, `taste_profile.py` or `candidates.py`, and keep the change only if the numbers move the right way. (`tests/test_regression.py` only proves that a refactor changed nothing; it cannot tell you a change helped.)

## Method
- **Holdout by time.** Songs that appear only in the newest lists (this-month top songs, recently played) are held out. The fingerprint is rebuilt from everything else with the real `build_profile()`, so nothing leaks. Four holdout definitions are reported, plus a control of random library songs.
- **Positives** = holdout songs. **Negatives** = fully measured candidates from `cache/candidates.json`.
- **Metrics:** AUC per scoring part with a bootstrap 95% interval (0.5 = coin flip); hit@25 (holdout songs in the top 25 of the mixed list vs the number expected by chance); the top 25 the blend would pick from the pool (distinct artists, median release year).
- `python tools/evaluate.py --check` exits 1 if the result differs from the saved `tools/evaluation_baseline.json`. Tests for the maths and a synthetic known-answer run: `tests/test_evaluate.py`.

## Baseline (25 Dec 2026, 649 library songs, 358 measured candidates, 20 K-means restarts)
| Holdout | n | Sound AUC [95% CI] | Scene AUC [95% CI] | hit@25 (chance) |
|---|---|---|---|---|
| newest lists only | 54 | 0.56 [0.47, 0.66] | **0.41** [0.32, 0.50] | 5 (3.3) |
| this-month top only | 33 | 0.60 [0.49, 0.71] | **0.35** [0.25, 0.45] | 4 (2.1) |
| recently played only | 20 | 0.48 [0.33, 0.62] | 0.53 [0.37, 0.67] | 2 (1.3) |
| not long-term | 102 | 0.55 [0.49, 0.62] | 0.49 [0.42, 0.55] | 12 (5.5) |

Control (8 random library holdouts of 54): sound 0.44 ± 0.05, scene 0.60 ± 0.05.

## How to read it
- **Scene is lower on newer favourites (0.35–0.41) than on random library songs (0.60).** This reproduces the gap analysis: the genre match describes old taste. The two lower intervals reach up to 0.45–0.50, so the claim is "not better than chance and clearly worse than the control", not a precise size.
- **Why scene is below 0.5 on newer favourites, and what was tried (Stage 2, `docs/stage-2/ALGORITHM.md`).** 87% of the tagged candidates are hip hop or trap, which is also 50% of the genre mix, so they all score high; the minority of newer favourites outside those genres score about 0. Treating the borrowed ("inferred") scene as unknown made it worse (0.33), a stronger recency weight in the genre mix changed nothing (within 0.01), and shifting weight from scene to sound helped two holdouts and hurt the other two and the control. Nothing shipped. Read a low scene AUC here as "the pool is one neighbourhood", not as "the genre match is broken".
- **Sound AUC against this pool is not trustworthy as an absolute.** The measured candidates were chosen for their pre-score, so they are already sound-like the library; that is why the random control is below 0.5 (0.44). Compare sound across code versions, not against 0.5.
- **hit@25 is noisy.** With 200 K-means restarts (production) instead of 20 it moved by 1–3 hits while every AUC stayed within 0.02. Prefer AUC for decisions.
- **Not evaluable yet:** the connection part (holdout songs have no links, and the saved pool was dug with them as seeds) and pool recall (reported as an upper bound for the same reason). Fixing both needs a frozen candidate snapshot per run, which is the next foundation step.
- One user; the direction is solid, the size is not.

## Version stamps (finding #15)
- `recommend.SCORING_VERSION` and `candidates.GEN_VERSION` are plain integers. **Bump `SCORING_VERSION`** when the same pool and fingerprint would produce different scores, picks or reasons (weights, the sound/scene/connection maths, `rank()` rules). **Bump `GEN_VERSION`** when a dig from the same inputs would find different candidates, links or measurements (the `N_SEEDS`/`*_PER_*`/`LINK_WEIGHT` constants, which sources `gather()` uses, how stage 2 picks what to measure). Wording-only changes to a reason, refactors and speed-ups do not bump either. The harness baselines (`tools/evaluation_baseline.json`, and the pool baseline below) record the versions they were made with, so a number can always be tied to the code that produced it.
- Every write of `cache/candidates.json` also writes `cache/candidates_meta.json`: `gen_version`, `scoring_version`, `git_head`, `dig_date` (the day `gather()` ran; kept across a resumed dig), `written`, counts, and `genres_degraded` / `connections_degraded` (artists MusicBrainz could not be asked about during that process). `candidates.json` itself keeps its old shape (id to candidate). A cache without the sidecar works everywhere; the stamp is only provenance.

## Frozen time-split pool (finding #15)
Why: the saved `cache/candidates.json` is dug with the newest favourites as seeds, so it cannot say how often a recommender would have found them (pool recall), its connection links point at songs you already chose, and every re-dig is a different random draw (Deezer artist radio is random: back-to-back digs overlap about 2 in 25), so a change to the pool could never be judged.

```
python tools/snapshot_pool.py --out POOL_DIR                       # newest_lists_only (default); or --holdout not_long_term
python tools/evaluate.py --pool-dir POOL_DIR                       # prints the report, writes tools/evaluation_pool_baseline.json
python tools/evaluate.py --pool-dir POOL_DIR --check-pool          # exit 1 if that baseline entry would change
python tools/evaluate.py --pool-dir POOL_DIR --compare-pool OTHER  # two digs of one holdout, side by side (dig-to-dig noise)
```
- `snapshot_pool.py` copies the facts the dig needs to a scratch cache (never the real one; no previews, images, Spotify files or Deezer answers), removes the holdout songs from every library input the dig reads, rebuilds the fingerprint from the reference songs only, runs the real `candidates.main()` against live Deezer, ReccoBeats and MusicBrainz (Spotify is blocked), and freezes `candidates.json`, its stamp, the artist genres, the reference fingerprint, which candidates have a clip and `pool_provenance.json` (rule, versions, git head, date, seeds, request counts, awake time, MusicBrainz degraded counts) into `POOL_DIR`. Pool folders hold your listening data: keep them under `cache/` or outside the repository.
- It refuses to freeze a dig that lost more than 5% of its artists' genres, or of its seeds' connections, to a MusicBrainz outage. For missing genres it waits (90 s) and asks MusicBrainz again for just those artists (up to 3 rounds; it does not re-run the dig, which would re-pick the songs to measure); lost connections need a whole new dig. `--allow-degraded` freezes it anyway with `clean: false`, and the harness then prints a warning: never use such a pool as evidence.
- Loading a frozen pool needs no network and no K-means (the saved reference fingerprint is used), so `--pool-dir` runs in a few seconds and gives the same numbers every time. The harness refuses a pool whose holdout no longer matches the library (the digest of the held-out song ids differs): dig it again.
- Without `--pool-dir` nothing changes: same code path, same `tools/evaluation_baseline.json`, `--check` against the real cache still says "Baseline unchanged".
- What the numbers can and cannot show is written in the docstring of `tools/evaluate.py` (pool recall counts songs you went on to pick that the dig could reach, not songs that were reachable; the AUC positives are songs you picked and the negatives are unknowns; the measured candidates were already filtered by a sound + connection pre-score; connection AUC is lifted by own-artist links of "known" songs, so read the `new_only` rows).
