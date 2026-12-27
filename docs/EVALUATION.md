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

### First pool numbers (26 Dec 2026; GEN_VERSION 1, SCORING_VERSION 1; `tools/evaluation_pool_baseline.json`)
Holdout `newest_lists_only` (59 songs held out of the dig, 54 usable; reference 590 songs), three independent digs of it, and one `not_long_term` dig (102 usable holdout songs). Each dig: 1,356 to 1,434 candidates, 360 measured, about 2,470 to 2,560 live requests, 6.1 to 7.1 minutes awake.

| Pool | Holdout songs in pool (measured) | Holdout artists in pool (new to reference) | AUC total, all modes [95% CI], n_pos | AUC connection, all modes | AUC scene, all modes | AUC sound, all modes | Top 25: median year, share before 2020 |
|---|---|---|---|---|---|---|---|
| newest, dig 1 | 10/54 (5) | 21/32 (5/12) | 0.60 [0.43, 0.77], 5 | 0.56 [0.36, 0.77] | 0.73 [0.55, 0.89] | 0.38 [0.19, 0.56] | 2018, 0.56 |
| newest, dig 2 | 10/54 (5) | 20/32 (5/12) | 0.62 [0.41, 0.82], 5 | 0.55 [0.32, 0.77] | 0.72 [0.55, 0.88] | 0.44 [0.21, 0.70] | 2018, 0.60 |
| newest, dig 3 | 8/54 (2) | 22/32 (6/12) | 0.44 [0.24, 0.65], 2 | 0.36 [0.20, 0.53] | 0.74 [0.46, 0.99] | 0.29 [0.10, 0.50] | 2019, 0.60 |
| not long-term | 18/102 (9) | 27/42 (6/15) | 0.75 [0.58, 0.88], 9 | 0.64 [0.50, 0.76] | 0.77 [0.68, 0.86] | 0.58 [0.37, 0.75] | 2021, 0.48 |

How to read it (the instrument, not a verdict on the algorithm):
- **Recall is low and mostly "known" songs.** About 1 in 5 holdout songs is in the pool, and most of those are unheard songs by artists the reference already plays; only 2 to 4 are by new artists. Of the 10 found, only half were measured, so the harness can score only 2 to 5 positives: every interval above is wide, and the `new_only` rows have 2 to 3 positives.
- **Scene is the one part clearly above chance (0.72 to 0.77, intervals above 0.5 except dig 3) on a pool dug from reference-only seeds**, where the saved-pool baseline had it at 0.41. That is consistent with the earlier diagnosis that the old number was a pool-composition artefact (N-10), but it is still 2 to 9 positives and measured candidates are pre-filtered; do not read it as "scene works".
- **Sound is at or below chance (0.29 to 0.58)** and connection near chance (0.36 to 0.64): with so few positives, neither can be told from 0.5 here.
- **Dig-to-dig noise is large relative to the signal.** Three digs of one holdout: songs in pool 8 to 10, measured positives 2 to 5, connection AUC 0.36 to 0.56 (new-only 0.53 to 0.61), total AUC 0.44 to 0.62, top-25 median year 2018 to 2019. Two digs share about 75% of their candidate songs, 77 to 79% of the measured ones and 64% of the default top 25. A pool change is only worth believing if it moves a number by clearly more than these ranges, or if both digs of the new code move the same way.
- Dig 2 left 7 of 152 measured artists (4.6%) without genres (under the 5% limit, not topped up: that top-up was added afterwards); digs 1 and 3 and `not_long_term` ended with 0 missing after at most one top-up round.

## Stage-2 measurement budget variants (N-13 / N-18; 26 Dec 2026)
Question: does a different choice of which ~360 candidates get measured (a) raise how many holdout songs in the pool are measured, (b) without hurting the rankings, (c) without making the top 25 older, (d) at acceptable cost? Method: `tools/restage_pool.py` replays stage 2 on a frozen pool (same gathered candidates, so no dig-to-dig noise) under a variant (`candidates.choose()`); songs the baseline measured are reused, newly chosen songs are measured for real. The baseline rule reproduces every saved pool's measured set exactly (0 differences on 6 pools), so a variant's pool differs from the baseline's only by the songs the budget rule changed.
Variants: `v1_prior` (unknown sound counts as the artist's mates' mean sound, else the pool mean, not 50), `v2_reserved` (20% of each bucket reserved for songs released in the last 2 years), `v3_bigger` (160 per bucket instead of 120).

Measured holdout songs in the pool (the rule's primary number; baseline / v1 / v2 / v3), holdout size 54, 54, 54, 102:
| Pool | In pool | baseline | v1_prior | v2_reserved | v3_bigger |
|---|---|---|---|---|---|
| newest_lists_only a | 10 | 5 | 5 | 4 | 7 |
| newest_lists_only b | 10 | 5 | 5 | 4 | 7 |
| newest_lists_only c | 8 | 2 | 3 | 3 | 5 |
| not_long_term | 18 | 9 | 12 | 9 | 11 |

Cost per fresh dig (analyses the chosen songs need; baseline / v1 / v2 / v3, per pool a, b, c, not_long_term): 83, 84, 88, 81 / 89, 97, 96, 94 / 108, 117, 115, 110 / 103, 109, 110, 105. Only v3 raises the measured count on every pool; it also makes the top 25 on the two full pools earlier (median year 2024 to 2022 and 2023, share before 2020 0.36 to 0.44 and 0.28 to 0.36). No variant is the default: `BUDGET_VARIANT` stays `baseline`.
