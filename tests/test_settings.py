"""Shipped defaults that carry a decision (docs/DECISIONS.md ADR-001: personal tool)."""
from frequency import settings


def test_data_dir_follows_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("FREQUENCY_DATA_DIR", str(tmp_path))
    assert settings.data_dir() == tmp_path
    assert settings.get().clip_store == tmp_path / "clips"
