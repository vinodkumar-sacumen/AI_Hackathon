from __future__ import annotations

from code_review_engine import BOUNDARY_BY_LANGUAGE, LANGUAGE_BY_EXT, SourceFile, chunk_file


def source(tmp_path, name, text, language):
    path = tmp_path / name
    path.write_bytes(text.encode())
    return SourceFile(path, name, language, path.stat().st_size)


def spans(chunks):
    return [(c.symbol, c.start, c.end) for c in chunks]


def test_every_non_python_language_has_a_rule():
    assert set(BOUNDARY_BY_LANGUAGE) == set(LANGUAGE_BY_EXT.values()) - {"Python"}


def test_javascript_functions_and_classes(tmp_path):
    text = "const x = 1;\n\nfunction alpha() {\n  return 1;\n}\n\nclass Beta {\n}\n"
    chunks, by_symbol = chunk_file(source(tmp_path, "a.js", text, "JavaScript"))
    assert by_symbol
    assert spans(chunks) == [("module", 1, 2), ("alpha", 3, 6), ("Beta", 7, 8)]


def test_javascript_callbacks_are_not_boundaries(tmp_path):
    text = "function outer() {\n  function() {}\n}\n"
    chunks, _ = chunk_file(source(tmp_path, "b.js", text, "JavaScript"))
    assert spans(chunks) == [("outer", 1, 3)]


def test_go_functions_and_methods(tmp_path):
    text = (
        "package demo\n\nfunc Add(a, b int) int {\n\treturn a + b\n}\n\n"
        "func (c Counter) Reset() {\n\tc.n = 0\n}\n"
    )
    chunks, _ = chunk_file(source(tmp_path, "demo.go", text, "Go"))
    assert spans(chunks) == [("module", 1, 2), ("Add", 3, 6), ("Reset", 7, 9)]


def test_ruby_def_and_class(tmp_path):
    text = "def greet\n  puts 'hi'\nend\n\nclass Person\nend\n"
    chunks, _ = chunk_file(source(tmp_path, "g.rb", text, "Ruby"))
    assert spans(chunks) == [("greet", 1, 4), ("Person", 5, 6)]


def test_sql_statements_start_chunks_in_any_case(tmp_path):
    text = "CREATE TABLE users (id int);\n\nselect * from users;\n"
    chunks, _ = chunk_file(source(tmp_path, "s.sql", text, "SQL"))
    assert spans(chunks) == [("block", 1, 2), ("block", 3, 3)]


def test_shell_function_is_named(tmp_path):
    text = "#!/bin/sh\nfunction deploy {\n  echo hi\n}\n"
    chunks, _ = chunk_file(source(tmp_path, "d.sh", text, "Shell"))
    assert spans(chunks) == [("module", 1, 1), ("deploy", 2, 4)]


def test_long_javascript_function_is_windowed(tmp_path):
    text = "function big() {\n" + "  x = 1;\n" * 119 + "}\n"  # 121 lines
    chunks, _ = chunk_file(source(tmp_path, "big.js", text, "JavaScript"))
    assert [(c.symbol, c.start, c.end) for c in chunks] == [("big", 1, 80), ("big", 71, 121)]


def test_c_function_without_keyword_falls_back_to_windows(tmp_path):
    text = "int main(void) {\n  return 0;\n}\n"
    chunks, by_symbol = chunk_file(source(tmp_path, "m.c", text, "C/C++"))
    assert not by_symbol  # known gap: return-type-first functions have no keyword
    assert chunks[0].symbol == "file"


def test_empty_file_gives_no_chunks(tmp_path):
    chunks, _ = chunk_file(source(tmp_path, "empty.js", "", "JavaScript"))
    assert chunks == []
