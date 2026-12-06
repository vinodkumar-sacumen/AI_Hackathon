from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("score", ROOT / "benchmarks" / "score.py")
score = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(score)

BUGS = [
    {"id": "B1", "file": "calc.py", "start": 2, "end": 2, "category": "bug", "summary": "div"},
    {"id": "B2", "file": "db.py", "start": 5, "end": 5, "category": "security", "summary": "sql"},
]


def finding(file="calc.py", line=2, status="confirmed", quote="return a / b", title="t"):
    return {
        "status": status,
        "file": file,
        "line_start": line,
        "line_end": line,
        "category": "bug",
        "severity": "high",
        "title": title,
        "quote": quote,
        "explanation": "e",
        "reason": "",
    }


def report(*findings):
    return {"version": 1, "totals": {}, "findings": list(findings), "not_reviewed": []}


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "calc.py").write_text("def f(a, b):\n    return a / b\n")
    (root / "db.py").write_text("x = 1\n" * 4 + "q = f'SELECT {x}'\n")
    (root / "other.py").write_text("y = 2\n")
    return root


def run(tmp_path, repo, rep, bugs=BUGS, capsys=None):
    report_file = tmp_path / "review_report.json"
    report_file.write_text(json.dumps(rep))
    key = tmp_path / "key.json"
    key.write_text(json.dumps({"version": 1, "bugs": bugs}))
    code = score.main([str(report_file), "--repo", str(repo), "--key", str(key)])
    return code


def test_every_bug_found_with_no_false_positives_passes(tmp_path, repo, capsys):
    rep = report(finding(), finding(file="db.py", line=5, quote="q = f'SELECT {x}'"))
    assert run(tmp_path, repo, rep) == 0
    out = capsys.readouterr().out
    assert "recall 100.0%" in out and "precision 100.0%" in out and "result: PASS" in out


def test_a_missed_bug_fails_the_recall_threshold(tmp_path, repo, capsys):
    rep = report(finding())
    assert run(tmp_path, repo, rep) == 1
    out = capsys.readouterr().out
    assert "missed B2: db.py:5-5" in out
    assert "result: FAIL" in out


def test_a_finding_in_a_clean_file_lowers_precision(tmp_path, repo, capsys):
    rep = report(finding(), finding(file="other.py", line=1, quote="y = 2"))
    assert run(tmp_path, repo, rep, bugs=BUGS[:1]) == 1  # 50% precision is below 85%
    out = capsys.readouterr().out
    assert "precision 50.0%" in out
    assert "false positive: other.py:1" in out


def test_one_bug_is_matched_once(tmp_path, repo, capsys):
    rep = report(finding(), finding(title="duplicate"))
    run(tmp_path, repo, rep, bugs=BUGS[:1])
    out = capsys.readouterr().out
    assert "true positives: 1" in out
    assert "reported findings: 2" in out


def test_a_quote_not_in_the_file_is_fabricated(tmp_path, repo, capsys):
    rep = report(finding(quote="return a * b"))
    assert run(tmp_path, repo, rep, bugs=BUGS[:1]) == 1
    out = capsys.readouterr().out
    assert "fabricated evidence: 1" in out
    assert "fabricated: calc.py:2  quote not in the file" in out


def test_rejected_and_unvalidated_findings_are_not_reported(tmp_path, repo, capsys):
    rep = report(finding(status="rejected"), finding(status="not validated"))
    run(tmp_path, repo, rep, bugs=BUGS[:1])
    out = capsys.readouterr().out
    assert "reported findings: 0" in out


def test_recall_exactly_at_seventy_percent_passes(tmp_path, repo, capsys):
    # Ten bugs, one per line 1..10 of calc.py; seven findings, each on its own bug's line.
    bugs = [
        {"id": f"B{i}", "file": "calc.py", "start": i, "end": i, "category": "bug", "summary": ""}
        for i in range(1, 11)
    ]
    rep = report(*[finding(line=i, quote="return a / b") for i in range(1, 8)])
    assert run(tmp_path, repo, rep, bugs=bugs) == 0  # recall 70% meets the threshold
    out = capsys.readouterr().out
    assert "recall 70.0%" in out
    assert "result: PASS" in out


def test_an_unreadable_key_is_a_one_line_error(tmp_path, repo, capsys):
    report_file = tmp_path / "r.json"
    report_file.write_text(json.dumps(report()))
    code = score.main([str(report_file), "--key", str(tmp_path / "missing.json")])
    assert code == 2
    assert capsys.readouterr().err.startswith("error: cannot read the report or the key")


def test_an_unsupported_report_version_is_refused(tmp_path, repo, capsys):
    report_file = tmp_path / "r.json"
    report_file.write_text(json.dumps({"version": 9, "findings": []}))
    key = tmp_path / "key.json"
    key.write_text(json.dumps({"bugs": BUGS}))
    assert score.main([str(report_file), "--key", str(key)]) == 2


def test_the_real_answer_key_matches_the_planted_files():
    planted = ROOT / "benchmarks" / "planted-repo"
    key = json.loads((ROOT / "benchmarks" / "answer_key.json").read_text())
    for bug in key["bugs"]:
        path = planted / bug["file"]
        assert path.is_file(), bug["file"]
        lines = path.read_text().splitlines()
        assert 1 <= bug["start"] <= bug["end"] <= len(lines), bug["id"]
    for trap in key["traps"]:
        assert (planted / trap["file"]).is_file(), trap["file"]
