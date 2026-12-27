"""SCORING_VERSION / GEN_VERSION and the cache/candidates_meta.json sidecar (finding #15)."""
import json
from collections import defaultdict

import candidates
import net
import recommend


def _point_cache(monkeypatch, tmp_path):
    monkeypatch.setattr(candidates, "CACHE", tmp_path)
    monkeypatch.setattr(candidates, "_dig", {"date": None})
    monkeypatch.setattr(net, "_degraded", defaultdict(int))


def test_versions_are_plain_integers():
    assert isinstance(recommend.SCORING_VERSION, int) and recommend.SCORING_VERSION >= 1
    assert isinstance(candidates.GEN_VERSION, int) and candidates.GEN_VERSION >= 1


def test_every_write_of_the_pool_writes_a_stamp_and_keeps_the_pool_format(monkeypatch, tmp_path):
    _point_cache(monkeypatch, tmp_path)
    pool = {"dz1": {"id": "dz1", "measured": True}, "dz2": {"id": "dz2"}}
    candidates._dig["date"] = "2026-12-26"
    net.degraded("genres", 3)
    net.degraded("connections", 1)
    candidates.save_candidates(pool)
    assert json.loads((tmp_path / "candidates.json").read_text()) == pool        # still id -> candidate, nothing added
    meta = json.loads((tmp_path / "candidates_meta.json").read_text())
    assert meta["gen_version"] == candidates.GEN_VERSION
    assert meta["scoring_version"] == recommend.SCORING_VERSION
    assert meta["dig_date"] == "2026-12-26"
    assert (meta["n_candidates"], meta["n_measured"]) == (2, 1)
    assert (meta["genres_degraded"], meta["connections_degraded"]) == (3, 1)
    assert "git_head" in meta and "written" in meta


def test_a_resumed_dig_keeps_the_original_dig_date(monkeypatch, tmp_path):
    _point_cache(monkeypatch, tmp_path)
    (tmp_path / "candidates_meta.json").write_text(json.dumps({"dig_date": "2026-12-20"}))
    candidates.save_candidates({"dz1": {"id": "dz1"}})                          # this process never ran gather()
    assert json.loads((tmp_path / "candidates_meta.json").read_text())["dig_date"] == "2026-12-20"
    candidates._dig["date"] = "2026-12-26"                                       # a fresh gather() is a new dig
    candidates.save_candidates({"dz1": {"id": "dz1"}})
    assert json.loads((tmp_path / "candidates_meta.json").read_text())["dig_date"] == "2026-12-26"


def test_an_old_cache_without_a_stamp_still_loads_and_scores(monkeypatch, tmp_path):
    """No sidecar: candidates.load / pool_meta / the resume path must not need one."""
    _point_cache(monkeypatch, tmp_path)
    (tmp_path / "candidates.json").write_text(json.dumps({"dz1": {"id": "dz1"}}))
    assert not (tmp_path / "candidates_meta.json").exists()
    assert candidates.load("candidates.json", None) == {"dz1": {"id": "dz1"}}
    assert candidates.load("candidates_meta.json", {}) == {}
    meta = candidates.pool_meta({"dz1": {"id": "dz1"}})                         # first write after an upgrade
    assert meta["dig_date"] is None and meta["gen_version"] == candidates.GEN_VERSION
