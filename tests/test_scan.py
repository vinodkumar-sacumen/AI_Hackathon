from __future__ import annotations

import os
from pathlib import Path

import pytest

from code_review_engine import safe_join, scan_repo

needs_symlinks = pytest.mark.skipif(
    os.name == "nt", reason="creating symlinks needs extra rights on Windows"
)


def make_tree(root: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return root


@pytest.mark.parametrize(
    ("ext", "language"),
    [(".py", "Python"), (".ts", "TypeScript"), (".h", "C/C++"), (".sql", "SQL")],
)
def test_language_detected_by_extension(tmp_path, ext, language):
    make_tree(tmp_path, {f"a{ext}": b"x = 1\n"})
    [found] = scan_repo(tmp_path).files
    assert found.language == language


def test_unknown_extension_is_out_of_scope_not_skipped(tmp_path):
    make_tree(tmp_path, {"README.md": b"hi\n", "logo.png": b"\x89PNG"})
    result = scan_repo(tmp_path)
    assert result.files == []
    assert not result.skipped


@needs_symlinks
def test_ac04_skips_vendored_minified_binary_and_symlinks(tmp_path):
    make_tree(
        tmp_path,
        {
            "src/app.py": b"print('hi')\n",
            "node_modules/pkg/index.js": b"module.exports = 1;\n",
            "vendor/lib/lib.go": b"package lib\n",
            "static/app.min.js": b"var a=1;",
            "tools/blob.py": b"\x00\x01\x02",
        },
    )
    (tmp_path / "linked.py").symlink_to(tmp_path / "src" / "app.py")

    result = scan_repo(tmp_path)

    assert [f.rel for f in result.files] == ["src/app.py"]
    assert dict(result.skipped) == {
        "vendored or generated directory": 2,
        "minified": 1,
        "binary": 1,
        "symlink": 1,
    }


def test_size_cap(tmp_path):
    make_tree(tmp_path, {"small.py": b"x" * 200, "big.py": b"x" * 201})
    result = scan_repo(tmp_path, max_bytes=200)
    assert [f.rel for f in result.files] == ["small.py"]
    assert result.skipped["too large"] == 1


def test_empty_repo_gives_no_files(tmp_path):
    result = scan_repo(tmp_path)
    assert result.files == []
    assert not result.skipped


def test_safe_join_accepts_a_path_inside_the_root(tmp_path):
    assert safe_join(tmp_path, "src/app.py") == tmp_path.resolve() / "src" / "app.py"


def test_safe_join_rejects_parent_escape(tmp_path):
    with pytest.raises(ValueError, match="escapes"):
        safe_join(tmp_path, "../../etc/passwd")


@needs_symlinks
def test_safe_join_rejects_symlink_escape(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "link").symlink_to(outside)
    with pytest.raises(ValueError, match="escapes"):
        safe_join(repo, "link/secret.txt")
