# Frequency

**A music recommender that listens to the music.**

Most recommenders guess your taste from what other people played. Frequency measures how songs actually sound (tempo, energy, mood, and how heavy the bass hits) and ranks new music against a fingerprint of *your* listening, with a plain-language reason for every pick.

> People who liked X also liked Y tells you what a crowd did. Frequency tells you why *this* song fits *you*.

---

## What makes it different

| Typical recommender | Frequency |
|---|---|
| Learns from what *other people* played (collaborative filtering) | Learns from what the music **sounds like**, measured from the audio itself |
| Matches at a shallow level: genre, popularity | Matches on tempo, energy, mood, acousticness, speechiness **and bass** |
| One blended "taste" | Splits your taste into the **3–4 distinct sides** most people have, and spreads picks across them in proportion to how much you listen to each |
| Black-box ranking | Ranking is a transparent mix of **sound match (50%) · genre scene (25%) · artist connections (25%)**, with **dials** for the weights, BPM range and bass range |
| "Because you listened to…" at best | Every pick explains itself: *Because you play X · fits your "bass-heavy" side · 101 BPM, light bass* |
| Tells you nothing about new or underground releases | Fills gaps in provider data by **analysing 30-second preview clips**, so new and obscure music is still understood |

### The bass signal

Genre tags barely capture the thing people mean when they say a track "hits": the low end. Frequency takes each preview clip, computes its spectrum, and measures the share of energy in **20–60 Hz (sub-bass)** and **60–250 Hz (bass)**, plus how loud that low end is. That number feeds the taste clustering, the scoring, and a live **bass dial** on the page.

---

## Highlights

**Audio coverage.** Official audio data covered 75% of a real 619-song library. Analysing preview clips for the rest took trait coverage to **99.5%**, and bass was measured for **98.4%**. Measured clip bias (acousticness reads +0.09 to +0.13 high, loudness 0.6 to 1.2 dB low) is corrected with cross-validated, versioned calibration.

**Speed, from profiling.** A full analysis went from 60+ minutes to a few minutes by measuring where the time went and designing around the providers' real limits:

- **8.3 minutes** for a full fresh run (3 runs, 8.3 / 8.4 / 8.7 min)
- **under 30 seconds** for a re-run on warm caches
- **0 rate-limit refusals**
- **20 Spotify requests per run**, down from roughly 650

**Reverse-engineered rate limits.** ReccoBeats publishes no limit. Live testing showed 15 units per fixed 30-second window on the provider's own clock, with analyses costing 1 unit and lookups about ⅛, shared. Frequency books its requests into those windows and stays inside the allowance. It never rotates IPs, accounts or keys to get around a limit.

**Production backend.** A multi-user version on PostgreSQL:

- **Tenant isolation enforced by the database** (row-level security), so a forgotten `WHERE` can't leak another person's data
- **A crash-resistant job queue**: leases, fencing, idempotency, round-robin fairness. A worker killed mid-run is replaced by another, and at most the analysis in flight repeats
- **One shared provider allowance across all processes**, coordinated in PostgreSQL
- **Each song measured once for everyone**: two users who share a song trigger one analysis
- **Accounts and security**: scrypt passwords, HttpOnly session cookies, CSRF protection, Fernet-encrypted provider tokens that are never returned by the API
- **Three listening sources**: Spotify (OAuth), Last.fm, and your own Spotify history export
- **Versioned calibration** with held-out validation and rollback, and no extrapolation outside the range it learned

**Measured.** On the test machine (PostgreSQL 17, local):

| | |
|---|---|
| Job queue | 939 jobs/s across 4 processes |
| Shared quota scheduler | 4,668 bookings/s |
| API | 487 req/s with 25 concurrent users; recommendations p50 31 ms, p95 50 ms |
| Tests | 69 backend (including real multi-process and crash-recovery tests against fake providers) and 10 frontend |

**Behaviour-preserving refactors.** The original single-user dashboard and taste profile were refactored for the multi-user version. A golden test (generated from the pre-refactor code) proves the output is byte-identical.

---

## How it works

```
 listening history ─▶ resolve songs ─▶ measure ─▶ taste fingerprint ─▶ candidates ─▶ rank ─▶ dashboard
 Spotify · Last.fm      to canonical     official numbers     weighted, split      related artists,   sound ·       React page
 · history upload       tracks (ISRC)    + clip analysis      into sub-tastes      radio, top songs   scene ·       with dials
                                         + bass spectrum      (K-means)                               connections
```

1. **Gather** a listener's top tracks, recent plays and saved songs.
2. **Measure** each song: official audio features where they exist, otherwise ReccoBeats analysis of a 30-second Deezer or iTunes preview, plus the bass spectrum with librosa.
3. **Fingerprint** the listening, weighting recent favourites more, and cluster it into sub-tastes.
4. **Discover** candidates from scene-aware related artists, artist radio, collaborators (MusicBrainz) and top songs.
5. **Rank** each candidate against the nearest sub-taste, the listener's genre mix and how strongly their own artists link to it. Then pick a varied list.

Data comes from Spotify, ReccoBeats, Deezer, MusicBrainz, iTunes and Last.fm.

---

## Run it

Requirements: macOS or Linux, Python 3.14, Node.js, PostgreSQL 17.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env                      # fill in your keys (see below)
cd frontend && npm ci && npm run build && cd ..
```

**Single-user dashboard** (your own Spotify login, no database):

```bash
.venv/bin/python dashboard.py             # http://127.0.0.1:8050
```

**Working on the page** (live reload): start the dashboard with your page's address allowed, then the dev server. Without the variable the page loads but starting a re-dig is refused with a 403, because the dashboard only accepts requests from its own page.

```bash
FREQUENCY_ALLOWED_ORIGINS=http://127.0.0.1:5173 .venv/bin/python dashboard.py
cd frontend && npm run dev                # http://127.0.0.1:5173 (use the port Vite prints)
```

**Multi-user server** (accounts, queue, shared measurements): see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

```bash
.venv/bin/python -m frequency.cli migrate
.venv/bin/python -m frequency.api          # http://127.0.0.1:8060
.venv/bin/python -m frequency.worker       # run one or more
```

**Keys** (all optional except Spotify for the single-user tool): a Spotify developer app (client id and secret; register the redirect addresses in `.env.example`), and a free Last.fm API key. ReccoBeats, Deezer, MusicBrainz and iTunes need no key.

**Tests** use a disposable database and fake providers, and never touch a real music service:

```bash
.venv/bin/python -m pytest -q tests
cd frontend && npm test
```

---

## Documentation

- [Architecture](docs/ARCHITECTURE.md): data model, tenant isolation, jobs, quota, calibration, security
- [Capacity report](docs/CAPACITY.md): costs and scenarios
- [Runbook](docs/RUNBOOK.md): operating, debugging, secrets, backups
- [Deployment](docs/DEPLOYMENT.md): running it on a Mac for your local network

## Privacy

Frequency stores only what it needs to recommend music: your listening counts and the measurements of the songs. Provider tokens are encrypted at rest. Uploaded history files are encrypted, read once for the run, then deleted. You can export or delete everything stored about you from your account. Calibration uses your library only if you opt in, and withdrawing removes it.
