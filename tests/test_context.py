from __future__ import annotations

from code_review_engine import (
    MAX_CALLEES,
    build_context,
    build_index,
    build_links,
    chunk_repo,
    scan_repo,
)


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


HELPER_FILES = {
    "helpers.py": "def helper(x):\n    return x * 2\n",
    "app.py": "from helpers import helper\n\ndef run():\n    return helper(3)\n",
}


def test_callee_in_another_file_and_the_file_imports_are_context(tmp_path):
    links, index = links_for(tmp_path, HELPER_FILES)
    ctx = build_context(find(index, "app.py", "run"), links)
    assert labels(ctx) == [
        "app.py:1-1 (file imports)",
        "helpers.py:1-2 (defines helper())",
    ]


def test_callers_are_context_for_a_helper(tmp_path):
    links, index = links_for(tmp_path, HELPER_FILES)
    ctx = build_context(find(index, "helpers.py", "helper"), links)
    assert labels(ctx) == ["app.py:4 (calls helper())"]  # the call is on line 4


def test_a_chunk_never_lists_itself(tmp_path):
    links, index = links_for(tmp_path, {"f.py": "def f(n):\n    return f(n - 1)\n"})
    assert build_context(find(index, "f.py", "f"), links) == []


def test_an_ambiguous_name_is_not_linked(tmp_path):
    files = {f"{name}.py": "def run():\n    pass\n" for name in "abcd"}
    files["e.py"] = "def go():\n    run()\n"
    links, index = links_for(tmp_path, files)
    ctx = build_context(find(index, "e.py", "go"), links)
    assert not any("defines run()" in label for label in labels(ctx))  # no callee link


def test_over_budget_items_are_dropped_and_smaller_ones_kept(tmp_path):
    files = {
        "helpers.py": "def helper(x):\n    return x * 2\n",
        "app.py": "import os\n\ndef run():\n    return helper(3)\n",
    }
    links, index = links_for(tmp_path, files)
    ctx = build_context(find(index, "app.py", "run"), links, budget=12)
    assert labels(ctx) == [
        "app.py:1-1 (file imports)"
    ]  # the 9-char import fits; the callee does not


def test_context_never_exceeds_the_budget(tmp_path):
    links, index = links_for(tmp_path, HELPER_FILES)
    ctx = build_context(find(index, "app.py", "run"), links, budget=40)
    assert sum(len(item.text) for item in ctx) <= 40


def test_a_large_callee_is_cut_to_its_head(tmp_path):
    body = "".join(f"    x{i} = {i}\n" for i in range(30))
    files = {"big.py": "def big():\n" + body, "app.py": "def run():\n    return big()\n"}
    links, index = links_for(tmp_path, files)
    [item] = [i for i in build_context(find(index, "app.py", "run"), links) if "big()" in i.label]
    assert len(item.text.splitlines()) == 10


def test_a_long_callee_is_linked_once_not_once_per_window(tmp_path):
    body = "    x = 1\n" * 120  # 121-line function: five windows, one definition
    files = {"big.py": "def big():\n" + body, "app.py": "def run():\n    return big()\n"}
    links, index = links_for(tmp_path, files)
    ctx = build_context(find(index, "app.py", "run"), links)
    assert sum("defines big()" in label for label in labels(ctx)) == 1


def test_callee_count_is_capped(tmp_path):
    files = {f"h{i}.py": f"def h{i}():\n    return {i}\n" for i in range(4)}
    files["app.py"] = "def run():\n    return h0() + h1() + h2() + h3()\n"
    links, index = links_for(tmp_path, files)
    ctx = build_context(find(index, "app.py", "run"), links)
    assert len(ctx) == MAX_CALLEES


def test_a_chunk_with_no_links_gets_no_context(tmp_path):
    links, index = links_for(tmp_path, {"x.py": "x = 1\n"})
    assert build_context(find(index, "x.py", "module"), links) == []


def test_context_is_deterministic(tmp_path):
    links, index = links_for(tmp_path, HELPER_FILES)
    chunk = find(index, "app.py", "run")
    first = build_context(chunk, links)
    second = build_context(chunk, links)
    assert first == second
