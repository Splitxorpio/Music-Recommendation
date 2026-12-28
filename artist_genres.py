"""Genres for every artist in the library, from MusicBrainz (Spotify no longer returns genres).

Each artist is resolved exactly through their tracks' ISRCs (ISRC -> recording -> credited artists
with MBIDs), so same-name artists can't be confused; exact-name search is the last resort.

Batched: MusicBrainz's search answers ~20 ISRCs, or 100 artists' tags, per request (it allows ~1
request/second, so request count is what matters). A MusicBrainz genre is a tag on its curated
genre list, so filtering batched tags by that list gives the same genres as per-artist lookups
(verified on this library: 222/222 identical).

Reads cache/tracks.json, cache/features.json, cache/isrc.json.
Writes cache/artist_mbids.json (name -> mbid) and cache/artist_genres.json (name -> {genre: count}).
Resumable.
"""
import json
import re
import threading
import time

import requests

import net
import progress as P

from config import CACHE
MB = "https://musicbrainz.org/ws/2"
ISRC_BATCH, ARTIST_BATCH = 20, 100


def load(name, default):
    p = CACHE / name
    return json.loads(p.read_text()) if p.exists() else default


def save(name, obj):
    """Atomic write: stages run side by side, so a reader must never see a half-written file."""
    tmp = CACHE / f".{name}.tmp"
    tmp.write_text(json.dumps(obj, indent=1))
    tmp.replace(CACHE / name)


def key(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


def mb_get(path, params):
    r = net.get("musicbrainz", f"{MB}/{path}", params={**params, "fmt": "json"})
    if r.status_code == 404:
        return None
    r.raise_for_status()
    try:
        return r.json()
    except ValueError as ex:                           # an error page or a cut-off body: an outage, not a bug
        raise requests.exceptions.JSONDecodeError(str(ex), "", 0) from ex


# ── MusicBrainz being down must not end the run ──
# net.py has already retried a request by the time it raises. mb_try turns "MusicBrainz didn't answer" (503 after
# the retries, connection reset, timeout, a long Retry-After, an unreadable body) into ok=False, which callers treat
# as "don't know", never as "no such artist": nothing is remembered as unknown, no empty-genres marker is written, so
# the next run asks again. After MB_GIVE_UP failures in a row it stops asking for MB_PAUSE_S (each failed request
# costs several seconds of retries) and every lookup in between is skipped the same way; then one request is let
# through, and a single further failure closes it again (so a long-running worker recovers by itself).
MB_GIVE_UP = 3
MB_PAUSE_S = 300                                       # the longest pause
# The first pause is short, so a brief blip costs seconds, not minutes (N-20); each pause that fails again is longer,
# up to MB_PAUSE_S. A request that gets through resets it.
MB_PAUSE_LADDER = (30, 60, 120, MB_PAUSE_S)
_state = {"fails": 0, "down_until": 0.0, "trips": 0, "warned": set(), "affected": {}}
_slock = threading.Lock()
# Deliberately not ValueError: a bug in our own code that raises one would be reported as "MusicBrainz is down"
# (QA-3). An unreadable body is turned into a RequestException in mb_get instead.
OUTAGE = (requests.RequestException, net.ServicePaused)


def reset_run_state():
    """Forget this run's outage bookkeeping (a new run, or a test)."""
    with _slock:
        _state.update(fails=0, down_until=0.0, trips=0, warned=set(), affected={})


def _is_down():
    with _slock:
        return time.monotonic() < _state["down_until"]


def pause_remaining():
    """Seconds until MusicBrainz is asked again (0 when it isn't paused)."""
    with _slock:
        return max(0.0, _state["down_until"] - time.monotonic())


def _count_failure(ex):
    with _slock:
        _state["fails"] += 1
        if _state["fails"] >= MB_GIVE_UP:
            pause = MB_PAUSE_LADDER[min(_state["trips"], len(MB_PAUSE_LADDER) - 1)]
            _state["trips"] += 1
            _state["down_until"] = time.monotonic() + pause
            _state["fails"] = MB_GIVE_UP - 1                   # after the pause one failure is enough to close it again
            print(f"[musicbrainz] requests keep failing ({type(ex).__name__}); skipping MusicBrainz for "
                  f"{pause} seconds")


def mb_try(path, params):
    """(data, ok). ok=False: MusicBrainz didn't answer. data=None with ok=True: it answered 'not found'."""
    if _is_down():
        return None, False
    try:
        data = mb_get(path, params)
    except OUTAGE as ex:
        _count_failure(ex)
        return None, False
    with _slock:
        _state["fails"] = 0
        _state["trips"] = 0
    return data, True


_WORDS = {"genres": "Some artists have no genres in this run",
          "connections": "Some artists' connections are missing from this run"}


def note_outage(kind, names):
    """Record that these artists could not be looked up (kind: 'genres' or 'connections'): one plain-language
    warning per run for the margin and the log, and a count for the run report."""
    names = set(names)
    with _slock:
        seen = _state["affected"].setdefault(kind, set())
        new = names - seen
        seen |= names
        first = kind not in _state["warned"]
        _state["warned"].add(kind)
        total = len(seen)
    if new:
        net.degraded(kind, len(new))
    if names:
        text = (f"{_WORDS[kind]}: MusicBrainz isn't answering. Everything else carried on, "
                f"and the next run will ask again ({total} so far).")
        if first:
            print(f"[musicbrainz] WARNING: {text}")
        P.fact(text, key=f"mb_{kind}_degraded")


def outage_count(kind="genres"):
    with _slock:
        return len(_state["affected"].get(kind, ()))


def _credit_match(names, credits, mbids):
    for credit in credits:
        a = credit["artist"]
        for name in names:
            if name not in mbids and key(name) in (key(a["name"]), key(credit.get("name", ""))):
                mbids[name] = a["id"]


def resolve_isrcs(items, mbids, report=True, failed=None):
    """items: [(artist names, isrc)]. Resolves names -> MBIDs in batches; returns names still unknown.
    If `failed` (a set) is given, names whose batch MusicBrainz didn't answer are added to it: those are
    "couldn't ask", not "not found", and are still in the returned set."""
    todo = [(names, code) for names, code in items if code and any(n not in mbids for n in names)]
    codes = sorted({c for _, c in todo})
    lost = set()
    for k in range(0, len(codes), ISRC_BATCH):
        chunk = codes[k:k + ISRC_BATCH]
        data, ok = mb_try("recording", {"query": "isrc:(" + " OR ".join(chunk) + ")", "limit": 100})
        if not ok:
            lost |= {n for names, code in todo if code in chunk for n in names}
            continue
        data = data or {}
        by_code = {}
        for rec in data.get("recordings", []):
            for c in rec.get("isrcs", []):
                by_code.setdefault(c, []).append(rec.get("artist-credit", []))
        for names, code in todo:
            for credits in by_code.get(code, [])[:3]:
                _credit_match(names, credits, mbids)
        if report:
            P.tick(len(mbids), now=f"asking who made {min(k + ISRC_BATCH, len(codes))} of {len(codes)} recordings")
    lost = {n for n in lost if n not in mbids}          # another batch may have found them
    if failed is not None:
        failed |= lost                                  # the caller may still recover them, and reports what's left
    elif lost:
        note_outage("genres", lost)
    return {n for names, _ in todo for n in names if n not in mbids}


def resolve_mbids(tracks, isrcs):
    """name -> mbid for every artist in `tracks`."""
    mbids = load("artist_mbids.json", {})
    tried = set(load("isrc_tried.json", []))
    wanted = {a for t in tracks.values() for a in t["artists"]}
    print(f"[resolve] {len(wanted - set(mbids))} of {len(wanted)} artists unresolved")
    P.stage("genres", total=len(wanted), label="artists identified")
    failed = set()
    missing = resolve_isrcs([(t["artists"], isrcs.get(i)) for i, t in tracks.items()], mbids, failed=failed)
    save("artist_mbids.json", mbids)

    # Search index misses: look those few ISRCs up one by one (one per still-missing artist).
    for name in sorted(missing):
        for i, t in tracks.items():
            code = isrcs.get(i)
            if name in mbids or name not in t["artists"] or not code or code in tried:
                continue
            data, ok = mb_try(f"isrc/{code}", {"inc": "artist-credits"})
            if not ok:                                  # couldn't ask: don't count this ISRC as tried
                failed.add(name)
                break
            tried.add(code)
            for rec in (data or {}).get("recordings", [])[:3]:
                _credit_match(t["artists"], rec.get("artist-credit", []), mbids)
            break
    save("isrc_tried.json", sorted(tried))

    # Last resort: exact-name search, only accepting a perfect, unambiguous match. Names MusicBrainz
    # doesn't know are remembered for a week, so re-digs don't ask again.
    unknown = load("artist_unknown.json", {})
    todo = []
    for name in sorted(wanted - set(mbids)):
        if time.time() - unknown.get(name, 0) < 7 * 86400:
            net.cache_hit("mb_unknown_artists")
        else:
            todo.append(name)
    for name, mbid in search_names(todo, failed=failed).items():     # (names it couldn't ask about aren't in the answer)
        if mbid:
            mbids[name] = mbid
        elif name not in failed:                                     # an earlier lookup of this artist failed: not a
            unknown[name] = time.time()                              # real "MusicBrainz has no such artist" answer
    save("artist_mbids.json", mbids)
    save("artist_unknown.json", unknown)
    note_outage("genres", {n for n in failed if n not in mbids})
    print(f"[resolve] {len(mbids)}/{len(wanted)} artists resolved")
    return mbids


NAME_BATCH = 20


def _lucene(name):
    return '"' + re.sub(r'([\\"])', r"\\\1", name) + '"'


def search_names(names, failed=None):
    """Exact-name search, NAME_BATCH names per request. A name resolves only when exactly one returned
    artist matches it exactly (normalised), so ambiguous names stay unresolved. {name: mbid or None}.
    A batch MusicBrainz didn't answer is left out of the result (not None) and its names go into `failed`."""
    out = {}
    for k in range(0, len(names), NAME_BATCH):
        chunk = names[k:k + NAME_BATCH]
        data, ok = mb_try("artist", {"query": "artist:(" + " OR ".join(_lucene(n) for n in chunk) + ")", "limit": 100})
        if not ok:
            if failed is not None:
                failed.update(chunk)
            else:
                note_outage("genres", chunk)
            continue
        data = data or {}
        found = data.get("artists", [])
        for n in chunk:
            hits = {a["id"] for a in found if key(a["name"]) == key(n)}
            out[n] = hits.pop() if len(hits) == 1 else None
    return out


_vocab = None
VOCAB_DAYS = 30


def genre_vocabulary():
    """MusicBrainz's curated genre list (~2,200 names). Kept for VOCAB_DAYS; it changes slowly."""
    global _vocab
    if _vocab is None:
        rec = load("mb_genre_vocabulary.json", None)
        if rec and time.time() - rec["t"] < VOCAB_DAYS * 86400:
            net.cache_hit("mb_genre_vocabulary")
            _vocab = set(rec["v"])
        else:
            r = net.get("musicbrainz", f"{MB}/genre/all", params={"fmt": "txt"})
            r.raise_for_status()
            _vocab = {g.strip() for g in r.text.splitlines() if g.strip()}
            save("mb_genre_vocabulary.json", {"t": time.time(), "v": sorted(_vocab)})
    return _vocab


def genres_for(name_to_mbid, genres, report=True, failed=None):
    """Fill genres[name] for every name not already known, 100 artists per request. If MusicBrainz doesn't
    answer, those names are left out of `genres` (and added to `failed`), so a later run asks again."""
    todo = [n for n in name_to_mbid if n not in genres]
    if not todo:
        net.cache_hit("genres", True)
        return genres

    def lost(names):
        if failed is not None:
            failed.update(names)                       # the caller reports what's left
        else:
            note_outage("genres", names)
    try:
        vocab = None if _is_down() else genre_vocabulary()
    except OUTAGE as ex:
        _count_failure(ex)
        vocab = None
    if vocab is None:
        lost(todo)
        return genres
    for k in range(0, len(todo), ARTIST_BATCH):
        chunk = todo[k:k + ARTIST_BATCH]
        data, ok = mb_try("artist", {"query": " OR ".join(f"arid:{name_to_mbid[n]}" for n in chunk), "limit": 100})
        if not ok:
            lost(chunk)
            continue
        data = data or {}
        tags = {a["id"]: a.get("tags", []) for a in data.get("artists", [])}
        for n in chunk:
            t = tags.get(name_to_mbid[n], [])
            g = {x["name"]: x["count"] for x in t if x["name"] in vocab and x.get("count", 0) > 0}
            genres[n] = g or {x["name"]: x["count"] for x in t if x.get("count", 0) > 0}   # tags as a fallback
            if genres[n]:
                top = [x for x, _ in sorted(genres[n].items(), key=lambda x: -x[1])[:3]]
                P.fact(f"{n}: {' / '.join(top)}", key="clerk")
        if report:
            P.tick(min(k + ARTIST_BATCH, len(todo)), len(todo), label="artists described")
    return genres


def fetch_genres(mbids):
    genres = load("artist_genres.json", {})
    print(f"[genres] {sum(1 for n in mbids if n not in genres)} artists to fetch")
    genres_for(mbids, genres)
    save("artist_genres.json", genres)
    return genres


def main():
    tracks = load("tracks.json", {})                   # (not enriched.json, so this can run alongside the clip stage)
    isrcs = {i: f["isrc"] for i, f in load("features.json", {}).items() if f.get("isrc")}
    isrcs.update({i: c for i, c in load("isrc.json", {}).items() if c})
    mbids = resolve_mbids(tracks, isrcs)
    genres = fetch_genres(mbids)
    with_g = sum(1 for g in genres.values() if g)
    print(f"\n{with_g}/{len({a for t in tracks.values() for a in t['artists']})} artists have genres")
    if outage_count():
        print(f"[genres] PARTIAL: MusicBrainz didn't answer for {outage_count()} artists; the next run will ask again")
    P.fact(f"The clerks knew {with_g} of your artists")
    P.finish("genres")


if __name__ == "__main__":
    main()
