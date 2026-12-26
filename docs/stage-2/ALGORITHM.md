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
