"""AI code review agent: LLM + RAG + two-stage validation.

Standard library only. See CLAUDE.md for rules and README.md for usage.
"""

from __future__ import annotations

import os
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

SKIP_DIRS = frozenset(
    {"node_modules", "vendor", ".git", "__pycache__", "venv", ".venv", "dist", "build", "target"}
)
SKIP_SUFFIXES = (".min.js", ".min.css")
DEFAULT_MAX_BYTES = 200_000
LANGUAGE_BY_EXT: dict[str, str] = {
    ".py": "Python",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".java": "Java",
    ".go": "Go",
    ".cs": "C#",
    ".c": "C/C++",
    ".h": "C/C++",
    ".cc": "C/C++",
    ".cpp": "C/C++",
    ".hpp": "C/C++",
    ".rb": "Ruby",
    ".php": "PHP",
    ".rs": "Rust",
    ".kt": "Kotlin",
    ".swift": "Swift",
    ".scala": "Scala",
    ".sh": "Shell",
    ".sql": "SQL",
}


@dataclass(frozen=True)
class SourceFile:
    path: Path  # absolute, used when reading the file later
    rel: str  # relative to the repo root, POSIX style
    language: str
    size: int


@dataclass
class ScanResult:
    files: list[SourceFile] = field(default_factory=list)
    skipped: Counter[str] = field(default_factory=Counter)  # reason -> count


def safe_join(root: Path, rel: str) -> Path:
    """Return root/rel, or raise ValueError if it resolves outside root.

    resolve() follows symlinks, so a link that points out of the repo is caught too.
    """
    base = root.resolve()
    target = (base / rel).resolve()
    if not target.is_relative_to(base):
        raise ValueError(f"path escapes the repository root: {rel}")
    return target


def _skip_reason(path: Path, max_bytes: int) -> str | None:
    """Return why a supported-language file must be skipped, or None to keep it."""
    try:
        if path.stat().st_size > max_bytes:
            return "too large"
        with path.open("rb") as fh:
            if b"\x00" in fh.read(8192):  # NUL bytes in the first 8 KB: treat as binary
                return "binary"
    except OSError:
        return "unreadable"
    return None


def scan_repo(root: Path, max_bytes: int = DEFAULT_MAX_BYTES) -> ScanResult:
    """List the files worth reviewing under root, counting every skip by reason.

    Never follows symlinks. Files with an unsupported extension are out of scope,
    not skipped, so they are not counted.
    """
    base = root.resolve()
    result = ScanResult()

    def on_walk_error(_err: OSError) -> None:
        result.skipped["unreadable directory"] += 1

    for dirpath, dirnames, filenames in os.walk(base, onerror=on_walk_error):
        current = Path(dirpath)
        kept_dirs = []
        for name in sorted(dirnames):
            if (current / name).is_symlink():
                result.skipped["symlink"] += 1
            elif name in SKIP_DIRS:
                result.skipped["vendored or generated directory"] += 1
            else:
                kept_dirs.append(name)
        dirnames[:] = kept_dirs  # in-place: os.walk only descends into what is left
        for name in sorted(filenames):
            path = current / name
            language = LANGUAGE_BY_EXT.get(path.suffix.lower())
            if language is None:
                continue
            if path.is_symlink():
                result.skipped["symlink"] += 1
            elif name.endswith(SKIP_SUFFIXES):
                result.skipped["minified"] += 1
            elif (reason := _skip_reason(path, max_bytes)) is not None:
                result.skipped[reason] += 1
            else:
                rel = path.relative_to(base).as_posix()
                result.files.append(SourceFile(path, rel, language, path.stat().st_size))
    return result


def load_dotenv(path: str | Path = ".env") -> list[str]:
    """Load KEY=VALUE lines from a .env file into os.environ.

    Variables already set in the environment win. A missing file is not an
    error. Values are never echoed: the return value lists only the names set.
    """
    env_path = Path(path)
    if not env_path.is_file():
        return []
    loaded: list[str] = []
    for lineno, raw in enumerate(env_path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not key.isidentifier():
            # Report the line number only: the line may hold a secret.
            raise ValueError(f"{env_path}:{lineno}: expected KEY=VALUE")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return loaded


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. The review pipeline is added in later steps."""
    load_dotenv()
    return 0


if __name__ == "__main__":
    sys.exit(main())
