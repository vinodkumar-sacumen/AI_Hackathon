from __future__ import annotations

import json

import pytest

from code_review_engine import main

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


def verdict(name, reason="because"):
    return reply(json.dumps({"verdict": name, "reason": reason}))


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    return tmp_path


@pytest.fixture
def solo(isolated):
    folder = isolated / "solo"
    folder.mkdir()
    (folder / "a.py").write_text("def a():\n    return 1\n")
    return folder


def args_for(repo, stub, *extra):
    return [
        "--provider",
        "anthropic",
        "--model",
        "model-x",
        "--base-url",
        stub.url,
        *extra,
        str(repo),
    ]


def test_a_report_is_written_as_json_and_markdown(stub_llm, solo, isolated, capsys):
    stub_llm.script((200, reply(ONE_FINDING)), (200, verdict("confirmed", "no guard")))
    out = isolated / "out"
    assert main(args_for(solo, stub_llm, "--report", str(out))) == 1
    report = json.loads((out / "review_report.json").read_text())
    assert report["totals"]["confirmed"] == 1
    assert [f["title"] for f in report["findings"]] == ["Returns a constant"]
    assert "### Confirmed: Returns a constant" in (out / "review_report.md").read_text()
    assert str(out / "review_report.json") in capsys.readouterr().out


def test_a_report_folder_inside_the_repo_is_refused_before_any_model_call(stub_llm, solo, capsys):
    assert main(args_for(solo, stub_llm, "--report", str(solo / "reports"))) == 2
    assert stub_llm.requests == []
    assert "inside the reviewed repository" in capsys.readouterr().err
    assert not (solo / "reports").exists()


def test_a_potential_finding_passes_by_default_and_fails_when_asked(stub_llm, solo):
    stub_llm.script((200, reply(ONE_FINDING)), (200, verdict("potential", "maybe")))
    assert main(args_for(solo, stub_llm)) == 0
    stub_llm.script((200, reply(ONE_FINDING)), (200, verdict("potential", "maybe")))
    assert main(args_for(solo, stub_llm, "--fail-on", "potential")) == 1


def test_an_unreviewed_chunk_is_listed_in_the_report(stub_llm, solo, isolated):
    stub_llm.script((401, {"error": "bad key"}))
    out = isolated / "out"
    assert main(args_for(solo, stub_llm, "--report", str(out))) == 1
    report = json.loads((out / "review_report.json").read_text())
    [entry] = report["not_reviewed"]
    assert entry["chunk"] == "a.py:1-2  a"
    assert entry["reason"].startswith("provider error: authentication failed")


def test_the_key_is_scrubbed_from_output_and_both_reports(
    stub_llm, solo, isolated, monkeypatch, capsys
):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-SECRET-XYZ")
    stub_llm.script((200, reply(ONE_FINDING)), (200, verdict("confirmed", "uses sk-SECRET-XYZ")))
    out = isolated / "out"
    assert main(args_for(solo, stub_llm, "--report", str(out))) == 1
    printed = capsys.readouterr().out
    assert "sk-SECRET-XYZ" not in printed
    assert "(uses ***)" in printed
    for name in ("review_report.json", "review_report.md"):
        assert "sk-SECRET-XYZ" not in (out / name).read_text()


def test_overlapping_windows_report_one_finding(stub_llm, isolated, capsys):
    folder = isolated / "long"
    folder.mkdir()
    (folder / "big.py").write_text("def big():\n" + "    x = 1\n" * 120)
    finding = json.dumps(
        {
            "findings": [
                {
                    "file": "big.py",
                    "line_start": 75,
                    "line_end": 75,
                    "category": "logic",
                    "severity": "low",
                    "title": "Constant assignment",
                    "evidence_quote": "x = 1",
                    "explanation": "Assigns a constant.",
                }
            ]
        }
    )
    # Two windows share line 75, so the same candidate is found and validated twice.
    stub_llm.script(
        (200, reply(finding)),
        (200, verdict("confirmed")),
        (200, reply(finding)),
        (200, verdict("confirmed")),
    )
    out = isolated / "out"
    assert main(args_for(folder, stub_llm, "--report", str(out))) == 1
    report = json.loads((out / "review_report.json").read_text())
    assert len(report["findings"]) == 1
    assert report["totals"]["duplicates_merged"] == 1
