from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

import pytest

from code_review_engine import InputError, clone_repo, main, resolve_source, scan_repo

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
}


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=cwd, env=GIT_ENV, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def make_repo(path: Path, files: dict[str, str]) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-q")
    for rel, text in files.items():
        (path / rel).parent.mkdir(parents=True, exist_ok=True)
        (path / rel).write_text(text)
    git(path, "add", ".")
    git(path, "commit", "-qm", "init")
    return path


def scanned(source: str) -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        return sorted(f.rel for f in scan_repo(resolve_source(source, Path(tmp))).files)


@needs_git
def test_folder_zip_and_url_give_the_same_files(tmp_path):
    files = {"src/app.py": "print(1)\n", "lib/util.js": "var a;\n"}
    repo = make_repo(tmp_path / "repo", files)
    archive = tmp_path / "repo.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for rel, text in files.items():
            zf.writestr(rel, text)
    expected = ["lib/util.js", "src/app.py"]
    assert scanned(str(repo)) == expected
    assert scanned(str(archive)) == expected
    assert scanned(repo.as_uri()) == expected


@needs_git
def test_clone_is_shallow(tmp_path):
    repo = make_repo(tmp_path / "repo", {"a.py": "x = 1\n"})
    (repo / "a.py").write_text("x = 2\n")
    git(repo, "commit", "-qam", "second")
    dest = tmp_path / "clone"
    clone_repo(repo.as_uri(), dest)
    assert git(dest, "rev-list", "--count", "HEAD") == "1"


@needs_git
def test_unreachable_url_is_one_line_exit_2_and_no_temp_folders(tmp_path, monkeypatch, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    missing = (tmp_path / "gone").as_uri()
    assert main([missing]) == 2
    err = capsys.readouterr().err.strip().splitlines()
    assert len(err) == 1
    assert err[0].startswith(f"error: could not clone {missing}")
    assert list(scratch.iterdir()) == []


@needs_git
def test_credentials_never_appear_in_the_error(tmp_path):
    url = "https://user:SECRET@127.0.0.1:9/repo.git"  # port 9 is closed: fails at once
    with pytest.raises(InputError) as err:
        clone_repo(url, tmp_path / "clone")
    assert "SECRET" not in str(err.value)
    assert "https://***@127.0.0.1:9/repo.git" in str(err.value)


def test_refused_url_never_runs_git(tmp_path, monkeypatch):
    def must_not_run(*args, **kwargs):
        raise AssertionError("git must not run for a refused URL")

    monkeypatch.setattr(subprocess, "run", must_not_run)
    with pytest.raises(InputError, match="::"):
        clone_repo("ext::sh -c touch% /tmp/x", tmp_path / "clone")


def test_timeout_gives_a_clear_message(tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda _name: "/usr/bin/git")

    def too_slow(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="git", timeout=1)

    monkeypatch.setattr(subprocess, "run", too_slow)
    with pytest.raises(InputError, match="timed out after 300 s"):
        clone_repo("https://example.com/r.git", tmp_path / "clone")


def test_missing_git_gives_a_clear_message(tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    with pytest.raises(InputError, match="git is required"):
        clone_repo("https://example.com/r.git", tmp_path / "clone")
