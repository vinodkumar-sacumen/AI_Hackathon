from __future__ import annotations

import pytest

from code_review_engine import (
    TOOL_MAX_CHARS,
    ToolError,
    build_index,
    chunk_repo,
    find_definition,
    read_lines,
    scan_repo,
    scanned_files,
)


def write(root, files):
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
    return root


def index_of(root):
    chunks, _ = chunk_repo(scan_repo(root))
    return build_index(chunks)


def test_read_lines_numbers_the_requested_lines(tmp_path):
    root = write(tmp_path, {"app.py": "a = 1\nb = 2\nc = 3\n"})
    result = read_lines(root, scanned_files(root), "app.py", 2, 3)
    assert result == "    2 | b = 2\n    3 | c = 3"


@pytest.mark.parametrize("rel", ["../secret.txt", "/etc/passwd", "missing.py"])
def test_read_lines_refuses_anything_the_scanner_did_not_accept(tmp_path, rel):
    root = write(tmp_path, {"app.py": "x = 1\n"})
    with pytest.raises(ToolError, match="is not a file that can be read"):
        read_lines(root, scanned_files(root), rel, 1, 1)


def test_read_lines_refuses_a_skipped_binary_file(tmp_path):
    root = write(tmp_path, {"blob.py": b"x = 1\x00\n", "app.py": "x = 1\n"})
    with pytest.raises(ToolError):
        read_lines(root, scanned_files(root), "blob.py", 1, 1)


def test_read_lines_refuses_a_symlink_to_a_file_outside_the_repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("token = 'hidden'\n")
    try:
        (root / "link.py").symlink_to(secret)
    except OSError:
        pytest.skip("symlinks are not supported here")
    write(root, {"app.py": "x = 1\n"})
    with pytest.raises(ToolError):
        read_lines(root, scanned_files(root), "link.py", 1, 1)


def test_read_lines_caps_the_number_of_lines(tmp_path):
    root = write(tmp_path, {"long.py": "".join(f"x = {i}\n" for i in range(200))})
    result = read_lines(root, scanned_files(root), "long.py", 1, 200)
    assert "   80 | x = 79" in result
    assert "   81 | " not in result
    assert "(shown lines 1-80" in result


def test_read_lines_stops_at_the_end_of_the_file(tmp_path):
    root = write(tmp_path, {"short.py": "a\nb\nc\n"})
    result = read_lines(root, scanned_files(root), "short.py", 2, 50)
    assert "    3 | c" in result
    assert "(shown lines 2-3" in result


def test_read_lines_caps_the_number_of_characters(tmp_path):
    root = write(tmp_path, {"wide.py": "".join("y" * 200 + "\n" for _ in range(100))})
    result = read_lines(root, scanned_files(root), "wide.py", 1, 100)
    assert f"(output cut at {TOOL_MAX_CHARS} characters)" in result
    assert len(result) < TOOL_MAX_CHARS + 100


@pytest.mark.parametrize(("start", "end"), [(0, 2), (3, 2)])
def test_read_lines_rejects_a_bad_range(tmp_path, start, end):
    root = write(tmp_path, {"app.py": "a\nb\nc\n"})
    with pytest.raises(ToolError, match="bad line range"):
        read_lines(root, scanned_files(root), "app.py", start, end)


def test_read_lines_rejects_a_start_past_the_end(tmp_path):
    root = write(tmp_path, {"app.py": "a\nb\nc\n"})
    with pytest.raises(ToolError, match="has 3 lines"):
        read_lines(root, scanned_files(root), "app.py", 10, 12)


def test_find_definition_gives_the_location_and_the_first_lines(tmp_path):
    root = write(
        tmp_path,
        {"div.py": "def divide(a, b):\n    if b == 0:\n        return None\n    return a / b\n"},
    )
    result = find_definition(index_of(root), "divide")
    assert result.startswith("divide is defined at div.py:1-4")
    assert "    1 | def divide(a, b):" in result


def test_a_long_function_is_one_definition_not_one_per_window(tmp_path):
    body = "".join("    x = 1\n" for _ in range(120))  # several windows, one definition
    root = write(tmp_path, {"big.py": "def big():\n" + body})
    result = find_definition(index_of(root), "big")
    assert result.startswith("big is defined at big.py:1-")
    assert "defined in" not in result


def test_the_definition_head_is_capped_at_forty_lines(tmp_path):
    body = "".join("    x = 1\n" for _ in range(59))
    root = write(tmp_path, {"big.py": "def big():\n" + body})
    result = find_definition(index_of(root), "big")
    assert "   40 | " in result
    assert "   41 | " not in result


def test_a_name_defined_in_two_files_lists_the_places_without_text(tmp_path):
    root = write(
        tmp_path,
        {"a.py": "def run():\n    pass\n", "b.py": "def run():\n    return 1\n"},
    )
    result = find_definition(index_of(root), "run")
    assert result == "run is defined in 2 places: a.py:1-2, b.py:1-2"
    assert "|" not in result


def test_an_unknown_name_is_an_error(tmp_path):
    root = write(tmp_path, {"app.py": "x = 1\n"})
    with pytest.raises(ToolError, match="no definition of nope"):
        find_definition(index_of(root), "nope")


@pytest.mark.parametrize("name", ["a b", "x;rm", "", "1abc"])
def test_a_name_must_be_a_plain_identifier(tmp_path, name):
    root = write(tmp_path, {"app.py": "x = 1\n"})
    with pytest.raises(ToolError, match="plain identifier"):
        find_definition(index_of(root), name)
