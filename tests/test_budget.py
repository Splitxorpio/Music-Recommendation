"""candidates.choose(): the stage-2 measurement budget variants (N-13 / N-18). The baseline must pick exactly what
the old inline code picked; each variant has a known answer on a small synthetic pool."""
import random
from collections import defaultdict

import pytest

import candidates
from recommend import total


def pool(n_new=50, n_known=30, seed=1):
    rng = random.Random(seed)
    cands, scored = {}, {}
    for i in range(n_new + n_known):
        cid = f"dz{i}"
        mode = "new" if i < n_new else "known"
        year = rng.choice([2015, 2018, 2023, 2024, 2025])
        c = {"id": cid, "mode": mode, "hop": 1 if i % 4 else 2, "artist": f"A{i % 12}", "release_date": f"{year}-06-01"}
        sound = None if year >= 2023 and rng.random() < .6 else float(rng.randint(30, 90))   # recent songs often lack official values
        cands[cid] = c
        scored[cid] = {**c, "parts": {"sound": sound, "scene": None, "connection": float(rng.randint(0, 100))}}
    return cands, scored


def old_inline_rule(cands, scored, per_bucket):
    """The code stage2() had before the variants existed, copied verbatim."""
    def pre(c):
        p = dict(scored[c["id"]]["parts"])
        if p["sound"] is None:
            p["sound"] = 50
        return total(p, {"sound": 0.5, "connection": 0.5})
    buckets = defaultdict(list)
    for c in cands.values():
        buckets["known" if c["mode"] == "known" else f"new-hop{c['hop']}"].append(c)
    chosen = []
    for items in buckets.values():
        items.sort(key=lambda c: -pre(c))
        chosen += items[:per_bucket]
    return chosen


def test_the_baseline_picks_exactly_what_the_old_code_picked(monkeypatch):
    monkeypatch.setattr(candidates, "STAGE2_PER_BUCKET", 9)
    cands, scored = pool()
    assert [c["id"] for c in candidates.choose(cands, scored, "baseline")] == \
           [c["id"] for c in old_inline_rule(dict(cands), scored, 9)]


def test_the_default_is_the_baseline(monkeypatch):
    monkeypatch.setattr(candidates, "STAGE2_PER_BUCKET", 9)
    cands, scored = pool()
    assert candidates.BUDGET_VARIANT == "baseline"
    assert [c["id"] for c in candidates.choose(cands, scored)] == [c["id"] for c in candidates.choose(cands, scored, "baseline")]


def test_a_bigger_budget_contains_the_baseline_choice(monkeypatch):
    monkeypatch.setattr(candidates, "STAGE2_PER_BUCKET", 9)
    monkeypatch.setattr(candidates, "BIGGER_BUDGET", 14)
    cands, scored = pool()
    base = {c["id"] for c in candidates.choose(cands, scored, "baseline")}
    big = {c["id"] for c in candidates.choose(cands, scored, "v3_bigger")}
    assert base < big and len(big) > len(base)


def test_reserved_slots_keep_the_budget_and_favour_recent_releases(monkeypatch):
    monkeypatch.setattr(candidates, "STAGE2_PER_BUCKET", 10)
    cands, scored = pool(n_new=60, n_known=0)
    base = candidates.choose(cands, scored, "baseline")
    res = candidates.choose(cands, scored, "v2_reserved", today="2026-12-26")
    assert len(res) == len(base)                                   # same budget per bucket
    recent = lambda ch: sum(c["release_date"] >= "2024-12-26" for c in ch)    # noqa: E731
    assert recent(res) >= recent(base)
    by_bucket = defaultdict(list)
    for c in res:
        by_bucket[(c["mode"], c["hop"])].append(c)
    for items in by_bucket.values():                               # the 2 reserved slots per bucket of 10 are recent songs
        assert sum(c["release_date"] >= "2024-12-26" for c in items) >= min(2, len(items))
    assert len({c["id"] for c in res}) == len(res)                 # nobody twice


def test_reserved_slots_fall_back_to_the_baseline_order_when_there_are_no_recent_songs(monkeypatch):
    monkeypatch.setattr(candidates, "STAGE2_PER_BUCKET", 6)
    cands, scored = pool(n_new=30, n_known=0)
    for c in cands.values():
        c["release_date"] = "2015-01-01"
    assert [c["id"] for c in candidates.choose(cands, scored, "v2_reserved", today="2026-12-26")] == \
           [c["id"] for c in candidates.choose(cands, scored, "baseline")]


def test_the_prior_ranks_an_unknown_sound_by_its_artist_mates(monkeypatch):
    monkeypatch.setattr(candidates, "STAGE2_PER_BUCKET", 1)
    cands = {"a": {"id": "a", "mode": "new", "hop": 1, "artist": "X"}, "b": {"id": "b", "mode": "new", "hop": 1, "artist": "X"},
             "c": {"id": "c", "mode": "new", "hop": 1, "artist": "Y"}}
    parts = lambda s: {"sound": s, "scene": None, "connection": 40.0}          # noqa: E731
    scored = {"a": {**cands["a"], "parts": parts(90.0)}, "b": {**cands["b"], "parts": parts(None)},
              "c": {**cands["c"], "parts": parts(60.0)}}
    assert candidates.choose({"b": cands["b"], "c": cands["c"], "a": cands["a"]}, scored, "baseline")[0]["id"] == "a"
    # baseline: the unknown counts 50 and loses to c (60). v1: it counts as its artist-mate's 90 and beats c.
    cs = {k: dict(v) for k, v in cands.items()}
    scored2 = {"b": {**cs["b"], "parts": parts(None)}, "c": {**cs["c"], "parts": parts(60.0)},
               "a2": {**cs["a"], "id": "a2", "artist": "X", "parts": parts(90.0)}}
    only = {"b": cs["b"], "c": cs["c"]}
    assert candidates.choose(only, scored2, "baseline")[0]["id"] == "c"
    assert candidates.choose(only, scored2, "v1_prior")[0]["id"] == "b"


def test_the_prior_without_artist_mates_is_the_mean_of_every_known_sound(monkeypatch):
    monkeypatch.setattr(candidates, "STAGE2_PER_BUCKET", 1)
    parts = lambda s: {"sound": s, "scene": None, "connection": 40.0}          # noqa: E731
    cs = {k: {"id": k, "mode": "new", "hop": 1, "artist": k} for k in "uvw"}
    scored = {"u": {**cs["u"], "parts": parts(None)}, "v": {**cs["v"], "parts": parts(70.0)}, "w": {**cs["w"], "parts": parts(90.0)}}
    only = {"u": cs["u"], "v": cs["v"]}
    assert candidates.choose(only, scored, "baseline")[0]["id"] == "v"          # 50 < 70
    assert candidates.choose(only, scored, "v1_prior")[0]["id"] == "u"          # mean(70, 90) = 80 > 70


def test_an_unknown_variant_is_refused():
    with pytest.raises(ValueError):
        candidates.choose({}, {}, "nonsense")


def test_the_variant_is_stamped_into_the_sidecar(monkeypatch, tmp_path):
    monkeypatch.setattr(candidates, "CACHE", tmp_path)
    monkeypatch.setattr(candidates, "BUDGET_VARIANT", "v2_reserved")
    assert candidates.pool_meta({})["budget_variant"] == "v2_reserved" and candidates.pool_meta({})["gen_version"] == candidates.GEN_VERSION
