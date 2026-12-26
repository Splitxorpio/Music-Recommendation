# Decisions

Short records of choices that shape the project. Newest first. Status is one of Proposed, Accepted, Superseded.

## ADR-001: Who is Frequency for? (personal tool vs public service)

**Status: Accepted, 26 December 2026. Decided by the owner: option 1, personal tool.** Nothing below is legal advice; get a proper read before anyone else uses the service.

### Why now
The gap analysis found that the public-use direction (recorded earlier as "provider-agnostic public use") was chosen before anyone read the providers' terms. Clauses below were re-read from the providers' own pages on 25 Dec 2026.

### What the providers' terms say
| Provider | Clause | What it says (quoted, shortened) | Touches |
|---|---|---|---|
| Spotify Developer Policy (effective 7 Jan 2027) | III.13 | "Do not analyze the Spotify Content or the Spotify Service for any purpose, including without limitation … building profiles of users" | Building taste profiles from Spotify listening data |
| Spotify Developer Policy | III.14 / Terms IV.2.1.1 | no using Spotify Content "to train a machine learning or AI model" | Any future embedding/learning on Spotify-derived data |
| Spotify Developer Policy | III.10 / Terms III.1.1 | "Spotify is for personal, non-commercial use" / "private personal use" | Public service |
| Spotify Policy I.1.2, Terms V.8 | | delete a user's Spotify personal data "within five (5) days of disconnection" | Account/disconnect handling (gap S-5: deletion is incomplete today) |
| Deezer API Terms (updated 27 Oct 2026) | III.1 | use limited to "private, personal and non-commercial" purposes | Public service |
| Deezer | III.3 | access to sound recordings "only authorised through the Deezer Widget" | Downloading 30 s clips to measure bass/traits |
| Deezer | III.4 | no "separate database" and no "local copy of any Content" | provider_cache, cached clips, shared catalogue |
| Deezer | III.8 | no use of Content "in connection with any artificial intelligence systems"; no text or data mining | Candidate analysis, any embedding work |
| MusicBrainz | genre data licence | CC BY-NC-SA (per the gap analysis; not re-verified) | Commercial use |
| ReccoBeats | none published | operator unknown to terms; unofficial API | Single point of failure (A-6) |

Not verified: Spotify's Web API pages (development-mode user cap of 5, per the gap analysis), the part of the Spotify Terms beyond section V, MusicBrainz and Last.fm terms.

### Options
1. **Personal tool (CHOSEN).** The owner and at most a few people they know, non-commercial, run locally. Fits the "private, personal, non-commercial" wording of both Spotify and Deezer and the 5-user development tier. The `frequency/` multi-user backend is frozen (kept, tested, not extended). Remaining Spotify III.13/III.14 and Deezer III.3/III.4/III.8 questions still apply to the owner's own use and should be read by someone qualified, but the exposure is the owner's own.
2. **Public service.** Needs provider approval or different data sources (for example listening history uploads plus open data), removal of Deezer clip downloading and cached Deezer content, no AI/ML on provider content, Spotify extended quota (not available to small apps), and a deletion process. Large rework; the current data path is not compatible.
3. **Hybrid.** Personal tool using Spotify/Deezer, plus a public mode that only accepts history uploads and uses open sources. Smallest compliant public path; still needs a candidate source that is not Deezer.

### Consequences of doing nothing
Option 2 by default, running on a data path the terms appear to forbid, with the new Spotify policy binding from 7 January 2027.

### Decision
**Option 1, personal tool.** Chosen by the owner on 26 Dec 2026, ahead of the Spotify policy's 7 Jan 2027 effective date.

What this means in practice:
- Frequency is run by the owner for themselves and at most a few people they know (Spotify development mode allows 5), non-commercially. It is not offered to the public.
- Sign-ups are closed by default (`FREQUENCY_ALLOW_SIGNUP` now defaults to 0). Accounts are created with the CLI.
- The multi-user backend in `frequency/` is frozen: kept and tested so nothing is lost, but no new multi-tenant or scale work (the P3 items: throughput at scale, database at scale, tenant hardening). Fixes for bugs and for anything the single-user path shares are still fine.
- The single-user tool and its algorithm modules (`taste_profile`, `candidates`, `recommend`, `calibrate`) are the product. Stage 2 work targets them.
- Revisit this record before: adding any user outside the owner's circle, charging for anything, publishing the page on the internet, or training/embedding on Deezer or Spotify content.
- Open questions that still apply to the owner's own use and should be read by someone qualified: Spotify Policy III.13 (profiling) and III.14 (ML on Spotify content), and Deezer III.3/III.4/III.8 (clips, local copies, AI use). Keeping clips is already off by default (`FREQUENCY_KEEP_CLIPS=0`).
