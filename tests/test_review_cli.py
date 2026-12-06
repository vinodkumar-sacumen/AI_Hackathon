from __future__ import annotations

import json

import pytest

from code_review_engine import main

EMPTY = json.dumps({"findings": []})
ONE_FINDING = json.dumps(
    {
        "findings": [
            {
                "file": "a.py",
                "line_start": 2,
                "line_end": 2,
                "category": "bug",
                "severity": "high",
                "title": "Returns a constant",
                "evidence_quote": "return 1",
                "explanation": "Always returns 1.",
            }
        ]
    }
)
ENV_NAMES = (
    "CRA_PROVIDER",
    "CRA_MODEL",
    "CRA_BASE_URL",
    "CRA_API_KEY",
    "CRA_CACHE",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "OPENROUTER_API_KEY",
)


def reply(text):
    return {
        "content": [{"type": "text", "text": text}],
        "usage": {"input_tokens": 12, "output_tokens": 3},
    }


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """Run from an empty folder so the project's .env is never read; cache in tmp_path."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    return tmp_path


@pytest.fixture
def repo(isolated):
    folder = isolated / "repo"
    folder.mkdir()
    (folder / "a.py").write_text("def a():\n    return 1\n")
    (folder / "b.py").write_text("def b():\n    return 2\n")
    return folder


def review_args(repo_dir, stub, *extra):
    return [
        "--provider",
        "anthropic",
        "--model",
        "model-x",
        "--base-url",
        stub.url,
        *extra,
        str(repo_dir),
    ]


def test_a_plain_run_reviews_every_chunk(stub_llm, repo, capsys):
    stub_llm.script((200, reply(EMPTY)), (200, reply(EMPTY)))
    assert main(review_args(repo, stub_llm)) == 0
    out = capsys.readouterr().out
    assert "a.py:1-2  a  reviewed" in out
    assert "b.py:1-2  b  reviewed" in out
    assert "reviewed: 2  not reviewed: 0" in out
    assert len(stub_llm.requests) == 2


def test_a_candidate_with_a_real_quote_is_evidence_backed(stub_llm, repo, capsys):
    # The same reply goes to both chunks: it is valid for a.py and wrong for b.py.
    stub_llm.script((200, reply(ONE_FINDING)), (200, reply(ONE_FINDING)))
    assert main(review_args(repo, stub_llm)) == 0
    out = capsys.readouterr().out
    assert "candidates: 1  evidence-backed: 1  rejected: 0  dropped malformed: 1" in out


FAKE_QUOTE = ONE_FINDING.replace("return 1", "return 1/0")  # the spacing is invented


def test_a_fabricated_quote_is_rejected_and_hidden_by_default(stub_llm, repo, capsys):
    stub_llm.script((200, reply(FAKE_QUOTE)), (200, reply(FAKE_QUOTE)))
    assert main(review_args(repo, stub_llm)) == 0
    out = capsys.readouterr().out
    assert "candidates: 1  evidence-backed: 0  rejected: 1  dropped malformed: 1" in out
    assert "rejected a.py" not in out


def test_show_rejected_prints_each_rejection_with_its_reason(stub_llm, repo, capsys):
    stub_llm.script((200, reply(FAKE_QUOTE)), (200, reply(FAKE_QUOTE)))
    assert main(review_args(repo, stub_llm, "--show-rejected")) == 0
    out = capsys.readouterr().out
    assert "    rejected a.py:2  Returns a constant  (quote not found at lines 2-2)" in out


def test_show_rejected_is_a_review_only_flag(repo):
    with pytest.raises(SystemExit) as exc:
        main(["--list", "--show-rejected", str(repo)])
    assert exc.value.code == 2


def test_a_failed_chunk_is_not_reviewed_and_the_run_goes_on(stub_llm, repo, capsys):
    stub_llm.script((401, {"error": "bad key"}), (200, reply(EMPTY)))
    assert main(review_args(repo, stub_llm)) == 0
    out = capsys.readouterr().out
    assert "not reviewed: provider error: authentication failed" in out
    assert "reviewed: 1  not reviewed: 1" in out


def test_the_key_never_appears_in_the_output(stub_llm, repo, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-SECRET-XYZ")
    stub_llm.script((401, {"error": "bad sk-SECRET-XYZ"}), (200, reply(EMPTY)))
    main(review_args(repo, stub_llm))
    captured = capsys.readouterr()
    assert "sk-SECRET-XYZ" not in captured.out + captured.err


def test_limit_reviews_only_the_first_chunks(stub_llm, repo, capsys):
    stub_llm.script((200, reply(EMPTY)))
    assert main(review_args(repo, stub_llm, "--limit", "1")) == 0
    out = capsys.readouterr().out
    assert len(stub_llm.requests) == 1
    assert "left out by --limit: 1" in out
    assert "reviewed: 1  not reviewed: 1" in out


@pytest.mark.parametrize("bad", ["0", "-3", "many"])
def test_limit_must_be_a_positive_whole_number(stub_llm, repo, bad):
    with pytest.raises(SystemExit) as exc:
        main(review_args(repo, stub_llm, "--limit", bad))
    assert exc.value.code == 2


def test_limit_with_dry_run_is_a_usage_error(repo):
    with pytest.raises(SystemExit) as exc:
        main(["--dry-run", "--limit", "1", str(repo)])
    assert exc.value.code == 2


def test_flags_beat_the_environment(stub_llm, repo, monkeypatch):
    monkeypatch.setenv("CRA_PROVIDER", "openai")
    monkeypatch.setenv("CRA_MODEL", "env-model")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key")
    stub_llm.script((200, reply(EMPTY)))
    args = ["--provider", "anthropic", "--base-url", stub_llm.url, "--limit", "1", str(repo)]
    assert main(args) == 0
    assert stub_llm.requests[0]["path"] == "/v1/messages"  # the flag's provider, not the env's
    assert stub_llm.requests[0]["body"]["model"] == "env-model"  # no --model flag: env used


def test_a_missing_model_is_a_one_line_error(repo, capsys):
    args = ["--provider", "anthropic", "--base-url", "http://127.0.0.1:9", str(repo)]
    assert main(args) == 2
    err = capsys.readouterr().err.strip().splitlines()
    assert err == ["error: no model: set CRA_MODEL (models are named, never defaulted)"]


def test_a_plain_run_without_a_provider_is_exit_2(repo, capsys):
    assert main([str(repo)]) == 2
    assert capsys.readouterr().err.strip() == "error: no provider: set CRA_PROVIDER"


def test_list_makes_no_model_calls(stub_llm, repo, capsys):
    assert main(["--list", str(repo)]) == 0
    assert "files to review: 2" in capsys.readouterr().out
    assert stub_llm.requests == []


def test_a_second_run_is_served_from_the_cache(stub_llm, repo, capsys):
    stub_llm.script((200, reply(EMPTY)), (200, reply(EMPTY)))
    assert main(review_args(repo, stub_llm)) == 0
    assert main(review_args(repo, stub_llm)) == 0
    assert len(stub_llm.requests) == 2  # the second run made no calls
    out = capsys.readouterr().out
    assert "calls: 0" in out
    assert "cache hits: 2" in out
