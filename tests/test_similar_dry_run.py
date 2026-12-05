from __future__ import annotations

import code_review_engine
from code_review_engine import build_context, build_index, build_links, chunk_repo, main, scan_repo

LOAD = "def load(path):\n    return open(path).read()\n"


def links_for(tmp_path, files):
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    chunks, _ = chunk_repo(scan_repo(tmp_path))
    index = build_index(chunks)
    return build_links(index), index


def find(index, rel, symbol):
    return min(
        (c for c in index.chunks.values() if c.rel == rel and c.symbol == symbol),
        key=lambda c: c.start,
    )


def labels(items):
    return [item.label for item in items]


def test_identical_code_in_another_file_is_similar_context(tmp_path):
    links, index = links_for(tmp_path, {"a.py": LOAD, "b.py": LOAD})
    ctx = build_context(find(index, "a.py", "load"), links)
    assert labels(ctx) == ["b.py:1-2 (similar code, score 1.00)"]


def test_a_weak_match_below_the_threshold_is_dropped(tmp_path, monkeypatch):
    monkeypatch.setattr(code_review_engine, "SIMILAR_THRESHOLD", 1.01)  # nothing can pass
    links, index = links_for(tmp_path, {"a.py": LOAD, "b.py": LOAD})
    assert build_context(find(index, "a.py", "load"), links) == []


def test_a_chunk_never_lists_itself_as_similar(tmp_path):
    links, index = links_for(tmp_path, {"a.py": LOAD})
    assert build_context(find(index, "a.py", "load"), links) == []


def test_a_caller_is_shown_at_its_call_line(tmp_path):
    files = {
        "helpers.py": "def helper(x):\n    return x * 2\n",
        "app.py": "def run():\n    x = 1\n    y = 2\n    return helper(3)\n",
    }
    links, index = links_for(tmp_path, files)
    ctx = build_context(find(index, "helpers.py", "helper"), links)
    [caller] = [item for item in ctx if "calls helper()" in item.label]
    assert caller.label == "app.py:4 (calls helper())"
    assert "return helper(3)" in caller.text


def test_a_call_in_the_second_window_of_a_long_caller_is_found(tmp_path):
    body = "    x = 1\n" * 120  # the caller is 122 lines: two windows
    files = {
        "helpers.py": "def helper(x):\n    return x * 2\n",
        "app.py": "def run():\n" + body + "    return helper(3)\n",
    }
    links, index = links_for(tmp_path, files)
    ctx = build_context(find(index, "helpers.py", "helper"), links)
    calls = [label for label in labels(ctx) if "calls helper()" in label]
    assert calls == ["app.py:122 (calls helper())"]


def test_dry_run_shows_the_helper_as_context(tmp_path, capsys):
    (tmp_path / "helpers.py").write_text("def helper(x):\n    return x * 2\n")
    (tmp_path / "app.py").write_text(
        "from helpers import helper\n\ndef run():\n    return helper(3)\n"
    )
    assert main(["--dry-run", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "defines helper()" in out  # AC-07
    assert "estimated input tokens" in out


def test_dry_run_lists_unreadable_files_as_not_reviewed(tmp_path, monkeypatch, capsys):
    (tmp_path / "a.py").write_text("def a():\n    return 1\n")
    (tmp_path / "b.py").write_text("def b():\n    return 2\n")
    original = code_review_engine.chunk_file

    def flaky(source):
        if source.rel == "b.py":
            raise OSError("permission denied")
        return original(source)

    monkeypatch.setattr(code_review_engine, "chunk_file", flaky)
    assert main(["--dry-run", str(tmp_path)]) == 0
    assert "not reviewed (unreadable): b.py" in capsys.readouterr().out


def test_dry_run_on_an_empty_folder_reports_zero(tmp_path, capsys):
    assert main(["--dry-run", str(tmp_path)]) == 0
    assert "chunks: 0" in capsys.readouterr().out


def test_a_declaration_is_not_a_call_to_itself():
    assert code_review_engine.called_names("def load(path):\n    return open(path).read()") == [
        "open",
        "read",
    ]


def test_closing_the_output_early_is_not_an_error(tmp_path, monkeypatch):
    (tmp_path / "a.py").write_text("def a():\n    return 1\n")

    def closed(*args, **kwargs):
        raise BrokenPipeError  # what print() raises when head has stopped reading

    monkeypatch.setattr("builtins.print", closed)
    assert main(["--dry-run", str(tmp_path)]) == 0
