from __future__ import annotations

import code_review_engine
from code_review_engine import InputError, load_rules, main


def test_dry_run_counts_the_rules_in_every_chunk(tmp_path, capsys):
    (tmp_path / "a.py").write_text("def a():\n    return 1\n")
    assert main(["--dry-run", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "stage 1 rules sent with each chunk: ~" in out
    rules_tokens = len(code_review_engine.stage1_system(load_rules())) // 4
    chunk_line = next(line for line in out.splitlines() if line.startswith("a.py:"))
    assert int(chunk_line.rsplit("~", 1)[1].split(" ")[0]) >= rules_tokens  # chunk counts rules


def test_a_broken_rules_file_is_a_one_line_exit_2(tmp_path, monkeypatch, capsys):
    (tmp_path / "a.py").write_text("def a():\n    return 1\n")

    def broken():
        raise InputError("review_rules.md has no 'Stage 1' section")

    monkeypatch.setattr(code_review_engine, "load_rules", broken)
    assert main(["--dry-run", str(tmp_path)]) == 2
    err = capsys.readouterr().err.strip().splitlines()
    assert err == ["error: review_rules.md has no 'Stage 1' section"]
