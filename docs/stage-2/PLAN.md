# Stage 2 plan and findings registry

Branch `stage-2` (from `stage-1-foundation` @ 0e3637e). Source: gap analysis P1 #5–#12, Stage 1 handoff. Written 26 Dec 2026, before any Stage 2 code.
The registry at the bottom is the single source of truth for status; the orchestrator updates it, agents report into it.

## 1. Baseline (verified, not taken from the handoff)

| Check | Result on `stage-1-foundation` |
|---|---|
| `pytest -q tests` | 88 collected, all pass (exit 0) |
| `npm test` (vitest) / `tsc --noEmit` | 10 passed / clean |
| `python tools/evaluate.py --check` | "Baseline unchanged" (4 s) |
| ruff / any linter | not installed, never run |
| `.github/` | absent (no CI) |
| `.env` permissions | 644 |
| installed vite | 8.3.4 (gap analysis wants ≥ 8.3.7) |

## 2. Reassessment of the P1 findings against the current code

| # | Verdict | What changed from the gap analysis |
|---|---|---|
| 5 Scene score backwards | **Holds, needs care.** | The legacy `taste_profile` already weights by list (short 3, medium 2, long 1.5, recent 1.5, saved 1), so "not recency-weighted" is only partly true. The harness shows `neg_scene_inferred: 113`: ~1/3 of the candidates get a scene score *borrowed from the library artists that point to them*, while holdout songs are scored from their own tags. That asymmetry is the likelier cause and is cheap to test first. The harness decides what stays. |
| 6 Own signal discarded | **Premise is stale for the product.** | `play_count` exists only in the frozen multi-user backend (`frequency/userdata.py`, history upload and Last.fm). The single-user tool (the product, ADR-001) uses Spotify lists, which carry no play counts, and has no history-import path. The owner has no export on disk to measure against. Changing the frozen backend is out of scope (ADR-001); building a history importer for the legacy path is a new feature that cannot be validated. **Deferred; new finding N-1; owner decision requested.** |
| 7 Hit-shaped pool | **Split.** | 7a (deep cuts and new releases instead of top-3 per artist) holds and is in scope. 7b (Last.fm / ListenBrainz similar artists) is blocked: `LASTFM_API_KEY` is empty, and ListenBrainz is a new provider that needs the ADR-001 terms read first. 7b deferred. Pool recall and connection stay unmeasurable (needs P2 #15 frozen snapshot), so 7a is judged on sound/scene AUC and on median release year of the top 25. |
| 8 Sound reason hidden | **Holds.** | `because()` (`frontend/src/lib/util.ts:10`) used in Hero, Crate tile and tooltip. Split: 8a show the full reason (frontend), 8b name the nearest library song and the two closest traits (`recommend.reason()`), which must follow #5/#7 because it shares `recommend.py`. |
| 9 CI | **Holds; ordered last.** | Lint fixes would touch many files, so CI is introduced on the integrated tree, by the QA agent, never in parallel. |
| 10 Unvalidated provider data | **Holds, and is wider than the gap analysis said.** | `frequency/services/measure.py` stores `values={}` as a permanent `clip_estimate`, and the single-user `enrich_audio.analyse_clip` is the shared function both paths call, so the check belongs there. |
| 11 Small security fixes | **Holds.** | `dashboard.py` POST has no Origin/Host check; `frequency/api/app.py` parses the upload on the event loop before the live-run check; `.env` is 644; vite 8.3.4. |
| 12 Feedback | **Not approved.** | Marked ⚑ (new feature) in the gap analysis; no owner approval has been given. Not started. |

## 3. Tasks

Effort: S ≤ 1 day, M 2–5 days (agent-time is shorter).

### T1 · #5 Scene score on newer favourites — Algorithm agent, branch `stage2-algorithm`
- **Root cause (hypotheses, to be tested in this order):** (1) a candidate's missing scene is filled from the library artists linking to it (`recommend.score_all`), which inflates candidates relative to holdout songs; (2) the genre mix is dominated by long-standing genres.
- **Implementation:** run the harness; A/B (1) treat inferred scene as unknown (None, already ignored by `total()`); (2) a stronger recency weight in `taste_profile.genre_mix` only if (1) is not enough; (3) re-fit the 50/25/25 weights on the harness, only if the harness says so. Keep each change as its own commit with harness before/after in the message.
- **Files:** `recommend.py`, `taste_profile.py` (genre mix), `tools/evaluation_baseline.json`, `tests/golden/*` + `tests/test_regression.py` expectations, `docs/EVALUATION.md`.
- **Regressions:** golden payload (regenerate in the same commit as an accepted change); frozen backend shares `taste_profile.build_profile` and `recommend.score_all` (`frequency/services/pipeline.py`), so its tests must stay green.
- **Acceptance:** scene AUC on `newest_lists_only` and `not_long_term` moves up with the intervals no worse; sound AUC unchanged within 0.02; if no variant helps, say so and keep the code unchanged.
- **Tests:** unit test per behaviour change (inferred scene = unknown; weights); `--check` after re-recording the baseline.
- **Effort:** S–M. **Parallel:** yes with T4/T5/T6 (disjoint files); sequential before T2, T3.

### T2 · #7a Deep cuts and new releases — Algorithm agent, same branch, after T1
- **Root cause:** `candidates.TOP_PER_NEW_ARTIST = 3` takes each artist's top-3 hits; 10 of 25 default picks are 2011–2019.
- **Implementation:** per new artist, take recent releases and less-played tracks (Deezer artist albums / top endpoints already in `deezer.py`), keep a hit or two; keep `candidates.json` schema unchanged (additive fields only: release date).
- **Evidence loop:** live runs only against an **isolated copy of the cache** (`FREQUENCY_CACHE`), never the real one, and **never any Spotify call** (rate-limit history in CLAUDE.md). Deezer, ReccoBeats and MusicBrainz are allowed.
- **Files:** `candidates.py`, `deezer.py` (new endpoint wrapper only), tests with recorded fixtures.
- **Acceptance:** median release year of the top 25 moves later and share released before 2020 drops; sound/scene AUC not worse beyond the intervals; no new Spotify requests.
- **Effort:** M. **Parallel:** no (shares `candidates.py`/`recommend.py` with T1).

### T3 · #8b Name the nearest song and two closest traits — Algorithm agent, same branch, after T2
- **Implementation:** `recommend.reason()` adds "like <library song> — same tempo feel, heavier bass" from data already in memory (profile `track_clusters` and library features). Output stays one string with " · " separators so the frontend contract does not change.
- **Acceptance:** every pick with sound data carries a sound reason naming a real library song; golden regenerated.
- **Effort:** S. **Parallel:** no.

### T4 · #8a Show the full reason — Frontend agent, branch `stage2-frontend`
- **Root cause:** `because()` cuts at the first " · ".
- **Implementation:** a small pure function that splits a reason into link part and sound part; Hero, Crate tile and tooltip render both (tile keeps its size; tooltip shows all). No new endpoints, no new fields.
- **Files:** `frontend/src/lib/util.ts`, `logic.test.ts`, `components/hero/Hero.tsx`, `components/crate/Crate.tsx`, `styles/styles.css` (only if needed). Owns `frontend/package.json` for the vite bump (T6 defers that part to it).
- **Acceptance:** every pick shows its sound reason; vitest + `tsc` pass; visual check at 1440 and 390 px with a headless browser if one is obtainable, else stated as not checked.
- **Effort:** S. **Parallel:** yes.

### T5 · #10 Validate provider data — Reliability agent, branch `stage2-reliability`
- **Root cause:** any non-empty 200 from ReccoBeats analysis is stored; `values={}` becomes a permanent estimate and the remeasure condition never fires.
- **Implementation:** one validator (`enrich_audio` side, shared by both paths): all nine traits present, numeric and in range; a rejected response is not stored; a burst of rejections trips the breaker in `net.py`; `frequency/cli.py remeasure --since` for already-poisoned rows.
- **Files:** `enrich_audio.py`, `frequency/services/measure.py`, `frequency/cli.py`, `net.py` (breaker hook only), new tests.
- **Acceptance:** a corrupted/empty response is rejected in a test and never persisted; existing e2e tests unchanged.
- **Effort:** S. **Parallel:** yes.

### T6 · #11 Small security fixes — Reliability agent, same branch as T5 (sequential after it)
- Host/Origin check on `dashboard.py` POST (and GET `/api` for good measure); upload parse via `run_in_threadpool` after the live-run check, with an uncompressed-size cap; vite bump is **T4's**; `chmod 600 .env` is done by the orchestrator on the live install (not a repo change).
- **Files:** `dashboard.py`, `frequency/api/app.py`, `frequency/sources/history_upload.py`, tests.
- **Acceptance:** cross-site POST refused (test); the S-1 style upload memtest stays under 200 MB RSS (measured).
- **Effort:** S. **Parallel:** yes with T1–T4 (disjoint files).

### T7 · #9 CI and static analysis — QA agent, after integration, branch `stage2-ci`
- GitHub Actions: postgres:17 service, pytest, vitest, tsc, ruff (F, E9, B). Fix or explicitly scope any violations ruff finds; no test weakening. Deploy-from-tag is a documentation change only (no deployment exists to change).
- **Effort:** S. **Parallel:** no (touches many files by lint fixes).

### T8 · Independent validation — QA agent
Runs against the integrated branch, not individual branches: full pytest, vitest, tsc, evaluate `--check`, ruff, the frontend build, and an end-to-end read of the dashboard payload (`presenter`) before and after.

## 4. Dependency graph

```
            ┌─ T1 (#5) ──▶ T2 (#7a) ──▶ T3 (#8b) ─┐          agent: Algorithm   (one branch, sequential, harness-gated)
            │                                      │
baseline ───┼─ T4 (#8a, vite bump) ────────────────┼─▶ integrate ─▶ T8 validate ─▶ T7 (#9 CI) ─▶ final report
            │                                      │
            └─ T5 (#10) ──▶ T6 (#11) ──────────────┘          agent: Reliability (one branch, sequential)
```
- Independent: T1-chain, T4, T5-chain run concurrently in separate worktrees.
- Shared files (kept apart on purpose): `recommend.py`, `candidates.py`, `taste_profile.py` → only the Algorithm agent. `frontend/` → only the Frontend agent. `enrich_audio.py`, `frequency/`, `dashboard.py`, `net.py` → only the Reliability agent. `tests/golden/*` and `tools/evaluation_baseline.json` → only the Algorithm agent.
- Shared interface contract: the recommendation payload (`reason` string with " · " separators, `parts`, `cluster`, `release`) is **unchanged** by all tasks. T4 may rely on it as is; T3 must preserve it.
- Schema: no database migration is planned in Stage 2.
- Merge order: reliability → frontend → algorithm (largest, with golden/baseline files), then QA on the result.

## 5. Isolation rules for agents
- One git worktree and one branch per agent under the session scratchpad; agents never touch the main checkout.
- One throw-away Postgres test database per agent slot (`source <scratchpad>/stage2-env.sh <slot>`); never the live `frequency` database or `frequency_test`.
- Real `cache/` is read-only; use `python tools/evaluate.py --cache "$STAGE2_REAL_CACHE"`. Live provider calls only on a copied cache folder via `FREQUENCY_CACHE`, and never to Spotify.
- Commits are plain messages with no attribution trailer (owner preference). No force-push, no touching other branches.

## 6. Deferred up front
| Item | Why |
|---|---|
| #6 play counts and heard set | Premise only holds for the frozen backend. **Owner decision 26 Dec 2026: stay on the Spotify API for now; no streaming-history import.** Revisit only if the owner requests their Spotify export. |
| #7b Last.fm / ListenBrainz | No Last.fm key; ListenBrainz needs an ADR-001 terms read; not measurable without P2 #15 |
| #12 feedback | ⚑ new feature; not approved |
| P2 #13–#18 | Judged against #5–#7 results (see final report) |
| P3 #19–#21 | Descoped by ADR-001 |

## 7. Findings registry

Statuses: Not Started → In Progress → Implemented → Tested → Reviewed → Integrated. Orchestrator-maintained.

| ID | Task | Agent | Branch | Status | Files | Depends | Tests | Review | Integration |
|---|---|---|---|---|---|---|---|---|---|
| #5 | T1 | Algorithm | stage2-algorithm | Investigated, no scoring change (accepted) | docs/stage-2/ALGORITHM.md, docs/EVALUATION.md | baseline | harness `--check` unchanged; orchestrator reproduced the 'inferred = unknown is worse' result (scene AUC newest 0.41 to 0.33) | orchestrator | docs merged; cause is pool composition, see N-10 |
| #7a | T2 | Algorithm | stage3-pool (b09aff7; bde19cb earlier) | **Evaluated on frozen pools, NOT shipped** (rule (a) fails on full digs). Code kept on branch `stage3-pool`, GEN_VERSION 2 | candidates.py, deezer.py, tests/test_candidate_pool.py (branch only) | #15 | 243 passed on branch | orchestrator reproduced the top-25 year/share numbers from the saved pools | not integrated |
| #8b | T3 | Algorithm | stage2-algorithm | Integrated | recommend.py, presenter.py (3 lines), tests/test_reason.py, tests/golden/dashboard_expected.json | T2 (not needed in practice) | merged tree 188/188 (orchestrator); real cache: 25/25 picks name a real library song | orchestrator diff review | merged into stage-2 |
| #8a | T4 | Frontend | stage2-frontend | Integrated | frontend/src (util.ts, Hero, Crate, css, logic.test), package.json+lock | — | tsc clean, vitest 13/13, build ok, audit 0 vulns (re-run by orchestrator) | orchestrator diff review; headless visual check by agent (stub data, not real covers) | merged into stage-2 |
| #10 | T5 | Reliability | stage2-reliability | Integrated | enrich_audio.py, net.py, frequency/services/measure.py, frequency/cli.py, tests/test_provider_validation.py | — | merged tree 181/181 (orchestrator, clean DB); new validator accepts all 163 stored real estimates | orchestrator diff review | merged into stage-2 |
| #11 | T6 | Reliability (+ Frontend for vite) | stage2-reliability, stage2-frontend | Integrated (live `chmod 600 .env` done; live `npm ci` for vite still to do) | dashboard.py, frequency/api/app.py, frequency/sources/history_upload.py, tests/test_dashboard_guard.py, tests/test_upload_limits.py | T5 | as #10 | orchestrator diff review | merged into stage-2 |
| #9 | T7 | QA | stage2-ci | Integrated (workflow never executed by GitHub) | .github/workflows/ci.yml, ruff.toml, requirements-dev.txt, docs/stage-2/QA.md, small lint edits in ~20 files | integration | merged tree 207/207, ruff 0.17.8 clean, harness unchanged; QA also ran a clean clone + fresh venv (207 passed) | orchestrator diff review + own re-run | merged into stage-2 |
| #15 | S1 (Stage 3 prep) | Algorithm | stage3-algorithm | Integrated (3977b0c) | candidates.py, recommend.py, pipeline.py, tools/snapshot_pool.py, tools/evaluate.py, tools/evaluation_pool_baseline.json, docs/EVALUATION.md, 3 test files | — | 234 passed (orchestrator, throw-away merge, tree identical), ruff clean, `evaluate.py --check` unchanged, 0 workers left | orchestrator | 3977b0c |
| #6 | — | — | — | Deferred by owner (N-1) | | owner | | | |
| #7b | — | — | — | Deferred | | | | | |
| #12 | — | — | — | Deferred (⚑) | | owner | | | |

## 8. New findings (added during Stage 2)

Severity / confidence in brackets. None of these are fixed unless stated.

| ID | Finding | Source |
|---|---|---|
| N-1 | Play counts exist only in the frozen backend; the single-user tool has none. #6 deferred by owner decision. [info / high] | orchestrator |
| N-2 | `frequency/services/measure.official()` stores `/audio-features` values with no validation: an empty or partial official row would block clip estimation forever (same class as #10). [medium / high] | Reliability agent |
| N-3 | `calibrate.py:analyse()` and `legacy_import._traits` take provider values unvalidated, so a bad analysis could corrupt fitted calibration pairs. [medium / medium] | Reliability agent |
| N-4 | e2e fixtures leak `frequency.worker` processes when a test fails or is interrupted; orphans keep polling the same test database with a different key and make every later run on that database fail ("can't be decrypted"). Confirmed by the orchestrator: 10 orphans made both the baseline and the merged tree fail 12/12; killing them gave 181/181. [medium / high] | Reliability agent, reproduced by orchestrator |
| N-5 | `test_killed_worker_is_taken_over_without_repeating_analyses` asserts zero quota rejections and is timing-sensitive under machine load. It passed 5 of 6 clean runs; its one clean-setup failure is unexplained. [low-medium / medium] | Reliability agent, orchestrator |
| N-6 | `tests/test_api.py::test_spotify_connection_tokens_are_encrypted...` fails in any checkout without `.env` unless `SPOTIPY_CLIENT_ID`/`SPOTIPY_CLIENT_SECRET` are set. CI (#9) must set dummy values. [low / high] | Reliability agent, confirmed |
| N-7 | New upload caps (32 MB per member, 60 bytes per `{`) are estimates, not checked against a real Spotify export; a legitimate large export could be refused. Backend is frozen, so low priority. [low / low] | Reliability agent |
| N-8 | Chunked request bodies on any unsafe method now get 411. Fine for browsers; check before putting a proxy that re-chunks in front of the backend. [low / medium] | orchestrator |
| N-9 | Crate-grid width in `styles.css` hard-codes a 108 px text allowance per row; tiles are now about 15 px taller per row because of the sound line, and longer wording from #8b will be truncated on tiles (full text stays in the tooltip). [low / high] | Frontend agent |
| N-10 | Scene AUC on newer favourites is low and none of three tested fixes helped (inferring-as-unknown made it worse, 0.41 to 0.33; reproduced by the orchestrator). Diagnosis: pool composition. 87% of tagged candidates are hip hop/trap (scoring ~71); of the tagged holdout songs, those outside hip hop/trap score ~5 and drag the AUC. Needs a frozen snapshot (P2 #15) and a less one-genre pool before scene can be judged. See docs/stage-2/ALGORITHM.md. [high / medium] | Algorithm agent, reproduced |
| N-11 | **FIXED (Integrated, 19 new tests; the agent's report said 26, a miscount; merged tree 207/207).** A MusicBrainz 503 or connection reset in `candidates.candidate_genres` / `artist_genres.resolve_isrcs` aborts the whole dig; one provider outage should degrade genres to empty. Seen twice. [medium / high] | Algorithm agent |
| N-12 | Deezer preview links returned 403 for many candidates in long runs (signed links; likely expired while the Mac slept); those songs are silently skipped as unmeasured. [low-medium / low] | Algorithm agent |
| N-13 | The measurement budget (best 120 per bucket by pre-score, unknown sound counted as 50) probably works against recent releases, which often lack official ReccoBeats values; a recency-friendly pre-score or bigger budget is the likely lever for a newer top 25. Not tried. [medium / low] | Algorithm agent |
| N-14 | Reasons are now up to four segments long; tiles show them clamped (full text in the tooltip). `like_phrase` says "same <trait>" for the two closest traits, which is often "same bass"; wording quality is unjudged by the owner. [low / medium] | orchestrator |
| N-15 | Other services on similar paths (Deezer lookups, etc.) may have the same abort-the-run shape as N-11; only the MusicBrainz genre and relationship path was audited. [medium / low] | Reliability agent |
| N-16 | N-11's thresholds (3 failures in a row, 5-minute pause) are chosen, not measured; the full pipeline was not run against a failing MusicBrainz, so the loading-screen text for a partial run is unseen. [low / medium] | Reliability agent |
| N-4 | **FIXED (Integrated).** e2e workers now run in their own process group and are ended in teardown, on failure, on interrupt and at exit. QA proved it with injected failures (0 leftovers vs 3 before); orchestrator re-ran: 207 passed, 0 workers afterwards. | QA agent |
| N-5 | Still unexplained: QA could not reproduce the failure (6/6 idle, 3/3 under CPU load); the test was left unchanged. | QA agent |
| QA-1 | The orphan check used in the briefs and by the orchestrator (`grep 'python -m frequenc'`) cannot match macOS workers (`Python -m frequency.worker`). Earlier "no orphans" statements made with it were unverified. Use `grep 'frequency.worker'`. [medium / high] | QA agent |
| QA-2 | **Fixed (docs).** `npm run dev` could not start a re-dig (POST 403) without FREQUENCY_ALLOWED_ORIGINS, contrary to the docstring; docstring and test comment corrected by the orchestrator. Still true: dev users must set the variable. | QA agent |
| QA-3 | `artist_genres.OUTAGE` includes `ValueError`, so a programming error inside the MusicBrainz call would be reported as an outage. [low / medium] | QA agent |
| QA-4 | numba is not pinned in requirements.txt; a fresh install already differs from the dev venv (0.68.1 vs 0.68.0). [low / high] | QA agent |
| QA-5 | No test or CI step covers the Vite dev proxy. [info] | QA agent |
| N-17 | Empty `data/work` and `data/uploads` folders appeared at 02:24 on 26 Dec, during the first baseline test run (Stage 1 code), despite FREQUENCY_DATA_DIR; something creates them at import. No files in them, so the "byte-identical files" guarantee holds. Cause not traced. [low / medium] | orchestrator |
| N-18 | Only about half of the pool's holdout songs get measured (best 120 per bucket), leaving 2 to 5 measurable positives per time-split pool; every pool metric has very wide intervals because of it. Strongest evidence yet for N-13. [high / high] | Algorithm agent (S1) |
| N-19 | Re-running `candidates.main()` on an existing `candidates.json` re-picks which songs to measure (360 became 393) because pre-scores change once estimates exist; behaviour after any partial or crashed dig differs from a single run. [medium / high] | Algorithm agent (S1) |
| N-20 | MusicBrainz was flaky all day (503s mixed with 200s; 6 to 44 artists lost per dig); the 5-minute breaker makes a short outage lose many artists at once. snapshot_pool tops up missing genres after a pause and refuses a freeze above 5% degraded. Dig 2 (frozen) is 4.6% degraded. [medium / high] | Algorithm agent (S1) |
| N-21 | Even with the newest songs removed, the top 25 seeds are the same long-term artists, so time-split pools differ little from full digs; the split shows up in what counts as a hit. [info] | Algorithm agent (S1) |
| N-22 | A time-split pool is seeded by older taste, so its top 25 is old (median 2018) and #7a looks large (2024 to 2025). A full dig is already new (median 2024), so the same change does little (2024 to 2025 to 2026; share before 2020 0.28 to 0.36 old vs 0.20 to 0.36 new). Judge pool-recency changes on full digs as well, never on the time split alone. [high / high] | Algorithm agent (S2), numbers reproduced by orchestrator |
| N-23 | The Mac slept mid-dig again despite `caffeinate -i` (63 min wall vs 9.2 awake). Wall time in provenance is unreliable; awake time is the comparable cost. [low / high] | Algorithm agent (S2) |
| N-24 | #7a roughly halves the overlap with the old pool: 46 to 48% of candidates and 16 to 32% of the top 25 survive; two digs of the same code overlap about 75% and 64%. Any adoption visibly reshuffles the picks. [info] | Algorithm agent (S2) |
| N-25 | #7a cost: about +590 to +710 requests and +2 to 2.7 awake minutes per dig, about +25 ReccoBeats analyses (the scarce service). [info] | Algorithm agent (S2) |
| N-13 / N-18 | **Evaluated on paired replays, no variant kept** (S3). V1 prior and V2 reserved recent slots do not raise how many holdout songs get measured (5 vs 5, 4 vs 5); V3 (160 per bucket) does (7, 7, 5, 11 vs 5, 5, 2, 9) at +17 to +25 ReccoBeats analyses, but makes the full-pool top 25 older (2024 to 2022 and 2023; share before 2020 0.36 to 0.44 and 0.28 to 0.36), which breaks rule (c). Orchestrator recomputed V3 numbers from the saved pools. Code and `tools/restage_pool.py` stay on branch `stage3-budget` (not merged; its GEN_VERSION bump to 2 would mislabel an unchanged default). Note: the rule (c) wording in the brief was muddled; it was read as "must not get worse than the old-vs-old range on full digs". | Algorithm agent (S3) |
| N-26 | The baseline budget already finds the holdout songs it can score; unmeasured pool holdout songs are mostly low pre-score, not recency-penalised. Pool recall (about 1 in 5) is the real bottleneck. [high / medium] | Algorithm agent (S3) |
| N-27 | Any budget increase has a recency trade-off: more measured songs means more older high-pre-score songs, so the full-pool top 25 ages. A recency-friendly pre-score would be a separate scoring change. [medium / medium] | Algorithm agent (S3) |
| N-28 | `restage_pool` replays stage 2 on a frozen candidate list for about 0.3 to 1.2 awake minutes and under 300 requests, against 6 to 9 minutes and 2,500 to 3,200 requests for a dig. Right tool for any future stage-2 change. [info] | Algorithm agent (S3) |

