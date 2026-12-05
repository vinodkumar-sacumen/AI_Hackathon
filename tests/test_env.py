from __future__ import annotations

import os
from pathlib import Path

import pytest

from code_review_engine import load_dotenv


def write(tmp_path: Path, text: str) -> Path:
    env = tmp_path / ".env"
    env.write_text(text, encoding="utf-8")
    return env


def test_parses_values_quotes_and_comments(tmp_path, monkeypatch):
    for name in ("CRA_A", "CRA_B", "CRA_C", "CRA_D"):
        monkeypatch.delenv(name, raising=False)
    env = write(
        tmp_path,
        "# comment\n\nCRA_A=plain\nCRA_B=\"double quoted\"\nCRA_C='single'\nexport CRA_D = x=y\n",
    )
    assert load_dotenv(env) == ["CRA_A", "CRA_B", "CRA_C", "CRA_D"]
    assert os.environ["CRA_A"] == "plain"
    assert os.environ["CRA_B"] == "double quoted"
    assert os.environ["CRA_C"] == "single"
    assert os.environ["CRA_D"] == "x=y"
    for name in ("CRA_A", "CRA_B", "CRA_C", "CRA_D"):
        monkeypatch.delenv(name)  # load_dotenv wrote them; don't leak into other tests


def test_missing_file_is_not_an_error(tmp_path):
    assert load_dotenv(tmp_path / "nope.env") == []


def test_real_environment_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("CRA_KEY", "from-shell")
    assert load_dotenv(write(tmp_path, "CRA_KEY=from-file\n")) == []
    assert os.environ["CRA_KEY"] == "from-shell"


def test_bad_line_error_never_shows_the_value(tmp_path, monkeypatch):
    monkeypatch.delenv("OK", raising=False)
    secret = "sk-ant-SUPERSECRET123"
    env = write(tmp_path, f"OK=1\n{secret}\n")
    with pytest.raises(ValueError) as err:
        load_dotenv(env)
    assert secret not in str(err.value)
    assert ":2:" in str(err.value)
    monkeypatch.delenv("OK", raising=False)
