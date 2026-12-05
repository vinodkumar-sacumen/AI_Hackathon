from __future__ import annotations

import pytest

import code_review_engine
from code_review_engine import Chunk, build_index, chunk_repo, scan_repo, tokenize


def chunk(rel, symbol, text, start=1):
    return Chunk(rel, start, start + len(text.splitlines()) - 1, symbol, text)


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("getUserName", ["get", "user", "name"]),
        ("get_user_name", ["get", "user", "name"]),
        ("HTTPServer", ["http", "server"]),
        ("load_user_name2", ["load", "user", "name", "2"]),
    ],
)
def test_tokenizer_splits_identifiers(text, words):
    assert tokenize(text) == words


def test_similar_ranks_the_matching_chunk_first():
    index = build_index(
        [
            chunk("a.py", "get_user_name", "def get_user_name(name):\n    return user.name\n"),
            chunk("b.py", "render_chart", "def render_chart(data):\n    return draw(data)\n"),
        ]
    )
    results = index.similar("user name lookup")
    assert results[0][0] == "a.py:1-2"
    assert all(cid != "b.py:1-2" for cid, _ in results)  # shares no word: not returned


def test_identical_text_scores_one():
    text = "def load(path):\n    return open(path).read()\n"
    index = build_index([chunk("x.py", "load", text)])
    [(cid, score)] = index.similar(text)
    assert cid == "x.py:1-2"
    assert score == pytest.approx(1.0)


def test_symbol_table_finds_qualified_and_bare_names():
    index = build_index([chunk("m.py", "Thing.method", "def method(self):\n    pass\n", start=3)])
    assert [c.symbol for c in index.lookup("Thing.method")] == ["Thing.method"]
    assert [c.symbol for c in index.lookup("method")] == ["Thing.method"]


def test_two_definitions_with_one_name_are_both_found():
    index = build_index(
        [
            chunk("a.py", "helper", "def helper(): pass\n"),
            chunk("b.py", "helper", "def helper(): pass\n"),
        ]
    )
    assert {c.rel for c in index.lookup("helper")} == {"a.py", "b.py"}


def test_structural_symbols_are_not_indexed():
    index = build_index([chunk("a.py", "module", "import os\n"), chunk("b.py", "block", "x = 1\n")])
    assert index.symbols == {}


def test_building_twice_gives_identical_results():
    chunks = [
        chunk("a.py", "get_user", "def get_user(name):\n    return name\n"),
        chunk("b.py", "save_user", "def save_user(user):\n    return user\n"),
    ]
    first = build_index(chunks).similar("user name")
    second = build_index(chunks).similar("user name")
    assert first == second


def test_empty_repo_gives_an_empty_index():
    index = build_index([])
    assert index.similar("anything") == []
    assert index.lookup("anything") == []


def test_unreadable_file_is_reported_and_the_rest_still_chunk(tmp_path, monkeypatch):
    (tmp_path / "a.py").write_text("def a():\n    return 1\n")
    (tmp_path / "b.py").write_text("def b():\n    return 2\n")
    original = code_review_engine.chunk_file

    def flaky(source):
        if source.rel == "b.py":
            raise OSError("permission denied")
        return original(source)

    monkeypatch.setattr(code_review_engine, "chunk_file", flaky)
    chunks, failures = chunk_repo(scan_repo(tmp_path))
    assert failures == ["b.py"]
    assert {c.rel for c in chunks} == {"a.py"}
