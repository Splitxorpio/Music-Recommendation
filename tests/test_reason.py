"""recommend.reason(): the sound part names the nearest library song and the two closest traits (Stage 2, #8b)."""
import numpy as np

import recommend as R

FEATS = ["energy", "danceability", "valence", "acousticness", "speechiness", "instrumentalness", "loudness",
         "tempo_feel", "low_end_share"]
PROFILE = {"cluster_features": FEATS, "scaler": {"mean": [0.5, 0.5, 0.5, 0.3, 0.2, 0.0, -8.0, 110.0, 0.7], "std": [0.2, 0.2, 0.2, 0.2, 0.1, 0.1, 3.0, 20.0, 0.1]},
           "clusters": [{"id": 0, "name": "loud, fast"}], "track_clusters": {"a": {"cluster": 0, "weight": 3}, "b": {"cluster": 0, "weight": 1}}}


def song(name, artist, **over):
    f = {"energy": 0.5, "danceability": 0.5, "valence": 0.5, "acousticness": 0.3, "speechiness": 0.2, "instrumentalness": 0.0,
         "loudness": -8.0, "tempo": 110.0, "liveness": 0.1, **over}
    return {"name": name, "artists": [artist], "sources": ["saved"], "feature_source": "official", "features": f,
            "bass": {"low_end_share": over.get("bass", 0.7)}}


LIB = {"a": song("Loud One", "Band A", energy=0.9, tempo=130.0, bass=0.9), "b": song("Quiet One", "Band B", energy=0.1, tempo=85.0, bass=0.5)}


def cand(**over):
    f = {"energy": 0.88, "danceability": 0.5, "valence": 0.5, "acousticness": 0.3, "speechiness": 0.2, "instrumentalness": 0.0,
         "loudness": -8.0, "tempo": 128.0, **over}
    return {"id": "c1", "title": "T", "artist": "X", "links": [], "cluster": 0, "features": f, "feature_source": "official",
            "bass": {"low_end_share": 0.88}, "mode": "new"}


def lib():
    return R.Library(LIB, PROFILE, calibration={})


def test_names_the_nearest_library_song_and_two_traits():
    text = R.reason(cand(), PROFILE, lib())
    like = [b for b in text.split(" · ") if b.startswith("like ")][0]
    assert like.startswith('like "Loud One" by Band A - ')
    words = like.split(" - ")[1].split(", ")
    assert len(words) == 2 and all(w.startswith(("same ", "similar ")) for w in words)


def test_stays_one_string_with_link_part_first_and_sound_after():
    c = cand()
    c["links"] = [{"via": "Band A", "type": "related", "strength": 1.0}]
    parts = R.reason(c, PROFILE, lib()).split(" · ")
    assert parts[0] == "Because you play Band A"
    assert parts[1] == 'fits your "loud, fast" side'
    assert parts[2].startswith('like "Loud One"')
    assert parts[3].endswith("BPM, heavy bass")


def test_same_versus_similar_wording():
    near = R.like_phrase(cand(), lib())
    assert "same" in near
    off = R.like_phrase(cand(energy=0.7, tempo=120.0), lib())     # energy 1 std from the song: not within "similar" any more
    assert "energy" not in off


def test_no_library_or_no_features_gives_the_old_reason():
    old = R.reason(cand(), PROFILE)
    assert "like " not in old and old == R.reason(cand(), PROFILE, None)
    no_sound = cand(); no_sound["features"] = None
    assert R.like_phrase(no_sound, lib()) is None
    assert R.like_phrase(cand(), R.Library({}, PROFILE, calibration={})) is None


def test_far_away_song_is_not_called_like_anything():
    far = cand(energy=0.0, danceability=0.0, valence=0.0, speechiness=0.0, loudness=-30.0, tempo=60.0)
    far["bass"] = {"low_end_share": 0.1}
    assert R.like_phrase(far, lib()) is None


def test_too_few_shared_traits_means_no_claim():
    sparse = {"a": {**LIB["a"], "features": {"energy": 0.9}, "bass": None}}
    assert R.like_phrase(cand(), R.Library(sparse, PROFILE, calibration={})) is None


def test_only_uses_traits_it_can_say_in_plain_words():
    assert set(R.TRAIT_PHRASES) <= set(FEATS) and "acousticness" not in R.TRAIT_PHRASES
