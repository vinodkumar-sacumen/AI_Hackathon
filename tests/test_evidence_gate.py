from __future__ import annotations

from code_review_engine import Chunk, Finding, check_quote, chunk_repo, scan_repo

# Lines 10-14 of some file. Line 12 is the suspect one.
TEXT = "def run(a):\n    x = a\n    return x / 0\n    y = 1\n    return y\n"
CHUNK = Chunk(rel="app.py", start=10, end=14, symbol="run", text=TEXT)


def claim(quote, start, end):
    return Finding(
        file="app.py",
        line_start=start,
        line_end=end,
        category="bug",
        severity="high",
        title="t",
        evidence_quote=quote,
        explanation="e",
    )


def test_a_quote_on_the_claimed_line_is_accepted():
    assert check_quote(claim("return x / 0", 12, 12), CHUNK) is None


def test_a_quote_with_different_spacing_is_rejected():
    reason = check_quote(claim("return x/0", 12, 12), CHUNK)
    assert reason == "quote not found at lines 12-12"


def test_a_quote_that_exists_on_other_lines_is_rejected_with_the_real_lines():
    reason = check_quote(claim("return y", 12, 12), CHUNK)
    assert reason == "quote found at lines 14-14, not the claimed 12-12"


def test_a_multi_line_quote_with_exact_newlines_is_accepted():
    quote = "    x = a\n    return x / 0"
    assert check_quote(claim(quote, 11, 12), CHUNK) is None


def test_a_multi_line_quote_with_changed_indentation_is_rejected():
    assert check_quote(claim("x = a\nreturn x / 0", 11, 12), CHUNK) == (
        "quote not found at lines 11-12"
    )


def test_the_first_line_of_a_quote_must_keep_its_indentation():
    # The suspect line has four spaces; two spaces do not match at a line start.
    assert check_quote(claim("  return x / 0", 12, 12), CHUNK) == ("quote not found at lines 12-12")


def test_trailing_spaces_are_forgiven():
    assert check_quote(claim("return x / 0   ", 12, 12), CHUNK) is None


def test_crlf_line_endings_are_forgiven():
    crlf = Chunk(rel="app.py", start=10, end=14, symbol="run", text=TEXT.replace("\n", "\r\n"))
    assert check_quote(claim("return x / 0", 12, 12), crlf) is None


def test_a_blank_quote_is_rejected():
    assert check_quote(claim("\n   \n", 12, 12), CHUNK) == "quote is blank"


def test_a_quote_not_in_the_chunk_at_all_is_rejected():
    assert check_quote(claim("print(1)", 12, 12), CHUNK) == "quote not found at lines 12-12"


def test_the_chunk_text_is_exactly_the_claimed_file_lines(tmp_path):
    # Long enough for overlapping windows; every window must match the file's own lines.
    body = "".join(f"    x{i} = {i}\n" for i in range(120))
    path = tmp_path / "long.py"
    path.write_text("def long():\n" + body)
    chunks, _ = chunk_repo(scan_repo(tmp_path))
    file_lines = path.read_text().splitlines()
    assert len(chunks) > 1
    for chunk in chunks:
        assert chunk.text.splitlines() == file_lines[chunk.start - 1 : chunk.end]
