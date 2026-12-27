"""candidates.select_songs: which of a new artist's songs get auditioned (Stage 2, finding #7a)."""
import candidates as C


def song(i, title, rank, album=None, artist=7):
    return {"id": i, "title": title, "rank": rank, "album": {"id": album} if album else None, "artist": {"id": artist, "name": "A"}}


TOP = [song(1, "Hit One", 900, 10), song(2, "Hit Two", 800, 10), song(3, "Hit Three", 700, 11),
       song(4, "Fourth", 500, 12), song(5, "Fifth", 400, 12), song(6, "Sixth", 300, 13)]
RELEASES = [{"id": 20, "release_date": "2026-03-01", "record_type": "single"},
            {"id": 21, "release_date": "2019-01-01", "record_type": "album"},
            {"id": 22, "release_date": "2026-09-09", "record_type": "ep"}]
TRACKS = {22: [song(30, "New EP Lead", 120, artist=7), song(31, "New EP Other", 40, artist=7), song(32, "Guest Spot", 999, artist=99)],
          20: [song(33, "Spring Single", 200, artist=7)]}


def pick(top=TOP, releases=RELEASES, tracks=TRACKS, artist_id=7):
    return C.select_songs(top, releases, lambda r: tracks.get(r["id"]), artist_id)


def test_one_hit_one_recent_one_less_played():
    got = pick()
    assert [(s["title"], role) for s, role in got] == [("Hit One", "hit"), ("New EP Lead", "recent"), ("Fourth", "deep")]
    assert len(got) == C.TOP_PER_NEW_ARTIST


def test_recent_song_comes_from_the_newest_release_and_is_credited_to_the_artist():
    songs = {s["title"] for s, _ in pick()}
    assert "New EP Lead" in songs                      # EP of 2026-09 beats the 2026-03 single
    assert "Guest Spot" not in songs                   # best-ranked on that EP but someone else's song


def test_less_played_song_is_not_one_of_the_three_biggest_nor_from_a_new_release():
    top = TOP[:3] + [song(4, "On The New EP", 500, 22), song(5, "Fifth", 400, 12)]
    got = dict((role, s["title"]) for s, role in pick(top=top))
    assert got["deep"] == "Fifth"


def test_no_release_data_falls_back_to_the_biggest_songs():
    got = pick(releases=[], tracks={})
    assert [role for _, role in got].count("recent") == 0
    assert [s["title"] for s, _ in got] == ["Hit One", "Fourth", "Hit Two"]      # hit, deep, then fill from the top


def test_failed_lookups_and_short_catalogues_do_not_crash():
    assert pick(top=None, releases=None) == []
    only = [song(1, "Only Song", 10, 5)]
    assert [s["title"] for s, _ in pick(top=only, releases=[{"id": 20, "release_date": "2026-03-01"}], tracks={20: None})] == ["Only Song"]


def test_same_title_is_never_picked_twice_and_compilations_are_ignored():
    rel = [{"id": 20, "release_date": "2026-03-01", "record_type": "compile"}, {"id": 22, "release_date": "2026-01-01", "record_type": "single"}]
    tracks = {20: [song(40, "Greatest", 999)], 22: [song(41, "hit one", 50), song(42, "Real Recent", 40)]}
    got = pick(releases=rel, tracks=tracks)
    titles = [s["title"] for s, _ in got]
    assert len(titles) == len({t.lower() for t in titles})
    assert "Greatest" not in titles and "Real Recent" in titles


def test_recent_song_carries_its_release_so_the_cover_and_date_are_known():
    got = {role: s for s, role in pick()}
    assert got["recent"]["album"]["id"] == 22
