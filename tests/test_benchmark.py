from __future__ import annotations

from pathlib import Path

import pytest

from code_review_engine import main

PLANTED = Path(__file__).resolve().parent.parent / "benchmarks" / "planted-repo"
KEY_NAMES = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY", "CRA_API_KEY")


@pytest.fixture
def no_keys(tmp_path, monkeypatch):
    """Run from an empty folder with no API key set: the dry run must need neither."""
    monkeypatch.chdir(tmp_path)
    for name in KEY_NAMES + ("CRA_PROVIDER", "CRA_MODEL"):
        monkeypatch.delenv(name, raising=False)


def test_the_planted_repo_dry_runs_with_no_api_key(no_keys, capsys):
    assert main(["--dry-run", str(PLANTED)]) == 0
    out = capsys.readouterr().out
    assert "calculator.py:" in out
    assert "notes.py:" in out
    assert "chunks:" in out
    assert "estimated input tokens" in out
