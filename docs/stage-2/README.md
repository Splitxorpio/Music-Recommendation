# Stage 2 implementation report: P1 fixes, validation and CI

Branch `stage-2` (from `stage-1-foundation` @ 0e3637e), 26 Dec 2026. Plan and live registry: [PLAN.md](PLAN.md). Evidence for the algorithm work: [ALGORITHM.md](ALGORITHM.md). How to run every check: [QA.md](QA.md). Read this before starting Stage 3.

> **Status note (27 Dec 2026):** sections A to F are the report as written at the end of Stage 2 (207 tests, 47 files, 29 commits). Three follow-up steps were done afterwards and are in **section G**; the branch now has 236 tests, 53 files changed and 45 commits on top of Stage 1. Where F's "suggested order" and D's #7a row differ from G, G is current.

Nothing is pushed or merged to `main`; `stage-1-foundation` is also still unmerged. The checkout is on `stage-2`.

## A. Implementation summary

| P1 | Outcome | Notes |
|---|---|---|
| #5 Scene score backwards | **Investigated, no scoring change** | Three fixes tried against the harness; none helped and one made it worse. The cause is pool composition, not a bug (N-10). |
| #6 Own signal discarded | **Deferred by owner** | Play counts exist only in the frozen multi-user backend; the Spotify API gives none. Owner chose to stay on the Spotify API. |
| #7 Candidate pool | **Split: 7a held back, 7b deferred** | 7a (deep cuts, new releases) is implemented and tested on branch `stage2-algorithm` (bde19cb) but not merged: the pool gets newer, the top 25 is not shown to improve, +~1,200 Deezer requests per dig, and the genre step was stubbed in every evidence run. 7b (Last.fm/ListenBrainz) blocked: no Last.fm key, ListenBrainz needs an ADR-001 terms read. |
| #8 Sound reason hidden | **Done** | 8a: every pick shows its sound part in hero, tile and tooltip. 8b: the reason names the nearest library song and the two closest traits. |
| #9 CI | **Done, never run by GitHub** | Workflow, pinned ruff (rules F, E9, B), clean on the whole repo. |
| #10 Unvalidated provider data | **Done** | Shared validator in `enrich_audio.analyse_clip`; breaker on bursts; `frequency.cli remeasure`. |
| #11 Small security fixes | **Done** | Host/Origin guard, bounded and off-loop upload parsing, vite 8.4.6, `.env` mode 600 on the live install. |
| #12 Feedback | **Not started** | New feature, not approved. |
| N-11 (new) | **Done** | A MusicBrainz outage degrades genres for the run instead of aborting the dig. |
| N-4 (new) | **Done** | e2e fixtures no longer leak worker processes. |

### What changed in the product
- Each recommendation now shows why it sounds like your music, in your own terms: `Because you play slayr · fits your "dark, produced, bass-heavy" side · like "On Your Own" by Lil Tecca - same bass, same danceability · 118 BPM, heavy bass`. On your real cache all 25 current top picks name a real library song. Tiles are about 15 px taller per row (N-9); the grid still fits on one screen at the sizes the Frontend agent checked.
- A bad ReccoBeats answer can no longer become a permanent "estimate". All 163 of your stored estimates pass the new check, so it costs no coverage.
- A MusicBrainz outage no longer kills a dig; the run says it was partial and the next run asks again.
- Another web page can no longer start a re-dig on your local dashboard.

### Architecture, performance, reliability
- No architectural restructuring. The only structural addition is `recommend.Library` (the user's songs in the sound score's trait space), used by `presenter.py`; `reason()` and `rank()` take it as an optional argument, so old callers are unchanged.
- Performance: nothing measurable changed on purpose. Upload parsing: a crafted zip under 1 MB used up to 2.5 GB before, about 65 MB now (multi-user backend only). The suite takes about 110 s (was about 107 s); `evaluate.py` about 4 s; building the library for the reasons 0.17 s.
- Reliability: provider-data validation, outage handling, bounded uploads, worker cleanup in tests.

### Files and agents
47 files changed, +2,108 / -177, 29 commits on top of Stage 1.

| Agent | Branch | Work |
|---|---|---|
| Orchestrator (this session) | `stage-2` | plan, registry, review, all merges, independent re-runs |
| Algorithm / backend | `stage2-algorithm` | #5, #7a, #8b |
| Frontend / product | `stage2-frontend` | #8a, vite bump |
| Performance & reliability | `stage2-reliability`, `stage2-reliability2` | #10, #11, N-11 |
| Testing & quality | `stage2-ci` | independent validation, #9, N-4 |

## B. Integration report

| Branch | Reviewed | Integrated | Notes |
|---|---|---|---|
| `stage2-frontend` | yes | yes (c2c454f) | re-ran tsc, vitest, build, audit |
| `stage2-reliability` | yes | yes (585c8d1) | full suite on a throw-away merge first |
| `stage2-algorithm` | yes | yes, **minus #7a code** (d00ba08, 07ea1ab) | tested tree byte-identical to merged tree |
| `stage2-reliability2` | yes | yes (76155ad) | full suite on a throw-away merge first |
| `stage2-ci` | yes | yes (b4f6b97) | it had already merged `stage-2`, so no conflicts |

- Conflicts: none in any merge. Isolation held: separate worktrees, one throw-away Postgres database per agent, the real cache read-only, no Spotify call anywhere.
- Unmerged: #7a code on `stage2-algorithm` commit bde19cb (decision for the owner, section D).
- Orchestrator mistakes, for the record: a first draft of a repeat-run script contained a broad `pkill -f frequency.worker` that could have killed another agent's workers; I caught it before it did and removed it. Later I killed ten orphaned workers of my own by exact PID after matching each to my own test database. My "no workers leaked" statements made with the pattern `python -m frequenc` were unverified (QA-1) and were re-checked with a correct one at the end.

## C. Validation report

All run by the orchestrator on the integrated code unless noted.

| Check | Result |
|---|---|
| Backend suite, final `stage-2` checkout | **207 passed** in 110 s (was 88 at Stage 1) |
| Frontend | tsc clean; vitest **13/13** (was 10); `npm run build` ok; `npm audit` 0 vulnerabilities (was 1 critical) |
| Ruff 0.17.8, rules F, E9, B | all checks passed (76 findings before: 28 unused imports, 24 FastAPI `Depends`, 16 `zip()`, 8 others) |
| `tools/evaluate.py --check` on the real cache | "Baseline unchanged" at every stage |
| Workers after the final run (pattern `frequency.worker`) | 0 |
| QA agent, clean clone, fresh venv, non-superuser database | 207 passed |
| Mutation checks (QA, 16 mutations of the new code) | all 16 caught |
| Dashboard payload, Stage 1 vs now, 4 option sets x 25 picks | only difference: one inserted `like "..." by ... - ...` segment per `reason`; `profile_payload` byte-identical |
| `#5` claim reproduced by orchestrator | scene AUC on newest lists 0.41 to 0.33 when inferred scenes are treated as unknown (worse), as the agent reported |

**Regression findings:** none in shipped code. Failures seen during the session were all environmental: leaked test workers (N-4, fixed), missing dummy Spotify values in a checkout without `.env` (N-6, CI sets them). One timing-sensitive e2e failure remains unexplained (N-5): 11 clean passes against 1 early failure; QA could not reproduce it.

**Not run / not proven:** GitHub has never executed the workflow; no real MusicBrainz outage was observed end to end (faked at the network layer); no run against the production database; the vite dev server was tested through a stub, not with the real dashboard; the upload caps (32 MB per file) are estimates, not checked against a real Spotify export; real cover art was not seen in the visual check (stub data).

## D. Deferred work

| Item | Why | Needs |
|---|---|---|
| #7a deeper pool | acceptance not met (top 25 unchanged within noise) | **Re-run done (section G): not shipped.** Code on branch `stage3-pool`; reopen only on an owner decision |
| #7b Last.fm / ListenBrainz | no key; new provider | owner reads terms (ADR-001) and supplies a key |
| #6 play counts, heard set | owner chose the Spotify API | an extended-history export, if ever |
| #12 feedback | new feature | owner approval |
| #18 export / preview player | new feature | owner approval |
| #14 embeddings spike | ADR-001: Deezer III.8 and Spotify III.14 restrict AI use of their content | legal read first |
| #16 drift | partly: lint removed dead imports; duplicate pre-score and calibration remain; legacy `dashboard/` folder not deleted | small cleanup task |
| #17, P3 #19-#21 | descoped by ADR-001 | none |

## E. Updated findings registry

Full table with evidence in [PLAN.md](PLAN.md) section 7 and 8. Summary:

- **Completed:** #8, #9, #10, #11, N-4, N-11, QA-2 (docs).
- **Partially completed / investigated:** #5 (no fix, cause found), #7 (7a held back).
- **Newly discovered:** N-1 to N-16 and QA-1 to QA-5 in PLAN.md. The ones that matter most:
  - **N-10 / N-13:** scene AUC mostly measures pool composition (87% of tagged candidates are hip hop or trap), and the measurement budget (best 120 per bucket, unknown sound counted as 50) likely works against recent releases.
  - **N-4 / N-5 / QA-1:** test hygiene. Use `grep 'frequency.worker'` on this Mac.
  - **N-15:** other services (Deezer etc.) may abort a run the way MusicBrainz did; only MusicBrainz was audited.
  - **QA-4:** numba is not pinned; a fresh install already differs from the dev venv.
  - **N-17 (new, low):** empty `data/work` and `data/uploads` folders were created at import time during the first baseline run, despite the data-dir setting. No files, so Stage 1's "byte-identical" holds for files; the cause was not traced.
- **P2 re-validated against the new code:** #15 (frozen candidate snapshot with a scoring version) moved from "later" to **first**: scene and connection cannot be judged without it, and #7a could not be accepted without it. #13 (worlds null test) is still untouched and cheap to run on the harness. #14 is blocked by terms. #16 is half done.

## F. Stage 3 handoff

**Core functionality now:** the single-user tool with sound-reason explanations naming your own songs; validated provider data; an outage-tolerant dig; a guarded local dashboard; CI config and a lint gate; an evaluation harness whose baseline is unchanged because no scoring changed.

**Architecture:** unchanged shape; the multi-user backend is still frozen and shares the algorithm modules.

**Performance:** no scoring or pipeline speed change. Remaining opportunities: the measurement budget (N-13), the Deezer request count per dig (relevant if #7a ships), the ReccoBeats 15-per-30-second ceiling.

**Needs hardening:** the e2e kill-takeover test (N-5); `ValueError` swallowed as an outage in `artist_genres.OUTAGE` (QA-3); Deezer and ReccoBeats failure paths (N-15); unpinned numba (QA-4); the first real GitHub run of the workflow; the Vite dev flow needs `FREQUENCY_ALLOWED_ORIGINS` set to start a re-dig.

**Suggested order (steps 1 to 3 done, see G; remaining):** (4) pool recall, the real bottleneck (N-26); (4b) #13 worlds null test; (5) CI first run and fixes; (6) owner decisions on #12, #18 and #7b.

**Rules carried forward:** run `python tools/evaluate.py --check` before and after any scoring change and keep a change only if the intervals move the right way; use `grep 'frequency.worker'` for leftovers; give each parallel agent its own test database.

## G. Follow-up after the report (26-27 Dec 2026)
Owner asked for the three suggested next steps once MusicBrainz was answering. Results:
1. **#15 frozen candidate snapshot: done and integrated** (3977b0c, 90356d2). Version stamps in `cache/candidates_meta.json`, `tools/snapshot_pool.py` (time-split or full digs), `evaluate.py --pool-dir`, `docs/EVALUATION.md`. Suite 236 passed; both baselines unchanged. Instrument limit: only about 1 in 5 holdout songs is in a pool and 2 to 5 get measured, so intervals are wide.
2. **#7a re-run with a real genre step: do not ship.** Time-split digs look much better (top-25 median year 2018 to 2024/2025) but full digs, which match real use, do not (2024 to 2025/2026, share before 2020 0.28 to 0.36 vs 0.20 to 0.36, new digs disagree). Cost +600 to +700 requests and about +2.5 awake minutes per dig. Code stays on branch `stage3-pool`.
3. **N-13 measurement budget: no variant kept.** See PLAN.md N-13 / N-18. Code stays on branch `stage3-budget`.
Net: scoring and the shipped pool are unchanged; what Stage 3 gained is the instrument and the evidence. Next real lever is pool recall (N-26), then the open owner decisions (#12, #18, #7b).

