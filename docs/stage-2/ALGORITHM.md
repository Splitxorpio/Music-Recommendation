# Stage 2 algorithm work: evidence log

Branch `stage2-algorithm`. Each section is one task from `PLAN.md` with what was measured, what shipped and what did not.
Harness numbers come from `python tools/evaluate.py --cache <real cache>` (20 K-means restarts, 1000 bootstrap reps) unless stated.

## T1 / #5 Scene score on newer favourites: no change shipped

**Verified first.** `tools/evaluate.py --check` on the real cache: "Baseline unchanged". Scene AUC on newest lists 0.41 [0.32, 0.50], this-month top 0.35 [0.25, 0.45], random control 0.60.

### Hypothesis 1: inferred scene should be "unknown" (rejected)
113 of the 358 measured candidates get their scene from the library artists that link to them (`scene_inferred`). Treating those as `None` (so `total()` renormalises over sound and connection):

| Holdout | scene AUC now | scene AUC, inferred = None | blend AUC now | blend AUC, inferred = None |
|---|---|---|---|---|
| newest lists only | 0.41 [0.32, 0.50] | 0.33 [0.25, 0.41] | 0.50 | 0.47 |
| this-month top only | 0.35 [0.25, 0.45] | 0.28 [0.19, 0.37] | 0.46 | 0.44 |
| recently played only | 0.53 [0.37, 0.67] | 0.44 [0.31, 0.57] | 0.53 | 0.50 |
| not long-term | 0.49 [0.42, 0.55] | 0.41 [0.34, 0.48] | 0.55 | 0.52 |
| random control | 0.60 | 0.53 | | |

Sound AUC unchanged (it does not read scene). The direction is the opposite of the hypothesis: the borrowed scores are *lower* than own-tag scores (mean 52.8, median 45.9, against 71.2 for tagged candidates), so the borrowing was not inflating candidates; removing them removes the low-scoring negatives and makes the AUC worse. Not shipped.

Product check on the live cache: 6 of the default top 25 carry an inferred scene (shown with "~"); none has scene `None` today. The page already prints "?" for a missing scene, and `total()` handles `None`, so the product would cope, but there is no reason to take the change.

### Where the backwards AUC comes from (diagnosis, newest-lists holdout)
- The pool is built around the user's hip-hop/trap neighbourhood: 213 of the 245 tagged candidates (87%) have a hip hop or trap tag, and they score 71 on average against a genre mix that is 50% hip hop and trap.
- 38 of the 49 holdout songs with tags are hip hop/trap too and score about the same (mean 68). The other 11 (rap rock, pop, rock, other excursions) score 5 on average (median 0) and drag the AUC down.
- So the scene part does what it is built to do (it rewards the dominant genres); the holdout contains excursions the genre mix cannot see, and the pool contains almost nothing but the dominant genres. Like sound AUC, scene AUC against this pool partly measures how the pool was selected, which is why the random control (0.60) is not the same kind of number.

### Hypothesis 2: stronger recency in the genre mix (rejected)
The genre mix is a weighted share of genres per track with the list weights (short 3, medium 2, long 1.5, recent 1.5, saved 1), cut to the top 12. Variants tried by replacing `taste_profile.genre_mix` in a throw-away script (profile, clusters and sound untouched):

| Genre-mix variant | newest lists scene AUC | this-month scene AUC | not long-term scene AUC |
|---|---|---|---|
| shipped | 0.41 [0.32, 0.50] | 0.35 [0.25, 0.45] | 0.49 [0.42, 0.55] |
| short 6, medium 3, long 1, recent 3, saved 0.5 | 0.42 [0.33, 0.51] | 0.36 [0.26, 0.46] | 0.49 [0.42, 0.55] |
| short 3, medium 3, long 0.5, recent 1.5, saved 0.25 | 0.41 [0.32, 0.50] | 0.35 [0.25, 0.46] | 0.49 [0.42, 0.55] |
| short 3, medium 2, long 0, recent 1.5, saved 0 | 0.42 [0.33, 0.51] | 0.36 [0.25, 0.47] | 0.49 [0.42, 0.56] |
| shipped weights, top 30 or all genres kept (not just 12) | 0.41 [0.32, 0.50] | 0.35 [0.25, 0.46] | 0.49 [0.42, 0.55] |

Nothing moves by more than 0.01. The held-out songs are exactly the newest lists, so the reference only differs in how it weights medium, long and saved, and those three agree with each other. Not shipped.

### Hypothesis 3: re-fit the 50/25/25 blend (not supported)
Blend AUC (sound + scene only, as the harness does) as the scene share of the two grows:

| scene share | 0 | 0.1 | 0.2 | 0.33 | 0.5 | 0.75 | 1 |
|---|---|---|---|---|---|---|---|
| newest lists only | 0.56 | 0.55 | 0.52 | 0.50 | 0.47 | 0.45 | 0.37 |
| this-month top only | 0.60 | 0.56 | 0.52 | 0.46 | 0.42 | 0.39 | 0.33 |
| recently played only | 0.48 | 0.49 | 0.51 | 0.53 | 0.55 | 0.55 | 0.45 |
| not long-term | 0.55 | 0.55 | 0.55 | 0.54 | 0.53 | 0.51 | 0.46 |
| random control (mean of 8) | 0.44 | 0.45 | 0.47 | 0.51 | 0.55 | 0.58 | 0.59 |

Less scene helps two newest-song holdouts and hurts the other two and the control; and the sound AUC it would lean on is itself pool-biased. No setting is clearly better, so the weights stay.

### Outcome
No code change. The reading guide in `EVALUATION.md` now says why the scene number is below 0.5 on newer favourites and that no tested change fixes it. Fixing the pool bias needs the frozen candidate snapshot (gap analysis P2 #15) and a pool that is not built only from the dominant genres.

Note on the scripts: ad-hoc scripts that monkeypatch `recommend.score_all` / `taste_profile.genre_mix` and call `tools/evaluate.py`'s functions; they must set `FREQUENCY_CACHE` and `FREQUENCY_N_INIT=20` before importing the modules, otherwise `taste_profile` runs 200 restarts and the sound AUC shifts by up to 0.03 (seen while testing).

## T2 / #7a Deep cuts and new releases

> **Status: NOT integrated.** The code (`candidates.py`, `deezer.py`, `tests/test_candidate_pool.py`) exists only on branch `stage2-algorithm`, commit `bde19cb`. It was held back by the orchestrator on 26 Dec 2026: the evidence below shows a newer *pool* but not a better *top 25* (the two old digs differ from each other by as much as old vs new), the genre step was stubbed in every evidence run, and it adds about 1,200 Deezer requests per dig. The section is kept as the record of what was tried.

### What changed
`candidates.py` took each new artist's three biggest hits (`TOP_PER_NEW_ARTIST = 3`). It now takes three songs per artist by role (`select_songs`, pure and unit-tested in `tests/test_candidate_pool.py`):
- one **hit** (their most popular song),
- one **recent** song: the best-ranked song, credited to the artist, on their newest album, single or EP (compilations ignored; guest appearances ignored),
- one **less-played** song: the best-ranked song beyond their three biggest that is not on those newest releases.
If a role has nothing to offer the slot is filled from the popularity list, so the pool still holds three songs per artist. Each candidate record gains an additive `pool_role` field (`hit`/`recent`/`deep`); `candidates.json` is otherwise unchanged, and old files without it work (presenter and recommend never read it). `deezer.py` only gained a one-day freshness rule for `artist/{id}/albums`. Extra Deezer requests per dig, from the stores in the evidence runs: about 230 album lists, 290 album track lists, 230 top-50 lists and 440 more track details (about +1,200, 2-3 minutes at the 9/s limit). No Spotify call anywhere.

### Evidence (isolated cache copies, Deezer live, MusicBrainz genres stubbed out)
Method: three digs on copies of the real cache (Spotify token deleted from every copy): the old code twice (`old1`, `old2`, independent, fresh Deezer radio each) to measure dig-to-dig noise, and the new code once (`new`) paired with `old1`'s Deezer answers so the same related and radio artists were used (237 close and 69 two-steps-out artists, identical in `old1` and `new`; pool artists in total: 515 in `old1`, 504 in `old2`, 509 in `new`). MusicBrainz returned 503 for every recording search for the whole session, so the genre step was replaced by an empty result for new artists in all three digs; scene scores are therefore on equal, reduced footing. `old1` also hit two MusicBrainz crashes and was resumed (the dig is resumable); 403 refusals on some Deezer clip links make the measured counts differ (old 400 and 360, new 355).

| Measure | old dig 1 | old dig 2 | new |
|---|---|---|---|
| All new-artist songs in the pool: n / median year / share before 2020 / share from 2024 | 825 / 2021 / 0.40 / 0.35 | 820 / 2021 / 0.42 / 0.34 | 853 / **2023** / **0.31** / **0.46** |
| Measured new-artist songs (what can be ranked): median / before 2020 | 2023 / 0.30 | 2024 / 0.25 | 2024 / 0.25 |
| Default top 25: median year / before 2020 / artists | 2018 / 0.52 / 24 | 2025 / 0.32 / 24 | 2025 / 0.40 / 23 |
| Default top 50: median / before 2020 | 2021 / 0.42 | 2024 / 0.32 | 2024 / 0.36 |
| Default top 100: median / before 2020 | 2022 / 0.38 | 2024 / 0.29 | 2024 / 0.34 |
| Sound AUC, newest lists [95% CI] | 0.59 [0.50, 0.67] | 0.57 [0.48, 0.66] | 0.55 [0.46, 0.64] |
| Scene AUC, newest lists [95% CI] | 0.43 [0.34, 0.52] | 0.42 [0.33, 0.51] | 0.42 [0.34, 0.51] |
| Sound / scene AUC, this-month top | 0.65 / 0.37 | 0.63 / 0.36 | 0.61 / 0.36 |
| Sound / scene AUC, not long-term | 0.59 / 0.50 | 0.57 / 0.50 | 0.56 / 0.50 |

### Reading it
- **What the evidence supports:** the pool of new-artist songs is newer. Median year 2021 to 2023, share before 2020 0.41 to 0.31, share from 2024 0.345 to 0.46; the two old digs agree within 0.02 on all three, so this shift is outside dig-to-dig noise. Share of the pool per role: 241 hit, 186 recent, 193 deep, 715 other (known-artist and radio songs).
- **What it does not support:** a change in the picks the user sees. The default top 25's median year ranges 2018 to 2025 across the two *old* digs alone, so the new run's 2025 and 40 % before 2020 are inside the noise. The measured set (the best 120 per bucket by pre-score) is not newer, because recent songs often lack official ReccoBeats values and pre-score treats unknown sound as 50. Whether the user's top 25 gets newer therefore remains **not demonstrated**.
- **AUC:** all intervals overlap heavily with the old digs. Sound AUC is 0.02-0.04 lower than the old digs on every holdout (0.55 against 0.59 and 0.57 on newest lists), a difference about the size of the gap between the two old digs (0.02), so it is not clearly a loss; but it is not clearly nothing, and the sound AUC is pool-biased anyway. Scene AUC is unchanged. Connection and pool recall are not evaluable and nothing is claimed about them.
- `tools/evaluation_baseline.json` is recorded against the real cache and was not touched.

## T3 / #8b Name the nearest library song and the two closest traits

`recommend.reason()` now adds one more " · " segment between the "fits your ... side" part and the "118 BPM, heavy bass" detail:

    Because you play slayr · fits your "dark, produced, bass-heavy" side · like "On Your Own" by Lil Tecca - same bass, same danceability · 118 BPM, heavy bass

- **Still one string**, " · " separated, link part first, then the sound parts; `parts`, `cluster` and `release` are unchanged. The new segment starts with `like "` so a consumer can find it.
- **How:** `recommend.Library` puts the user's own songs (the ones in `profile.track_clusters`, estimates corrected the same way the sound score does) into the same standardised trait space the sound score uses. The nearest song is the one with the smallest root-mean-square gap over the traits both have (at least 6). The two traits are the two smallest gaps among tempo feel, energy, bass, mood, danceability, loudness and amount of rapping, counting a trait for more when it stands out for that library song (gap minus 0.6 times its distance from the user's average). "same" is a gap up to 0.3 library standard deviations, "similar" up to 0.75; beyond that the trait is not named. Acousticness is left out on purpose (clips read it too high; see CLAUDE.md calibration notes).
- **Honest limits:** no claim when the nearest song is farther than 1.0 average standard deviations, when fewer than 6 traits are shared, when the pick has no sound data or when there is no library (the old reason is returned unchanged). On the real library the nearest-song gap is 0.13 to 0.83 (median 0.40), so the cut-off never fires today; it exists for other libraries.
- **Wiring:** `presenter.Data` builds one `Library` and passes it to `rank(..., library=)`; that is the only change outside `recommend.py`. The multi-user API goes through the same presenter, so it gets the phrase too (its tests pass). `rank()` called without a library behaves exactly as before.
- **Verified on the real cache** (no network): 155 picks over five option combinations (default, known songs, far artists, a BPM window, scene-only weights): 155 carry the phrase and 155 name a song that is in the library. `Data` build 0.17 s. Golden payload regenerated: only the `reason` field differs from before. Harness `--check` still reports the baseline unchanged (no scoring changed).
- **Not verified:** how the frontend renders the longer string (the Frontend agent's change); whether "same bass, same danceability" reads as useful to the owner (wording is a judgement call); the traits wording for libraries other than this one.
