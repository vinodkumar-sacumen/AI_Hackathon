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


FAKE_QUOTE = ONE_FINDING.replace("return 1", "return 1/0")  # the spacing is invented


def test_a_fabricated_quote_is_rejected_and_hidden_by_default(stub_llm, repo, capsys):
    stub_llm.script((200, reply(FAKE_QUOTE)), (200, reply(FAKE_QUOTE)))
    assert main(review_args(repo, stub_llm)) == 0
    out = capsys.readouterr().out
    assert "candidates: 1  evidence-backed: 0  rejected by gate: 1  dropped malformed: 1" in out
    assert "rejected by gate a.py" not in out


def test_show_rejected_prints_each_rejection_with_its_reason(stub_llm, repo, capsys):
    stub_llm.script((200, reply(FAKE_QUOTE)), (200, reply(FAKE_QUOTE)))
    assert main(review_args(repo, stub_llm, "--show-rejected")) == 0
    out = capsys.readouterr().out
    assert "    rejected by gate a.py:2  Returns a constant  (quote not found at lines 2-2)" in out


def test_show_rejected_is_a_review_only_flag(repo):
    with pytest.raises(SystemExit) as exc:
        main(["--list", "--show-rejected", str(repo)])
    assert exc.value.code == 2


def test_a_failed_chunk_is_not_reviewed_and_the_run_goes_on(stub_llm, repo, capsys):
    stub_llm.script((401, {"error": "bad key"}), (200, reply(EMPTY)))
    assert main(review_args(repo, stub_llm)) == 1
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
    assert main(review_args(repo, stub_llm, "--limit", "1")) == 1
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
    assert main(args) == 1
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


@pytest.fixture
def solo(isolated):
    """A one-file repo, so the order of model replies in each test is fixed."""
    folder = isolated / "solo"
    folder.mkdir()
    (folder / "a.py").write_text("def a():\n    return 1\n")
    return folder


def verdict(name, reason="because"):
    return reply(json.dumps({"verdict": name, "reason": reason}))


def test_a_confirmed_finding_is_printed_and_counted(stub_llm, solo, capsys):
    stub_llm.script((200, reply(ONE_FINDING)), (200, verdict("confirmed", "no guard")))
    assert main(review_args(solo, stub_llm)) == 1
    out = capsys.readouterr().out
    assert "  confirmed  a.py:2  Returns a constant  (no guard)" in out
    assert "candidates: 1  evidence-backed: 1  rejected by gate: 0  dropped malformed: 0" in out
    assert "validated: confirmed 1  potential 0  rejected by validator 0  not validated 0" in out


def test_a_potential_verdict_is_printed_as_potential(stub_llm, solo, capsys):
    stub_llm.script((200, reply(ONE_FINDING)), (200, verdict("potential", "a guard may exist")))
    assert main(review_args(solo, stub_llm)) == 0
    out = capsys.readouterr().out
    assert "  potential  a.py:2  Returns a constant  (a guard may exist)" in out
    assert "validated: confirmed 0  potential 1" in out


def test_a_validator_rejection_is_counted_and_hidden_by_default(stub_llm, solo, capsys):
    stub_llm.script((200, reply(ONE_FINDING)), (200, verdict("reject", "the caller guards it")))
    assert main(review_args(solo, stub_llm)) == 0
    out = capsys.readouterr().out
    assert "rejected by validator 1" in out
    assert "rejected by validator a.py" not in out


def test_show_rejected_labels_a_validator_rejection(stub_llm, solo, capsys):
    stub_llm.script((200, reply(ONE_FINDING)), (200, verdict("reject", "the caller guards it")))
    assert main(review_args(solo, stub_llm, "--show-rejected")) == 0
    out = capsys.readouterr().out
    assert "    rejected by validator a.py:2  Returns a constant  (the caller guards it)" in out


def test_a_validator_failure_is_shown_as_not_validated(stub_llm, solo, capsys):
    stub_llm.script((200, reply(ONE_FINDING)), (400, {"error": "bad request"}))
    assert main(review_args(solo, stub_llm)) == 1
    out = capsys.readouterr().out
    assert "  not validated a.py:2  Returns a constant  (provider error: HTTP 400" in out
    assert "validated: confirmed 0  potential 0  rejected by validator 0  not validated 1" in out


def test_stage_one_and_stage_two_calls_are_counted_apart(stub_llm, solo, capsys):
    stub_llm.script((200, reply(ONE_FINDING)), (200, verdict("confirmed")))
    assert main(review_args(solo, stub_llm)) == 1
    out = capsys.readouterr().out
    assert "stage 1 calls: 1  input tokens: 12" in out
    assert "stage 2 calls: 1  input tokens: 12" in out


def test_a_gate_rejection_skips_the_validator(stub_llm, solo, capsys):
    stub_llm.script((200, reply(FAKE_QUOTE)))  # only one reply: the validator must not be called
    assert main(review_args(solo, stub_llm, "--show-rejected")) == 0
    out = capsys.readouterr().out
    assert len(stub_llm.requests) == 1
    assert "    rejected by gate a.py:2  Returns a constant  (quote not found at lines 2-2)" in out
    assert "stage 2 calls: 0" in out


def test_a_second_run_serves_the_validator_from_the_cache(stub_llm, solo, capsys):
    stub_llm.script((200, reply(ONE_FINDING)), (200, verdict("confirmed")))
    assert main(review_args(solo, stub_llm)) == 1
    assert main(review_args(solo, stub_llm)) == 1
    assert len(stub_llm.requests) == 2  # both calls came from the first run
    out = capsys.readouterr().out
    assert "stage 2 calls: 0  input tokens: 0  output tokens: 0  retries: 0  cache hits: 1" in out


def test_the_key_never_appears_when_the_validator_fails(stub_llm, solo, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-SECRET-XYZ")
    stub_llm.script((200, reply(ONE_FINDING)), (400, {"error": "bad sk-SECRET-XYZ"}))
    main(review_args(solo, stub_llm))
    captured = capsys.readouterr()
    assert "sk-SECRET-XYZ" not in captured.out + captured.err


def test_the_validator_reads_a_definition_before_its_verdict(stub_llm, solo, capsys):
    tool = {"tool": "find_definition", "args": {"name": "a"}}
    stub_llm.script(
        (200, reply(ONE_FINDING)),
        (200, reply(json.dumps(tool))),
        (200, verdict("confirmed", "a() returns 1")),
    )
    assert main(review_args(solo, stub_llm)) == 1
    out = capsys.readouterr().out
    assert "  confirmed  a.py:2  Returns a constant  (a() returns 1)" in out
    assert "stage 2 calls: 2" in out
    last_turn = stub_llm.requests[2]["body"]["messages"][-1]["content"]
    assert "a is defined at a.py:1-2" in last_turn


def test_the_validator_cannot_read_a_skipped_file(stub_llm, solo, capsys):
    (solo / "blob.py").write_bytes(b"x = 1\x00\n")  # binary: the scanner skips it
    read = {"tool": "read_lines", "args": {"path": "blob.py", "start": 1, "end": 1}}
    stub_llm.script(
        (200, reply(ONE_FINDING)),
        (200, reply(json.dumps(read))),
        (200, verdict("potential", "unclear")),
    )
    assert main(review_args(solo, stub_llm)) == 0
    last_turn = stub_llm.requests[2]["body"]["messages"][-1]["content"]
    assert "blob.py is not a file that can be read" in last_turn
    assert "validated: confirmed 0  potential 1" in capsys.readouterr().out
