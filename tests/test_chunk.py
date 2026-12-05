from __future__ import annotations

from code_review_engine import SourceFile, _windows, chunk_file


def source(tmp_path, name, text, language="Python", data=None):
    path = tmp_path / name
    path.write_bytes(data if data is not None else text.encode())
    return SourceFile(path, name, language, path.stat().st_size)


def test_window_boundaries():
    assert _windows(1, 80) == [(1, 80)]
    assert _windows(1, 81) == [(1, 80), (71, 81)]


def test_ac05_long_function_gives_overlapping_windows(tmp_path):
    text = "def big():\n" + "    x = 1\n" * 299  # 300 lines in one function
    chunks, by_symbol = chunk_file(source(tmp_path, "big.py", text))

    assert by_symbol
    assert [(c.start, c.end) for c in chunks] == [
        (1, 80),
        (71, 150),
        (141, 220),
        (211, 290),
        (281, 300),
    ]
    lines = text.splitlines()
    for c in chunks:
        assert c.end - c.start + 1 <= 80
        assert c.symbol == "big"
        assert c.text == "\n".join(lines[c.start - 1 : c.end])  # exact source lines
    covered = set()
    for c in chunks:
        covered.update(range(c.start, c.end + 1))
    assert covered == set(range(1, 301))  # no line is missed


def test_ac06_syntax_error_uses_fixed_windows_without_crashing(tmp_path):
    text = "def broken(:\n" + "    x = 1\n" * 99
    chunks, by_symbol = chunk_file(source(tmp_path, "bad.py", text))

    assert not by_symbol
    total = len(text.splitlines())
    assert chunks
    assert all(1 <= c.start <= c.end <= total for c in chunks)
    assert chunks[0].symbol == "file"


def test_nul_bytes_fall_back_instead_of_crashing(tmp_path):
    chunks, by_symbol = chunk_file(source(tmp_path, "nul.py", "", data=b"x = 1\x00\n"))
    assert chunks
    assert not by_symbol


def test_decorator_belongs_to_its_function(tmp_path):
    text = "import os\n\n@cache\ndef f():\n    return 1\n"
    chunks, _ = chunk_file(source(tmp_path, "d.py", text))
    f = [c for c in chunks if c.symbol == "f"][0]
    assert (f.start, f.end) == (3, 5)


def test_long_class_is_split_by_method(tmp_path):
    body_a = "    def a(self):\n" + "        x = 1\n" * 45
    body_b = "    def b(self):\n" + "        x = 2\n" * 45
    text = "class Big:\n" + body_a + body_b  # 93 lines: too long for one chunk
    chunks, _ = chunk_file(source(tmp_path, "big_class.py", text))

    assert [(c.symbol, c.start, c.end) for c in chunks] == [
        ("Big", 1, 1),
        ("Big.a", 2, 47),
        ("Big.b", 48, 93),
    ]


def test_module_code_is_kept(tmp_path):
    text = "import os\n\nX = 1\n\ndef f():\n    pass\n"
    chunks, _ = chunk_file(source(tmp_path, "m.py", text))
    assert [(c.symbol, c.start, c.end) for c in chunks] == [("module", 1, 4), ("f", 5, 6)]


def test_file_without_declarations_uses_fixed_windows(tmp_path):
    text = "var a = 1;\n" * 100
    chunks, by_symbol = chunk_file(source(tmp_path, "a.js", text, language="JavaScript"))
    assert not by_symbol
    assert [(c.start, c.end) for c in chunks] == [(1, 80), (71, 100)]


def test_empty_file_gives_no_chunks(tmp_path):
    chunks, _ = chunk_file(source(tmp_path, "empty.py", ""))
    assert chunks == []


def test_undecodable_bytes_do_not_crash(tmp_path):
    chunks, by_symbol = chunk_file(source(tmp_path, "bytes.py", "", data=b"x = '\xff\xfe'\n"))
    assert chunks
    assert by_symbol
