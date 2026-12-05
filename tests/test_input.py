from __future__ import annotations

import stat
import tempfile
import zipfile
from pathlib import Path

import pytest

from code_review_engine import InputError, extract_zip, main, resolve_source, scan_repo


def build_zip(path: Path, members: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return path


def files_in(source: str) -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        root = resolve_source(source, Path(tmp))
        return sorted(f.rel for f in scan_repo(root).files)


def test_zip_and_folder_give_the_same_files(tmp_path):
    members = {"src/app.py": b"print(1)\n", "lib/util.js": b"var a;\n"}
    folder = tmp_path / "repo"
    for name, data in members.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(data)
    archive = build_zip(tmp_path / "repo.zip", members)
    assert files_in(str(archive)) == files_in(str(folder)) == ["lib/util.js", "src/app.py"]


def test_path_escape_is_rejected_and_nothing_is_written(tmp_path):
    archive = build_zip(tmp_path / "evil.zip", {"ok.py": b"x = 1\n", "../../evil.py": b"owned\n"})
    dest = tmp_path / "work" / "repo"
    dest.mkdir(parents=True)
    with pytest.raises(InputError, match="escapes"):
        extract_zip(archive, dest)
    assert not (tmp_path / "evil.py").exists()
    assert not (dest / "ok.py").exists()  # checked before any write, so no partial output


def test_absolute_member_name_is_rejected(tmp_path):
    archive = build_zip(tmp_path / "abs.zip", {"/tmp/cra-evil.py": b"owned\n"})
    dest = tmp_path / "out"
    dest.mkdir()
    with pytest.raises(InputError, match="escapes"):
        extract_zip(archive, dest)


def test_symlink_member_is_rejected(tmp_path):
    archive = tmp_path / "link.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        info = zipfile.ZipInfo("link.py")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(InputError, match="symlink"):
        extract_zip(archive, tmp_path)


def test_expansion_over_the_cap_is_rejected(tmp_path):
    archive = build_zip(tmp_path / "big.zip", {"big.py": b"x" * 100})
    dest = tmp_path / "out"
    dest.mkdir()
    with pytest.raises(InputError, match="more than 10 bytes"):
        extract_zip(archive, dest, max_bytes=10)


def test_not_a_zip_gives_a_clear_error(tmp_path):
    bogus = tmp_path / "fake.zip"
    bogus.write_bytes(b"not a zip")
    with pytest.raises(InputError, match="not a valid zip"):
        resolve_source(str(bogus), tmp_path)


def test_missing_path_exits_2_with_one_line_and_no_temp_folders(tmp_path, monkeypatch, capsys):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    missing = tmp_path / "nope"
    assert main([str(missing)]) == 2
    err_lines = capsys.readouterr().err.strip().splitlines()
    assert err_lines == [f"error: path not found: {missing}"]
    assert list(scratch.iterdir()) == []


def test_cli_scans_a_zip(tmp_path, capsys):
    archive = build_zip(tmp_path / "r.zip", {"src/app.py": b"print(1)\n"})
    assert main(["--list", str(archive)]) == 0
    out = capsys.readouterr().out
    assert "src/app.py" in out
    assert "files to review: 1" in out


def test_no_argument_is_a_usage_error(capsys):
    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code == 2
