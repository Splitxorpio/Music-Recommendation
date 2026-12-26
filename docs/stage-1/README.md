# Stage 1 implementation report: foundation and critical fixes

Branch `stage-1-foundation`, 25–26 Dec 2026. Source: the validated gap analysis ("Frequency — Engineering Gap Analysis"), P0 items. Read this before starting Stage 2.

## A. Implementation summary

| P0 | Finding | Status |
|---|---|---|
| #4 | Tests write into the live `data/` folder and use the production key | Done |
| #3 | Concurrent runs deadlock in `stage_gather` | Done |
| #2 | No measure of recommendation quality | Done |
| #1 | Scope undecided against provider terms | Done: owner chose **personal tool** on 26 Dec 2026 |

Each finding was re-verified against the code before changing it; all four held up.

### Changes
- **#4 Test isolation.** `settings.data_dir()` reads `FREQUENCY_DATA_DIR` (default `ROOT/data`) and is used for work folders, uploads, clips and the API image cache. `tests/conftest.py` sets a temporary data folder and a generated encryption key before `frequency` is imported (subprocesses inherit them), refuses to run if the data folder is the live one, and removes the folder at the end.
- **#3 Deadlock.** `stage_gather` calls `register_candidates()` (`frequency/services/pipeline.py`). Deezer reads happen before any transaction; songs are registered in a fixed lock order, at most 50 per transaction; a deadlock victim's batch is retried up to 5 times with jitter, logged, and re-raised if it keeps failing.
- **#2 Evaluation harness.** `tools/evaluate.py` (about 2 s, no network or database) rebuilds the fingerprint without the newest favourites using the real `build_profile()` and `score_all()`, then reports AUC with a bootstrap 95% interval per scoring part, hit@25 against chance, the top-25 profile, a pool-recall upper bound and a random-holdout control. `--check` exits 1 if the result differs from `tools/evaluation_baseline.json`. Method and reading guide: `docs/EVALUATION.md`.
- **#1 Scope.** ADR-001 in `docs/DECISIONS.md`: personal tool, non-commercial, owner plus a few known people. `FREQUENCY_ALLOW_SIGNUP` now defaults to 0. The multi-user backend (`frequency/`) is frozen apart from bug fixes.
- **Cleanup.** Deleted stale test leftovers in `data/work` and `data/uploads` (none belonged to the one real account; no jobs running) and the empty `data/clips` and `data/bench_clips`. Kept `data/img` and `data/logs`.
- **Repo hygiene.** 47 tracked `.pyc` files untracked; `.gitignore` extended.

### Architectural decisions
- One data-root setting rather than per-path settings: smallest change that isolates tests.
- Order, batch and retry for the deadlock. Artist locks are taken inside a song's lock, so ordering alone cannot rule out a clash.
- The harness reuses the shipped scoring code so it measures what ships.
- Multi-user backend frozen, not deleted.

### Commits
1. Stop tracking compiled Python files and ignore caches
2. Use plain language in messages, progress text and the loading screen (earlier work)
3. Make imports retryable, refresh progress faster, record stage timings (earlier work)
4. Add README (earlier work)
5. Keep tests away from a live install's data and key (#4)
6. Fix deadlock between overlapping runs when registering candidates (#3)
7. Add an offline evaluation harness for the recommender (#2)
8. Record the scope decision: personal tool, sign-ups closed by default (#1)

## B. Validation

| Check | Result |
|---|---|
| Suite after #4 | 72 passed (about 86 s) |
| Suite on the committed tree | **88 passed** (about 107 s) |
| `data/` before vs after a full run | Byte-identical; nothing reappeared after cleanup |
| Deadlock control (old shape) | Opposite-order transactions get `DeadlockDetected` every time |
| Mutation check (fix off) | Two overlapping 200-song runs deadlocked twice; only the retry rescued them |
| After the fix | 3 overlapping rounds: 0 deadlocks, 0 retries, one track per song, no network call inside a transaction |
| Harness | AUC matches a brute-force count; synthetic known-answer run gives sound AUC > 0.9; deterministic; `--check` stable |
| 200 vs 20 K-means restarts | AUCs within 0.02; hit@25 moved 1–3 hits |

Baseline on the real cache (649 library songs, 358 fully measured candidates, 20 restarts):

| Holdout | n | Sound AUC | Scene AUC | hit@25 (chance) |
|---|---|---|---|---|
| newest lists only | 54 | 0.56 [0.47, 0.66] | 0.41 [0.32, 0.50] | 5 (3.3) |
| this-month top only | 33 | 0.60 [0.49, 0.71] | 0.35 [0.25, 0.45] | 4 (2.1) |
| recently played only | 20 | 0.48 [0.33, 0.62] | 0.53 [0.37, 0.67] | 2 (1.3) |
| not long-term | 102 | 0.55 [0.49, 0.62] | 0.49 [0.42, 0.55] | 12 (5.5) |

Random control (8 holdouts of 54): sound 0.44 ± 0.05, scene 0.60 ± 0.05.

Reading it: scene is lower on newer favourites than on random library songs, reproducing the gap analysis (direction solid, size not). Sound AUC against this pool is biased because the measured candidates were chosen by pre-score; compare sound across code versions, not against 0.5. Hit@25 is too noisy to gate decisions.

**Not run / not proven:** no linter or static analysis; no frontend tests (no frontend code changed by Stage 1); deadlock tests used threads on the test database, not two full pipeline runs; nothing run against the production database; the harness uses one user's data. Intermediate commits 2–4 were not tested individually.

## C. Outstanding work
- **Owner:** legal read of Spotify Policy III.13 (profiling) and III.14 (ML on Spotify content) and Deezer III.3, III.4, III.8 (clips, local copies, AI use). Spotify's policy binds from 7 Jan 2027. Not verified: Spotify Web API pages (5-user cap taken from the gap analysis), Spotify Terms beyond section V, MusicBrainz and Last.fm terms.
- Residual deadlock risk: an artist-lock clash is possible in theory; the retry covers it and logs a warning.
- `CLAUDE.md` (gitignored) still says "provider-agnostic public use"; update it.
- P1 #5–#12 and P2 not started (deliberately: they are judged against this baseline).
- Descoped by ADR-001: P3 #19–#21 and the multi-user parts of #17. #22 and #23 stay.

## D. Updated roadmap
- **Completed P0:** #1, #2, #3, #4. **Remaining P0:** none.
- **New findings:** sound AUC against the measured pool is biased; hit@25 is noisy; sign-ups closed on a restarted API.
- **Unblocked P1:** #5 recency-aware scene score, #6 play counts and heard set, #7 candidate pool, #8 visible sound reason (`frontend/src/lib/util.ts:10`), #9 CI (`.pyc` untracking already done), #10 provider data validation, #11 small security fixes. #12 feedback needs owner approval as a new feature.
- **Then P2:** #13 worlds null test, #15 frozen candidate snapshot with scoring version, once #5–#7 are measured.

## E. Handoff to Stage 2

**In place:** an offline harness with a saved baseline; a test suite that cannot touch a live install; overlap-safe candidate registration; a recorded scope.

**Contracts that changed**
- `settings.data_dir()` / `FREQUENCY_DATA_DIR` replace hard-coded `ROOT/data`. `worker.WORK` is computed at import, so set the variable before importing it.
- Sign-ups default to closed (tests set `FREQUENCY_ALLOW_SIGNUP=1`).
- `pipeline.register_candidates()` and `_register_batch()` are new.
- Tests run on a temporary data folder and throw-away key.

**Rules for Stage 2**
- Run `python tools/evaluate.py` before and after every scoring change; keep a change only if the AUC intervals move the right way. Re-record the baseline (run without `--check`) in the same commit as an accepted change.
- `tests/test_regression.py` guards refactors only. An intended algorithm change will fail it; regenerate its golden file in the same commit.
- Connection score and pool recall cannot be evaluated until runs store a frozen candidate snapshot (P2 #15). Judge #7 on sound and scene only.
- Work on the single-user modules (`taste_profile`, `candidates`, `recommend`, `calibrate`). Do not extend `frequency/` beyond bug fixes.

**Suggested order:** #8 and #10 (small), then #5, #6, #7 re-running the harness after each, then #11, then #9 CI, and #12 if approved.

**Risks:** provider terms; ReccoBeats and Deezer as single points of failure; one user's data for all measurements; hit@25 noise.
