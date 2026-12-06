"""AI code review agent: LLM + RAG + two-stage validation.

Standard library only. See CLAUDE.md for rules and README.md for usage.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import hashlib
import html
import json
import math
import os
import random
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

SKIP_DIRS = frozenset(
    {"node_modules", "vendor", ".git", "__pycache__", "venv", ".venv", "dist", "build", "target"}
)
SKIP_SUFFIXES = (".min.js", ".min.css")
DEFAULT_MAX_BYTES = 200_000
MAX_EXTRACT_BYTES = 500 * 1024 * 1024  # total uncompressed size allowed from one zip
CLONE_TIMEOUT_S = 300  # seconds before a clone is abandoned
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


class InputError(Exception):
    """A problem with what the user passed in: printed as one line, exit 2."""


def extract_zip(archive: Path, dest: Path, max_bytes: int = MAX_EXTRACT_BYTES) -> None:
    """Extract archive into dest, or extract nothing.

    Zip member names are untrusted. Every member is checked before any file is
    written, so a bad archive leaves no partial output. Absolute names, '..' parts
    (anything resolving outside dest) and symlinks are refused.
    """
    base = dest.resolve()
    try:
        zf = zipfile.ZipFile(archive)
    except zipfile.BadZipFile as err:
        raise InputError(f"not a valid zip archive: {archive.name}") from err
    with zf:
        members: list[tuple[zipfile.ZipInfo, Path]] = []
        for member in zf.infolist():
            if stat.S_ISLNK(member.external_attr >> 16):
                raise InputError(f"archive contains a symlink: {member.filename}")
            target = (base / member.filename).resolve()
            if not target.is_relative_to(base):
                raise InputError(f"archive member escapes the destination: {member.filename}")
            members.append((member, target))

        written = 0  # counts real bytes, because the size in the zip header can lie
        for member, target in members:
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member) as src, target.open("wb") as dst:
                while chunk := src.read(65536):
                    written += len(chunk)
                    if written > max_bytes:
                        raise InputError(f"archive expands to more than {max_bytes} bytes")
                    dst.write(chunk)


def resolve_source(arg: str, tmp: Path) -> Path:
    """Return a local folder to scan: the folder itself, or the extracted zip."""
    path = Path(arg)
    if path.is_dir():
        return path
    if path.is_file() and path.suffix.lower() == ".zip":
        dest = tmp / "repo"
        dest.mkdir()
        extract_zip(path, dest)
        return dest
    if is_git_url(arg):  # after the local checks, so a local path is never read as a URL
        dest = tmp / "repo"  # git creates this folder itself, so it must not exist yet
        clone_repo(arg, dest)
        return dest
    if path.exists():
        raise InputError(f"not a folder or .zip archive: {arg}")
    raise InputError(f"path not found: {arg}")


MAX_CHUNK_LINES = 80
OVERLAP_LINES = 10  # each window repeats this many lines of the previous one


@dataclass(frozen=True)
class Chunk:
    rel: str
    start: int  # absolute line number, 1-based, inclusive
    end: int
    symbol: str  # "load", "Thing.method", "module" (code outside any definition), or "file"
    text: str


def _windows(start: int, end: int) -> list[tuple[int, int]]:
    """Split lines start..end into windows of at most MAX_CHUNK_LINES, overlapping."""
    if end - start + 1 <= MAX_CHUNK_LINES:
        return [(start, end)]
    step = MAX_CHUNK_LINES - OVERLAP_LINES
    spans: list[tuple[int, int]] = []
    for first in range(start, end + 1, step):
        last = min(first + MAX_CHUNK_LINES - 1, end)
        spans.append((first, last))
        if last == end:
            break
    return spans


def _start_line(node: ast.stmt) -> int:
    """First line of a definition, counting its decorators."""
    decorators: list[ast.expr] = list(getattr(node, "decorator_list", []))
    return min([node.lineno, *(d.lineno for d in decorators)])


def _end_line(node: ast.stmt) -> int:
    return node.end_lineno or node.lineno


def _split_class(node: ast.ClassDef, start: int) -> list[tuple[int, int, str]]:
    """A long class becomes its header plus one span per method, named Class.method."""
    methods = [n for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    if not methods:
        return [(start, _end_line(node), node.name)]
    spans = [(start, _start_line(methods[0]) - 1, node.name)]
    for method in methods:
        spans.append((_start_line(method), _end_line(method), f"{node.name}.{method.name}"))
    return spans


def _definitions(tree: ast.Module) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        start = _start_line(node)
        if isinstance(node, ast.ClassDef) and _end_line(node) - start + 1 > MAX_CHUNK_LINES:
            spans.extend(_split_class(node, start))
        else:
            spans.append((start, _end_line(node), node.name))
    return spans


def _with_gaps(spans: list[tuple[int, int, str]], lines: list[str]) -> list[tuple[int, int, str]]:
    """Add a 'module' span for each run of non-blank lines no definition covers."""
    covered: set[int] = set()
    for first, last, _ in spans:
        covered.update(range(first, last + 1))
    gaps: list[tuple[int, int, str]] = []
    n = len(lines)
    line_no = 1
    while line_no <= n:
        if line_no in covered:
            line_no += 1
            continue
        run_start = line_no
        while line_no <= n and line_no not in covered:
            line_no += 1
        if any(lines[i - 1].strip() for i in range(run_start, line_no)):
            gaps.append((run_start, line_no - 1, "module"))
    return sorted(spans + gaps)


def _chunks_for(rel: str, lines: list[str], spans: list[tuple[int, int, str]]) -> list[Chunk]:
    chunks: list[Chunk] = []
    for first, last, symbol in spans:
        for w_first, w_last in _windows(first, last):
            text = "\n".join(lines[w_first - 1 : w_last])
            chunks.append(Chunk(rel, w_first, w_last, symbol, text))
    return chunks


def _whole_file(rel: str, lines: list[str]) -> list[Chunk]:
    spans = [(1, len(lines), "file")] if lines else []
    return _chunks_for(rel, lines, spans)


def chunk_text(rel: str, text: str) -> tuple[list[Chunk], bool]:
    """Chunk Python source. Returns (chunks, by_symbol); by_symbol is False on fixed windows."""
    lines = text.splitlines()
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):  # ValueError: NUL bytes. Fall back, never crash.
        return _whole_file(rel, lines), False
    return _chunks_for(rel, lines, _with_gaps(_definitions(tree), lines)), True


# Boundary rules are heuristics, not parsers. A wrong boundary costs recall (a split
# function reads as a fragment), never precision: the evidence gate rejects quotes
# that are not in the file, so a boundary cannot invent a finding.
_MODIFIERS = (
    r"(?:(?:export|public|private|protected|internal|static|final|abstract|async|override"
    r"|default|pub)\s+)*"
)
_BRACE_DECL = re.compile(
    r"^\s*"
    + _MODIFIERS
    + r"(?:function|class|interface|struct|enum|impl|fn|func|trait|object)\s+"
    + r"(?:\([^)]*\)\s*)?[A-Za-z_]"  # optional Go receiver, then an identifier
)
_RUBY_DECL = re.compile(r"^\s*(?:def|class|module)\s+[A-Za-z_]")
_SHELL_DECL = re.compile(r"^\s*(?:function\s+[A-Za-z_]|[A-Za-z_][\w-]*\s*\(\))")
_SQL_DECL = re.compile(r"^(?:CREATE|ALTER|SELECT|INSERT|UPDATE|DELETE|WITH)\b", re.IGNORECASE)
_NAME = re.compile(
    r"\b(?:function|class|interface|struct|enum|impl|fn|func|trait|object|def|module)\s+"
    + r"(?:\([^)]*\)\s*)?([A-Za-z_][\w.:]*)"
)
BOUNDARY_BY_LANGUAGE: dict[str, re.Pattern[str]] = {
    **dict.fromkeys(
        (
            "JavaScript",
            "TypeScript",
            "Java",
            "Go",
            "C#",
            "C/C++",
            "Rust",
            "Kotlin",
            "Swift",
            "Scala",
            "PHP",
        ),
        _BRACE_DECL,
    ),
    "Ruby": _RUBY_DECL,
    "Shell": _SHELL_DECL,
    "SQL": _SQL_DECL,
}


def _name_of(line: str) -> str:
    match = _NAME.search(line)
    return match.group(1) if match else "block"


def chunk_by_pattern(rel: str, lines: list[str], pattern: re.Pattern[str]) -> list[Chunk] | None:
    """Split at each line the pattern starts with. None when the file has no boundary."""
    starts = [number for number, line in enumerate(lines, 1) if pattern.match(line)]
    if not starts:
        return None
    spans: list[tuple[int, int, str]] = []
    if starts[0] > 1 and any(line.strip() for line in lines[: starts[0] - 1]):
        spans.append((1, starts[0] - 1, "module"))  # code before the first declaration
    bounds = starts + [len(lines) + 1]
    for first, following in zip(bounds, bounds[1:]):
        spans.append((first, following - 1, _name_of(lines[first - 1])))
    return _chunks_for(rel, lines, spans)


def chunk_file(source: SourceFile) -> tuple[list[Chunk], bool]:
    """Read and chunk one scanned file. Returns (chunks, by_symbol)."""
    text = source.path.read_text(encoding="utf-8", errors="replace")
    if source.language == "Python":
        return chunk_text(source.rel, text)
    lines = text.splitlines()
    pattern = BOUNDARY_BY_LANGUAGE.get(source.language)
    chunks = chunk_by_pattern(source.rel, lines, pattern) if pattern else None
    if chunks is None:
        return _whole_file(source.rel, lines), False
    return chunks, True


_WORD = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_STRUCTURAL = frozenset({"module", "file", "block"})  # chunk symbols that name nothing


def tokenize(text: str) -> list[str]:
    """Split identifiers into lowercase words: getUserName -> get, user, name."""
    return [m.group(0).lower() for m in _WORD.finditer(text)]


def chunk_id(chunk: Chunk) -> str:
    return f"{chunk.rel}:{chunk.start}-{chunk.end}"


def _vector(counts: Counter[str], idf: dict[str, float]) -> dict[str, float]:
    """TF-IDF weights scaled to length 1, so cosine similarity is a plain dot product."""
    raw = {term: count * idf[term] for term, count in counts.items() if term in idf}
    norm = math.sqrt(sum(w * w for w in raw.values()))
    return {term: w / norm for term, w in raw.items()} if norm else {}


def _names_for(symbol: str) -> list[str]:
    if symbol in _STRUCTURAL:
        return []
    names = [symbol]
    if "." in symbol:
        names.append(symbol.rsplit(".", 1)[1])  # Thing.method is also found as method
    return names


@dataclass
class Index:
    chunks: dict[str, Chunk]
    idf: dict[str, float]
    vectors: dict[str, dict[str, float]]
    symbols: dict[str, list[str]]

    def similar(self, text: str, k: int = 5) -> list[tuple[str, float]]:
        """The k chunk ids most similar to text, best first. Zero scores are dropped."""
        query = _vector(Counter(tokenize(text)), self.idf)
        scored: list[tuple[str, float]] = []
        for cid, vec in self.vectors.items():
            score = sum(w * vec.get(term, 0.0) for term, w in query.items())
            if score > 0:
                scored.append((cid, score))
        scored.sort(key=lambda item: (-item[1], item[0]))  # ties broken by id: deterministic
        return scored[:k]

    def lookup(self, name: str) -> list[Chunk]:
        return [self.chunks[cid] for cid in self.symbols.get(name, [])]


def build_index(chunks: list[Chunk]) -> Index:
    ids = [chunk_id(c) for c in chunks]
    counts = {cid: Counter(tokenize(c.text)) for cid, c in zip(ids, chunks)}
    df: Counter[str] = Counter()  # in how many chunks each word appears
    for term_counts in counts.values():
        df.update(term_counts.keys())
    n = len(chunks)
    idf = {term: math.log((1 + n) / (1 + d)) + 1 for term, d in df.items()}
    vectors = {cid: _vector(term_counts, idf) for cid, term_counts in counts.items()}
    symbols: dict[str, list[str]] = {}
    for cid, chunk in zip(ids, chunks):
        for name in _names_for(chunk.symbol):
            symbols.setdefault(name, []).append(cid)
    return Index(dict(zip(ids, chunks)), idf, vectors, symbols)


def chunk_repo(scan: ScanResult) -> tuple[list[Chunk], list[str]]:
    """Chunk every scanned file. Returns (chunks, files that could not be read)."""
    chunks: list[Chunk] = []
    failures: list[str] = []
    for source in scan.files:
        try:
            file_chunks, _ = chunk_file(source)
        except OSError:
            failures.append(source.rel)  # reported as not reviewed, never a crash
            continue
        chunks.extend(file_chunks)
    return chunks, failures


_CALL = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
# text just before a name that makes it a declaration, not a call: "def load(", "int main("
_DECLARED_BEFORE = re.compile(
    r"\b(?:def|function|func|fn|class|sub|void|int|char|double|float|bool|str)\s+"
    r"(?:\([^)]*\)\s*)?$"
)
_IMPORT = re.compile(r"^\s*(?:import\b|from\s+\S+\s+import\b|#include\b|using\b|require\b|use\b)")
CONTEXT_BUDGET = 6000  # characters of context per chunk, roughly 1,500 tokens
MAX_CALLEES = 3
MAX_CALLERS = 2
MAX_DEFINITIONS = 3  # a name defined more often than this is too ambiguous to link
CALLEE_LINES = 10  # a linked definition is shown as its signature and first lines
SIMILAR_K = 2  # at most this many similar chunks per chunk
SIMILAR_THRESHOLD = 0.2  # weaker matches are noise; tuned against the answer key in Step 13


@dataclass(frozen=True)
class ContextItem:
    rel: str
    start: int
    end: int
    label: str  # where it came from, e.g. "app/db.py:6-7 (defines connect())"
    text: str


@dataclass
class LinkIndex:
    index: Index
    callers: dict[str, list[Chunk]]  # name -> chunks that call it
    imports: dict[str, list[ContextItem]]  # file -> its import lines


def called_names(text: str) -> list[str]:
    """Names followed by '(' in text, each once, in order of first appearance."""
    names: list[str] = []
    for match in _CALL.finditer(text):
        line_start = text.rfind("\n", 0, match.start()) + 1
        if _DECLARED_BEFORE.search(text[line_start : match.start()]):
            continue  # a declaration of the name, not a call to it
        if match.group(1) not in names:
            names.append(match.group(1))
    return names


def _overlaps(item: ContextItem, chunk: Chunk) -> bool:
    """True if the item is (part of) the chunk under review: never send a chunk to itself."""
    return item.rel == chunk.rel and item.start <= chunk.end and chunk.start <= item.end


def _head(chunk: Chunk) -> str:
    return "\n".join(chunk.text.splitlines()[:CALLEE_LINES])


def _first_per_definition(chunks: list[Chunk]) -> list[Chunk]:
    """One chunk per definition: the windows of a long function count as one."""
    best: dict[tuple[str, str], Chunk] = {}
    for c in chunks:
        key = (c.rel, c.symbol)
        if key not in best or c.start < best[key].start:
            best[key] = c
    return sorted(best.values(), key=lambda c: (c.rel, c.start))


def _definition_count(index: Index, name: str) -> int:
    chunks = [index.chunks[cid] for cid in index.symbols.get(name, [])]
    return len({(c.rel, c.symbol) for c in chunks})


def _import_items(chunks: list[Chunk]) -> dict[str, list[ContextItem]]:
    items: dict[str, list[ContextItem]] = {}
    for c in chunks:
        if c.symbol != "module":
            continue
        lines = c.text.splitlines()
        hits = [i for i, line in enumerate(lines) if _IMPORT.match(line)]
        if not hits:
            continue
        first, last = c.start + hits[0], c.start + hits[-1]
        text = "\n".join(lines[hits[0] : hits[-1] + 1])
        label = f"{c.rel}:{first}-{last} (file imports)"
        items.setdefault(c.rel, []).append(ContextItem(c.rel, first, last, label, text))
    return items


def callers_by_name(chunks: list[Chunk]) -> dict[str, list[Chunk]]:
    callers: dict[str, list[Chunk]] = {}
    for c in chunks:
        for name in called_names(c.text):
            callers.setdefault(name, []).append(c)
    return callers


def build_links(index: Index) -> LinkIndex:
    chunks = list(index.chunks.values())
    return LinkIndex(index, callers_by_name(chunks), _import_items(chunks))


def _callee_items(chunk: Chunk, index: Index) -> list[ContextItem]:
    """Definitions of the functions this chunk calls, when the name is not ambiguous."""
    items: list[ContextItem] = []
    seen: set[tuple[str, int, int]] = set()
    for name in called_names(chunk.text):
        defs = _definition_count(index, name)
        if defs == 0 or defs > MAX_DEFINITIONS:
            continue
        targets = _first_per_definition([index.chunks[cid] for cid in index.symbols[name]])
        for target in targets:
            key = (target.rel, target.start, target.end)
            label = f"{target.rel}:{target.start}-{target.end} (defines {name}())"
            item = ContextItem(target.rel, target.start, target.end, label, _head(target))
            if key in seen or _overlaps(item, chunk):
                continue
            seen.add(key)
            items.append(item)
    return items[:MAX_CALLEES]


def _call_window(caller: Chunk, name: str) -> tuple[int, int, int, str]:
    """(call line, first line, last line, text): the call line with two lines either side."""
    lines = caller.text.splitlines()
    pattern = re.compile(rf"\b{re.escape(name)}\s*\(")
    for offset, line in enumerate(lines):
        if pattern.search(line):
            call = caller.start + offset
            first, last = max(caller.start, call - 2), min(caller.end, call + 2)
            text = "\n".join(lines[first - caller.start : last - caller.start + 1])
            return call, first, last, text
    return caller.start, caller.start, caller.end, _head(caller)  # should not happen


def _caller_items(chunk: Chunk, links: LinkIndex) -> list[ContextItem]:
    """Places that call this chunk's function, shown at the call itself."""
    if chunk.symbol in _STRUCTURAL:
        return []
    bare = chunk.symbol.rsplit(".", 1)[-1]
    defs = _definition_count(links.index, bare)
    if defs == 0 or defs > MAX_DEFINITIONS:
        return []
    items: list[ContextItem] = []
    seen: set[tuple[str, int]] = set()
    # every window is searched, so a call in the second half of a long function is found
    for caller in sorted(links.callers.get(bare, []), key=lambda c: (c.rel, c.start)):
        call, first, last, text = _call_window(caller, bare)
        if (caller.rel, call) in seen:
            continue
        seen.add((caller.rel, call))
        label = f"{caller.rel}:{call} (calls {bare}())"
        item = ContextItem(caller.rel, first, last, label, text)
        if not _overlaps(item, chunk):
            items.append(item)
    return items[:MAX_CALLERS]


def _similar_items(chunk: Chunk, index: Index) -> list[ContextItem]:
    """Chunks whose words are most alike, above the similarity threshold."""
    items: list[ContextItem] = []
    for cid, score in index.similar(chunk.text, k=SIMILAR_K + 2):  # +2: room for dropped ones
        if score < SIMILAR_THRESHOLD:
            break  # results are sorted best first, so the rest are weaker still
        other = index.chunks[cid]
        label = f"{other.rel}:{other.start}-{other.end} (similar code, score {score:.2f})"
        item = ContextItem(other.rel, other.start, other.end, label, _head(other))
        if not _overlaps(item, chunk):
            items.append(item)
        if len(items) == SIMILAR_K:
            break
    return items


def build_context(
    chunk: Chunk, links: LinkIndex, budget: int = CONTEXT_BUDGET
) -> list[ContextItem]:
    """Labelled context for one chunk, in priority order, within the character budget.

    Priority: the file's imports, then the definitions it calls, then its callers.
    An item that does not fit is skipped, and smaller items after it can still fit.
    """
    candidates = [
        *(i for i in links.imports.get(chunk.rel, []) if not _overlaps(i, chunk)),
        *_callee_items(chunk, links.index),
        *_caller_items(chunk, links),
        *_similar_items(chunk, links.index),
    ]
    chosen: list[ContextItem] = []
    placed: set[tuple[str, int, int]] = set()
    used = 0
    for item in candidates:
        key = (item.rel, item.start, item.end)
        if key in placed:
            continue  # the same code can be linked two ways: send it once
        if used + len(item.text) <= budget:
            chosen.append(item)
            placed.add(key)
            used += len(item.text)
    return chosen


PROVIDERS = ("anthropic", "openai", "openrouter", "openai-compatible")
DEFAULT_BASE_URLS = {
    "anthropic": "https://api.anthropic.com",
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
}
KEY_ENV = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
}


@dataclass(frozen=True)
class ModelConfig:
    provider: str
    model: str  # always named explicitly: a default could change under us
    base_url: str
    api_key: str | None = field(default=None, repr=False)  # never in a repr or a log
    temperature: float = 0.0  # 0: the most likely word each time
    max_tokens: int = 1024  # cap on the reply; a cut-off reply is invalid JSON
    timeout: float = 60.0
    top_p: float | None = None  # left unset: one sampling knob keeps behaviour easy to reason about
    top_k: int | None = None


@dataclass(frozen=True)
class Completion:
    text: str
    input_tokens: int
    output_tokens: int


class ProviderError(Exception):
    """A failed call. status is the HTTP status, or None for network and format errors.

    transient marks errors worth retrying (network, 429, 5xx). retry_after is the
    server's Retry-After wait in seconds, when it sent one.
    """

    def __init__(
        self,
        status: int | None,
        message: str,
        *,
        retry_after: float | None = None,
        transient: bool = False,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after
        self.transient = transient


def _retry_after(value: str | None) -> float | None:
    """Parse a Retry-After header given as seconds; an HTTP date is ignored (None)."""
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def load_config(
    env: Mapping[str, str],
    *,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
) -> ModelConfig:
    """Resolve settings: an explicit argument first, then the environment (and .env)."""
    provider = provider or env.get("CRA_PROVIDER")
    if not provider:
        raise InputError("no provider: set CRA_PROVIDER")
    if provider not in PROVIDERS:
        raise InputError(f"unknown provider '{provider}': choose from {', '.join(PROVIDERS)}")
    model = model or env.get("CRA_MODEL")
    if not model:
        raise InputError("no model: set CRA_MODEL (models are named, never defaulted)")
    url = base_url or env.get("CRA_BASE_URL") or DEFAULT_BASE_URLS.get(provider)
    if not url:
        raise InputError("openai-compatible needs a base URL: set CRA_BASE_URL")
    key_name = KEY_ENV.get(provider, "CRA_API_KEY")  # local servers may need no key
    key = env.get(key_name) or None
    if provider in KEY_ENV and key is None:
        raise InputError(f"missing API key: set {key_name}")
    return ModelConfig(provider, model, url.rstrip("/"), key)


def _describe(status: int, body: str, secret: str | None) -> str:
    if status in (401, 403):
        return f"authentication failed (HTTP {status}): check the API key"
    text = body[:200]
    if secret:
        text = text.replace(secret, "***")
    return f"HTTP {status}: {text}"


def _post(
    url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float, secret: str | None
) -> dict[str, Any]:
    # The URL comes from the user's own config (a provider or a local server), not from the repo.
    request = urllib.request.Request(  # noqa: S310
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        # The URL comes from the user's own config (a provider or a local server).
        with urllib.request.urlopen(request, timeout=timeout) as resp:  # noqa: S310
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as err:
        body = err.read().decode("utf-8", "replace")
        # 429 (rate limit) and 5xx (server trouble) may succeed later; 4xx otherwise will not.
        transient = err.code == 429 or err.code >= 500
        raise ProviderError(
            err.code,
            _describe(err.code, body, secret),
            retry_after=_retry_after(err.headers.get("Retry-After")),
            transient=transient,
        ) from None
    except OSError as err:  # URLError and timeouts are both OSError
        reason = str(getattr(err, "reason", err))
        if secret:
            reason = reason.replace(secret, "***")
        raise ProviderError(None, f"network error: {reason}", transient=True) from None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise ProviderError(None, "provider reply was not JSON") from None
    if not isinstance(data, dict):
        raise ProviderError(None, "provider reply had an unexpected shape")
    return data


def _anthropic(config: ModelConfig, system: str, messages: list[dict[str, str]]) -> Completion:
    payload: dict[str, Any] = {
        "model": config.model,
        "max_tokens": config.max_tokens,
        "temperature": config.temperature,
        "system": system,  # the rules: fixed for every chunk
        "messages": messages,  # the code lives here, never in the system part
    }
    if config.top_p is not None:
        payload["top_p"] = config.top_p
    if config.top_k is not None:
        payload["top_k"] = config.top_k
    headers = {"x-api-key": config.api_key or "", "anthropic-version": "2023-06-01"}
    data = _post(f"{config.base_url}/v1/messages", headers, payload, config.timeout, config.api_key)
    try:
        text = "".join(b["text"] for b in data["content"] if b.get("type") == "text")
        usage = data.get("usage", {})
        return Completion(
            text, int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0))
        )
    except (KeyError, TypeError, ValueError) as err:
        raise ProviderError(None, "provider reply had an unexpected shape") from err


def _openai(config: ModelConfig, system: str, messages: list[dict[str, str]]) -> Completion:
    payload: dict[str, Any] = {
        "model": config.model,
        "max_tokens": config.max_tokens,
        "temperature": config.temperature,
        "messages": [{"role": "system", "content": system}, *messages],
    }
    if config.top_p is not None:
        payload["top_p"] = config.top_p
    headers = {"Authorization": f"Bearer {config.api_key}"} if config.api_key else {}
    data = _post(
        f"{config.base_url}/chat/completions", headers, payload, config.timeout, config.api_key
    )
    try:
        text = data["choices"][0]["message"]["content"]
        usage = data.get("usage", {})
        if not isinstance(text, str):
            raise TypeError("content is not text")
        return Completion(
            text, int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))
        )
    except (KeyError, IndexError, TypeError, ValueError) as err:
        raise ProviderError(None, "provider reply had an unexpected shape") from err


def complete_messages(
    config: ModelConfig, system: str, messages: list[dict[str, str]]
) -> Completion:
    """Send one system prompt and a conversation (user and assistant turns), get one reply."""
    if config.provider == "anthropic":
        return _anthropic(config, system, messages)
    return _openai(config, system, messages)


def complete(config: ModelConfig, system: str, user: str) -> Completion:
    """Send one system prompt and one user prompt; return the reply and token counts."""
    return complete_messages(config, system, [{"role": "user", "content": user}])


MAX_ATTEMPTS = 4  # one try plus three retries
BASE_DELAY_S = 1.0  # waits grow 1, 2, 4 ... seconds
MAX_DELAY_S = 30.0  # no single wait is longer than this


def retry_delay(attempt: int, retry_after: float | None, jitter: float) -> float:
    """Seconds to wait after failed attempt number `attempt` (1-based).

    Exponential backoff plus a little random jitter, so parallel runs do not retry in
    step. A server's Retry-After is a minimum wait, still capped at MAX_DELAY_S.
    """
    delay = min(BASE_DELAY_S * 2.0 ** (attempt - 1) + jitter, MAX_DELAY_S)
    if retry_after is not None:
        delay = max(delay, min(retry_after, MAX_DELAY_S))
    return delay


@dataclass
class Usage:
    """Totals for one run: how many calls succeeded, tokens used, retries and failures."""

    calls: int = 0  # successful calls to the model only
    input_tokens: int = 0
    output_tokens: int = 0
    retries: int = 0
    failures: int = 0  # calls that gave up after the last attempt or on a permanent error
    cache_hits: int = 0  # replies served from the cache: no call, no tokens

    def add(self, result: Completion) -> Completion:
        self.calls += 1
        self.input_tokens += result.input_tokens
        self.output_tokens += result.output_tokens
        return result


def cache_dir(env: Mapping[str, str]) -> Path:
    """Where replies are kept: the user's cache folder, never inside a reviewed repo."""
    base = env.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "cra"


class ReplyCache:
    """Stores model replies by a hash of everything that shapes them. Never the API key."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    @staticmethod
    def key(config: ModelConfig, system: str, user: str) -> str:
        """The key for a single-message call."""
        return ReplyCache.key_messages(config, system, [{"role": "user", "content": user}])

    @staticmethod
    def key_messages(config: ModelConfig, system: str, messages: list[dict[str, str]]) -> str:
        # api_key and timeout are left out on purpose: neither changes the reply.
        # The whole conversation is in the key, so a changed tool result is a new key.
        params = {
            "provider": config.provider,
            "model": config.model,
            "base_url": config.base_url,
            "temperature": config.temperature,
            "max_tokens": config.max_tokens,
            "top_p": config.top_p,
            "top_k": config.top_k,
            "system": system,
            "messages": messages,
        }
        return hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()

    def get(self, key: str) -> Completion | None:
        """A stored reply, or None. A missing or corrupt file is simply a miss."""
        try:
            data = json.loads((self.directory / f"{key}.json").read_text(encoding="utf-8"))
            return Completion(
                str(data["text"]), int(data["input_tokens"]), int(data["output_tokens"])
            )
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def put(self, key: str, result: Completion) -> None:
        """Store a reply atomically. A failed write is ignored: the cache is an optimisation."""
        payload = json.dumps(
            {
                "text": result.text,
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
            }
        )
        try:
            self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(self.directory, 0o700)
            fd, tmp = tempfile.mkstemp(dir=self.directory, suffix=".tmp")  # mode 0600
        except OSError:
            return
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(tmp, self.directory / f"{key}.json")
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(tmp)


def open_cache(env: Mapping[str, str]) -> ReplyCache | None:
    """The reply cache for this run, or None when CRA_CACHE=0 turns it off."""
    if env.get("CRA_CACHE", "1") == "0":
        return None
    return ReplyCache(cache_dir(env))


def complete_turns_with_retries(
    config: ModelConfig,
    system: str,
    messages: list[dict[str, str]],
    usage: Usage,
    *,
    attempts: int = MAX_ATTEMPTS,
    sleep: Callable[[float], None] = time.sleep,
    jitter: Callable[[], float] = random.random,
    cache: ReplyCache | None = None,
) -> Completion:
    """Call the model with a conversation, retrying only transient failures; record each call.

    Only replies at temperature 0 are cached: a sampled reply is one random draw, and
    caching it would hide the variation the user asked for.
    """
    key = (
        ReplyCache.key_messages(config, system, messages)
        if cache is not None and config.temperature == 0
        else None
    )
    if cache is not None and key is not None:
        hit = cache.get(key)
        if hit is not None:
            usage.cache_hits += 1
            return hit
    for attempt in range(1, attempts + 1):
        try:
            result = usage.add(complete_messages(config, system, messages))
        except ProviderError as err:
            if not err.transient or attempt == attempts:
                usage.failures += 1
                raise
            usage.retries += 1
            sleep(retry_delay(attempt, err.retry_after, jitter()))
            continue
        if cache is not None and key is not None:
            # Never store a key: a model may have echoed one back, and a cache file outlives a run.
            safe = Completion(
                hide_keys(result.text, os.environ), result.input_tokens, result.output_tokens
            )
            cache.put(key, safe)
        return result
    raise AssertionError("unreachable: the loop returns or raises")  # pragma: no cover


def complete_with_retries(
    config: ModelConfig,
    system: str,
    user: str,
    usage: Usage,
    *,
    attempts: int = MAX_ATTEMPTS,
    sleep: Callable[[float], None] = time.sleep,
    jitter: Callable[[], float] = random.random,
    cache: ReplyCache | None = None,
) -> Completion:
    """One user message, retried and cached: see complete_turns_with_retries."""
    return complete_turns_with_retries(
        config,
        system,
        [{"role": "user", "content": user}],
        usage,
        attempts=attempts,
        sleep=sleep,
        jitter=jitter,
        cache=cache,
    )


# ---- Stage 1: rules, prompts and the model's reply -------------------------------------

RULES_FILE = Path(__file__).resolve().parent / "review_rules.md"
REQUIRED_SECTIONS = ("Common", "Stage 1", "Stage 2")
CATEGORIES = ("bug", "security", "exception", "logic")
SEVERITIES = ("low", "medium", "high")
_TAG_CLOSE = re.compile(r"</(code|context|finding|tool_result)", re.IGNORECASE)


def load_rules(path: Path = RULES_FILE) -> dict[str, str]:
    """Split review_rules.md into its sections. A missing section is a clear user error."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as err:
        raise InputError(f"cannot read review rules: {path.name}") from err
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
            sections[current] = []
        elif current is not None:
            sections[current].append(line)
    rules = {name: "\n".join(sections.get(name, [])).strip() for name in REQUIRED_SECTIONS}
    for name, body in rules.items():
        if not body:
            raise InputError(f"{path.name} has no '{name}' section")
    return rules


def stage1_system(rules: dict[str, str]) -> str:
    """The system prompt: fixed rules only. Code never goes here."""
    return f"{rules['Common']}\n\n{rules['Stage 1']}"


def neutralise(text: str) -> str:
    """Stop reviewed text from closing our prompt tags early, e.g. a comment with </code>."""
    return _TAG_CLOSE.sub(r"&lt;/\1", text)


def build_user_prompt(chunk: Chunk, context: list[ContextItem]) -> str:
    """The user prompt: labelled context, then the chunk in a <code> tag with its line range."""
    notes = "\n".join(f"# {item.label}\n{neutralise(item.text)}" for item in context)
    file_attr = html.escape(chunk.rel, quote=True)
    return (
        f"<context>\n{notes}\n</context>\n"
        f'<code file="{file_attr}" lines="{chunk.start}-{chunk.end}">\n'
        f"{neutralise(chunk.text)}\n</code>"
    )


class ReplyError(Exception):
    """The model's reply cannot be used. The chunk is then reported as not reviewed."""


@dataclass(frozen=True)
class Finding:
    """A candidate from Stage 1. Not yet a finding: the evidence gate decides that."""

    file: str
    line_start: int
    line_end: int
    category: str
    severity: str
    title: str
    evidence_quote: str
    explanation: str


def _text(item: dict[str, Any], name: str) -> str:
    value = item.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(name)
    return value


def _choice(item: dict[str, Any], name: str, allowed: tuple[str, ...]) -> str:
    value = _text(item, name)
    if value not in allowed:
        raise ValueError(name)
    return value


def _line(item: dict[str, Any], name: str) -> int:
    value = item.get(name)
    if isinstance(value, bool) or not isinstance(value, int):  # bool is an int in Python
        raise ValueError(name)
    return value


def _finding_from(item: object, chunk: Chunk) -> Finding | None:
    """Return the finding if every field is valid and it points into this chunk, else None."""
    if not isinstance(item, dict):
        return None
    try:
        finding = Finding(
            file=_text(item, "file"),
            line_start=_line(item, "line_start"),
            line_end=_line(item, "line_end"),
            category=_choice(item, "category", CATEGORIES),
            severity=_choice(item, "severity", SEVERITIES),
            title=_text(item, "title"),
            evidence_quote=_text(item, "evidence_quote"),
            explanation=_text(item, "explanation"),
        )
    except ValueError:
        return None
    if finding.file != chunk.rel:
        return None
    if not chunk.start <= finding.line_start <= finding.line_end <= chunk.end:
        return None
    return finding


def parse_reply(text: str, chunk: Chunk) -> tuple[list[Finding], int]:
    """Read the reply. Returns (valid findings, number dropped). Strict: no guessing."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise ReplyError("reply was not valid JSON (possibly cut off by max_tokens)") from None
    items = data.get("findings") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ReplyError("reply had no findings list")
    findings: list[Finding] = []
    dropped = 0
    for item in items:
        finding = _finding_from(item, chunk)
        if finding is None:
            dropped += 1
        else:
            findings.append(finding)
    return findings, dropped


COMMENT_STARTS = ("#", "//", "/*", "*", "--", "<!--")  # common line-comment openers


def _lines_of(text: str) -> list[str]:
    """Lines with CRLF folded and trailing whitespace removed: the only forgiveness allowed."""
    return [line.rstrip() for line in text.replace("\r\n", "\n").split("\n")]


def _find(text: str, quote: str) -> int:
    """Index of quote in text, or -1. A quote that starts with spaces must start a line."""
    at = text.find(quote)
    while at != -1:
        if not quote[:1].isspace() or at == 0 or text[at - 1] == "\n":
            return at
        at = text.find(quote, at + 1)
    return -1


def check_quote(finding: Finding, chunk: Chunk) -> str | None:
    """None if the quote appears on the claimed lines; otherwise the reason it does not.

    The chunk text is exactly lines chunk.start..chunk.end of the file, so no file is read.
    Nothing here calls a model: this is the deterministic half of the two-check rule.
    """
    lines = _lines_of(chunk.text)
    if lines and lines[-1] == "":
        lines.pop()  # the newline that ends the last line, not a line of its own
    quote_lines = _lines_of(finding.evidence_quote)
    while quote_lines and quote_lines[0] == "":
        quote_lines.pop(0)
    while quote_lines and quote_lines[-1] == "":
        quote_lines.pop()
    if not quote_lines:
        return "quote is blank"
    if all(line.lstrip().startswith(COMMENT_STARTS) for line in quote_lines):
        # Code in a comment is text, not behaviour: a comment cannot prove a bug. A common way
        # to smuggle instructions into a review is a comment that tells the model what to say.
        return "quote is only a comment: a comment cannot prove a bug"
    quote = "\n".join(quote_lines)
    first = finding.line_start - chunk.start
    last = finding.line_end - chunk.start
    if _find("\n".join(lines[first : last + 1]), quote) != -1:
        return None
    whole = "\n".join(lines)
    at = _find(whole, quote)
    claimed = f"{finding.line_start}-{finding.line_end}"
    if at == -1:
        return f"quote not found at lines {claimed}"
    where = chunk.start + whole[:at].count("\n")
    span = quote.count("\n")
    return f"quote found at lines {where}-{where + span}, not the claimed {claimed}"


@dataclass(frozen=True)
class ChunkResult:
    """The Stage 1 outcome for one chunk: reviewed (maybe with no findings), or not reviewed.

    findings are the evidence-backed candidates; rejected pairs each failed candidate
    with the reason the gate gave.
    """

    chunk_id: str
    status: str  # "reviewed" or "not reviewed"
    reason: str = ""
    findings: tuple[Finding, ...] = ()
    dropped: int = 0
    rejected: tuple[tuple[Finding, str], ...] = ()


def review_chunk(
    chunk: Chunk,
    context: list[ContextItem],
    rules: dict[str, str],
    config: ModelConfig,
    usage: Usage,
    *,
    cache: ReplyCache | None = None,
) -> ChunkResult:
    """Run Stage 1 on one chunk. Any failure is reported as not reviewed, never dropped."""
    try:
        reply = complete_with_retries(
            config, stage1_system(rules), build_user_prompt(chunk, context), usage, cache=cache
        )
    except ProviderError as err:
        return ChunkResult(chunk_id(chunk), "not reviewed", f"provider error: {err}")
    try:
        candidates, dropped = parse_reply(reply.text, chunk)
    except ReplyError as err:
        return ChunkResult(chunk_id(chunk), "not reviewed", str(err))
    accepted: list[Finding] = []
    rejected: list[tuple[Finding, str]] = []
    for candidate in candidates:
        reason = check_quote(candidate, chunk)
        if reason is None:
            accepted.append(candidate)
        else:
            rejected.append((candidate, reason))
    return ChunkResult(chunk_id(chunk), "reviewed", "", tuple(accepted), dropped, tuple(rejected))


# ---- Stage 2: the validator, a second model call that can only lower a status ---------

VERDICTS = ("confirmed", "potential", "reject")
_RANK = {"rejected": 0, "potential": 1, "confirmed": 2}


def downgrade(current: str, proposed: str) -> str:
    """The lower of two statuses. A validator can lower a status, never raise one."""
    return min(current, proposed, key=_RANK.__getitem__)


def validation_system(rules: dict[str, str]) -> str:
    """The validator's system prompt: the common rules and the Stage 2 rules, nothing else."""
    return f"{rules['Common']}\n\n{rules['Stage 2']}"


def build_validator_prompt(finding: Finding, chunk: Chunk) -> str:
    """The claim and its quote, then the code they point at. Model text is data: neutralised."""
    claim = (
        f"title: {neutralise(finding.title)}\n"
        f"category: {finding.category}\n"
        f"claim: {neutralise(finding.explanation)}\n"
        f"quote: {neutralise(finding.evidence_quote)}\n"
        f"lines: {finding.line_start}-{finding.line_end}"
    )
    file_attr = html.escape(chunk.rel, quote=True)
    return (
        f"<finding>\n{claim}\n</finding>\n"
        f'<code file="{file_attr}" lines="{chunk.start}-{chunk.end}">\n'
        f"{neutralise(chunk.text)}\n</code>"
    )


def parse_verdict(text: str) -> tuple[str, str]:
    """The verdict and its reason. Anything other than a known verdict is a ReplyError."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise ReplyError("verdict was not valid JSON") from None
    verdict = data.get("verdict") if isinstance(data, dict) else None
    if verdict not in VERDICTS:
        raise ReplyError("verdict missing or unknown")
    reason = data.get("reason")
    return verdict, (reason.strip() if isinstance(reason, str) else "")


@dataclass(frozen=True)
class Validation:
    """The status of one candidate after Stage 2."""

    status: str  # "confirmed", "potential", "rejected" or "not validated"
    reason: str = ""


MAX_TOOL_CALLS = 5  # the validator may read code this many times, then it must answer


@dataclass(frozen=True)
class ToolContext:
    """What the validator's tools may see: the scanned folder, its accepted files, its index."""

    root: Path
    allowed: frozenset[str]
    index: Index


def parse_turn(text: str) -> tuple[str, Any]:
    """A reply is exactly one thing: a tool request ("tool") or a verdict. Anything else is not."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise ReplyError("reply was not valid JSON") from None
    if not isinstance(data, dict):
        raise ReplyError("reply was neither a tool request nor a verdict")
    if "tool" in data and "verdict" in data:
        raise ReplyError("reply had both a tool request and a verdict")
    if "tool" in data:
        args = data.get("args", {})
        if not isinstance(data["tool"], str) or not isinstance(args, dict):
            raise ReplyError("tool request has the wrong shape")
        return "tool", (data["tool"], args)
    return "verdict", parse_verdict(text)


def run_tool(tools: ToolContext, name: str, args: dict[str, Any]) -> str:
    """Run one tool request. A bad request raises ToolError, and that goes back to the model."""
    if name == "read_lines":
        rel, start, end = args.get("path"), args.get("start"), args.get("end")
        # bool is a subclass of int, so True would pass isinstance(int): refuse it explicitly
        if (
            not isinstance(rel, str)
            or not isinstance(start, int)
            or isinstance(start, bool)
            or not isinstance(end, int)
            or isinstance(end, bool)
        ):
            raise ToolError("read_lines needs path (text), start and end (whole numbers)")
        return read_lines(tools.root, tools.allowed, rel, start, end)
    if name == "find_definition":
        target = args.get("name")
        if not isinstance(target, str):
            raise ToolError("find_definition needs name (text)")
        return find_definition(tools.index, target)
    raise ToolError(f"unknown tool {name}: use read_lines or find_definition")


def tool_turn(name: str, result: str, last: bool) -> str:
    """The tool's answer as the next user message. The last allowed one says no tools remain."""
    body = (
        f'<tool_result name="{html.escape(name, quote=True)}">\n'
        f"{neutralise(result)}\n</tool_result>"
    )
    if last:
        return body + "\nNo tools remain. Reply with the verdict JSON now."
    return body


def validate_candidate(
    finding: Finding,
    chunk: Chunk,
    rules: dict[str, str],
    config: ModelConfig,
    usage: Usage,
    *,
    current: str = "confirmed",
    cache: ReplyCache | None = None,
    tools: ToolContext | None = None,
) -> Validation:
    """Ask the validator whether the claim holds, letting it read code (at most five calls).

    Unusable replies reject; failures stay visible as not validated. The loop always ends:
    after MAX_TOOL_CALLS, the next tool request is refused as a rejection.
    """
    system = validation_system(rules)
    messages = [{"role": "user", "content": build_validator_prompt(finding, chunk)}]
    calls = 0
    while True:
        try:
            reply = complete_turns_with_retries(config, system, messages, usage, cache=cache)
        except ProviderError as err:
            return Validation("not validated", f"provider error: {err}")
        try:
            kind, payload = parse_turn(reply.text)
        except ReplyError as err:
            return Validation("rejected", f"validator reply unusable: {err}")
        if kind == "verdict":
            verdict, reason = payload
            mapped = {"confirmed": "confirmed", "potential": "potential", "reject": "rejected"}
            return Validation(downgrade(current, mapped[verdict]), reason)
        if tools is None or calls >= MAX_TOOL_CALLS:
            return Validation(
                "rejected", "validator reply unusable: a tool was requested, none is allowed"
            )
        name, args = payload
        calls += 1
        try:
            result = run_tool(tools, name, args)
        except ToolError as err:
            result = f"error: {err}"
        messages.append({"role": "assistant", "content": reply.text})
        messages.append(
            {"role": "user", "content": tool_turn(name, result, calls == MAX_TOOL_CALLS)}
        )


# ---- Stage 2 tools: read-only, bounded, and only over files the scanner accepted ---------

TOOL_MAX_LINES = 80  # lines in one read_lines result
TOOL_MAX_CHARS = 4000  # characters in one tool result, whatever the line lengths
DEFINITION_MAX_LINES = 40  # lines of a definition shown by find_definition
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


class ToolError(Exception):
    """A tool request that cannot be served. The message is shown to the model."""


def scanned_files(root: Path) -> frozenset[str]:
    """The files the scanner accepted: the only files a tool may read."""
    return frozenset(found.rel for found in scan_repo(root).files)


def _capped(text: str) -> str:
    if len(text) <= TOOL_MAX_CHARS:
        return text
    return text[:TOOL_MAX_CHARS] + f"\n(output cut at {TOOL_MAX_CHARS} characters)"


def read_lines(root: Path, allowed: frozenset[str], rel: str, start: int, end: int) -> str:
    """Numbered lines start..end of an accepted file, at most TOOL_MAX_LINES of them."""
    if rel not in allowed:  # the scanner's list is the gate: no ../, no absolute, no symlinks
        raise ToolError(f"{rel} is not a file that can be read")
    try:
        path = safe_join(root, rel)
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except (ValueError, OSError):
        raise ToolError(f"cannot read {rel}") from None
    if start < 1 or end < start:
        raise ToolError("bad line range: start must be at least 1 and end at least start")
    if start > len(lines):
        raise ToolError(f"{rel} has {len(lines)} lines")
    last = min(end, start + TOOL_MAX_LINES - 1, len(lines))
    shown = [f"{number:>5} | {lines[number - 1]}" for number in range(start, last + 1)]
    if last < end:
        shown.append(
            f"(shown lines {start}-{last}: the file or the {TOOL_MAX_LINES}-line limit ends)"
        )
    return _capped("\n".join(shown))


def find_definition(index: Index, name: str) -> str:
    """Where name is defined, with the first lines of its definition when there is only one."""
    if not _IDENTIFIER.match(name):
        raise ToolError("name must be a plain identifier, e.g. divide")
    first: dict[tuple[str, str], Chunk] = {}  # one definition may be several windows
    for chunk in index.lookup(name):
        key = (chunk.rel, chunk.symbol)
        if key not in first or chunk.start < first[key].start:
            first[key] = chunk
    found = sorted(first.values(), key=lambda c: (c.rel, c.start))
    if not found:
        raise ToolError(f"no definition of {name} in the scanned files")
    if len(found) > 1:
        places = ", ".join(f"{c.rel}:{c.start}-{c.end}" for c in found[:MAX_DEFINITIONS])
        return f"{name} is defined in {len(found)} places: {places}"
    chunk = found[0]
    head = chunk.text.splitlines()[:DEFINITION_MAX_LINES]
    body = [f"{chunk.start + offset:>5} | {line}" for offset, line in enumerate(head)]
    header = f"{name} is defined at {chunk.rel}:{chunk.start}-{chunk.end}"
    return _capped("\n".join([header, *body]))


ALLOWED_GIT_SCHEMES = ("https", "ssh", "file")
_SCP_STYLE = re.compile(r"^[A-Za-z0-9._-]+@[A-Za-z0-9._-]+:")  # git@github.com:org/repo.git
_USERINFO = re.compile(r"(://)[^/@\s]+@")  # the user:password part of a URL


def redact(text: str) -> str:
    """Hide user:password in URLs, so credentials never reach a message or log."""
    return _USERINFO.sub(r"\1***@", text)


def is_git_url(arg: str) -> bool:
    """True if arg should take the Git path. Call it after the local path checks."""
    return "://" in arg or "::" in arg or bool(_SCP_STYLE.match(arg))


def validate_git_url(url: str) -> str:
    """Return url if its transport is allowed, otherwise raise InputError.

    An allowlist: only https, ssh and file, plus scp-style user@host:path, pass.
    The explicit '::' check is a backstop, because Git reads 'name::' as a
    remote-helper call even when the name looks like a normal scheme.
    """
    shown = redact(url)
    if url.startswith("-"):
        raise InputError(f"not a valid Git URL: {shown}")
    if "::" in url:
        raise InputError(f"remote-helper syntax (::) is not allowed: {shown}")
    if _SCP_STYLE.match(url):
        return url
    scheme = urlsplit(url).scheme.lower()
    if scheme not in ALLOWED_GIT_SCHEMES:
        raise InputError(f"unsupported Git URL scheme '{scheme or '?'}': {shown}")
    return url


def clone_repo(url: str, dest: Path) -> None:
    """Shallow-clone a validated URL into dest, which must not exist yet.

    No shell, no password prompts, Git's own protocol allowlist, and a time limit.
    Error messages show the URL only after redaction.
    """
    validate_git_url(url)
    if shutil.which("git") is None:
        raise InputError("git is required for Git URLs; install it or pass a folder or zip")
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "file:https:ssh"}
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")  # fail instead of prompting
    cmd = ["git", "clone", "--quiet", "--depth", "1", "--single-branch", "--no-tags"]
    cmd += ["--", url, str(dest)]
    try:
        # S603 is safe here: the URL passed validate_git_url, there is no shell, and cmd is a list.
        done = subprocess.run(  # noqa: S603
            cmd, capture_output=True, text=True, env=env, timeout=CLONE_TIMEOUT_S, check=False
        )
    except subprocess.TimeoutExpired as err:
        raise InputError(f"clone timed out after {CLONE_TIMEOUT_S} s: {redact(url)}") from err
    if done.returncode != 0:
        lines = [line for line in done.stderr.splitlines() if line.strip()]
        problem = next((ln for ln in lines if ln.startswith(("fatal:", "error:"))), None)
        if problem is None:
            problem = lines[-1] if lines else "unknown error"
        raise InputError(f"could not clone {redact(url)}: {redact(problem)}")


def dry_run(source: Path, rules: dict[str, str]) -> list[str]:
    """For each chunk: what would be sent, with a token estimate. Makes no model calls."""
    scan = scan_repo(source)
    chunks, failures = chunk_repo(scan)
    links = build_links(build_index(chunks))
    system = stage1_system(rules)  # the rules go with every chunk, so they count too
    lines: list[str] = []
    total_tokens = 0
    for chunk in chunks:
        context = build_context(chunk, links)
        chars = len(system) + len(build_user_prompt(chunk, context))
        total_tokens += chars // 4  # a planning estimate; Step 6 calibrates it
        lines.append(
            f"{chunk.rel}:{chunk.start}-{chunk.end}  {chunk.symbol}  (~{chars // 4} tokens)"
        )
        lines.extend(f"    {item.label}" for item in context)
    lines.append("")
    lines.append(f"files: {len(scan.files)}  chunks: {len(chunks)}")
    lines.append(f"stage 1 rules sent with each chunk: ~{len(system) // 4} tokens")
    if chunks:
        average = total_tokens // len(chunks)
        lines.append(f"estimated input tokens: {total_tokens}  (average {average} per chunk)")
    for rel in failures:
        lines.append(f"not reviewed (unreadable): {rel}")
    return lines


def positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {text}") from None
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _print_listing(scan: ScanResult) -> None:
    for found in sorted(scan.files, key=lambda f: f.rel):
        print(f"{found.language:<12} {found.size:>8}  {show(found.rel)}")
    print(f"\nfiles to review: {len(scan.files)}")
    for reason, count in sorted(scan.skipped.items()):
        print(f"skipped {count} ({reason})")


def _print_dry_run(source: Path) -> int:
    try:
        rules = load_rules()
    except InputError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    try:
        for line in dry_run(source, rules):
            print(show(line))
    except BrokenPipeError:  # output piped into head, less and so on: stop quietly
        return 0
    return 0


# ---- Reports: one entry per finding, a JSON and a Markdown file, and the CI exit code ----

RANK = {"confirmed": 3, "potential": 2, "not validated": 1}
FAIL_ON = {"confirmed": ("confirmed",), "potential": ("confirmed", "potential")}


@dataclass(frozen=True)
class Record:
    """One candidate that reached Stage 2 and was not rejected: its status and its evidence."""

    status: str  # "confirmed", "potential" or "not validated"
    file: str
    line_start: int
    line_end: int
    category: str
    severity: str
    title: str
    quote: str
    explanation: str
    reason: str


def scrub(text: str, secret: str | None) -> str:
    """Replace the API key wherever text would be printed or saved, even if a model echoed it."""
    return text.replace(secret, "***") if secret else text


KEY_VARIABLES = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY", "CRA_API_KEY")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")  # all control codes except tab and newline


def safe_text(text: str) -> str:
    """Replace terminal control codes, so model or file text cannot rewrite the screen."""
    return _CONTROL.sub("?", text)


def hide_keys(text: str, env: Mapping[str, str]) -> str:
    """Replace every API key in the environment with ***, wherever text is printed or saved."""
    for name in KEY_VARIABLES:
        text = scrub(text, env.get(name) or None)
    return text


def show(text: str) -> str:
    """What may be printed: no control codes, and no API key from the environment."""
    return hide_keys(safe_text(text), os.environ)


def dedupe(records: list[Record]) -> tuple[list[Record], int]:
    """One entry per finding: overlapping windows can report one bug twice. Keep the strongest."""
    best: dict[tuple[str, int, int, str, str], Record] = {}
    for record in records:
        key = (
            record.file,
            record.line_start,
            record.line_end,
            record.category,
            record.title.strip().lower(),
        )
        kept = best.get(key)
        if kept is None or RANK[record.status] > RANK[kept.status]:
            best[key] = record
    ordered = sorted(best.values(), key=lambda r: (-RANK[r.status], r.file, r.line_start))
    return ordered, len(records) - len(best)


def build_report(
    records: list[Record], totals: dict[str, int], not_reviewed: list[tuple[str, str]]
) -> dict[str, Any]:
    findings, merged = dedupe(records)
    return {
        "version": 1,
        "totals": {**totals, "duplicates_merged": merged},
        "findings": [asdict(record) for record in findings],
        "not_reviewed": [{"chunk": chunk, "reason": reason} for chunk, reason in not_reviewed],
    }


def _md(text: str) -> str:
    """Escape angle brackets, so model text cannot put HTML into a rendered report."""
    return text.replace("<", "&lt;").replace(">", "&gt;")


def render_markdown(report: dict[str, Any]) -> str:
    lines = ["# Code review report", "", "## Totals", ""]
    lines += [f"- {name.replace('_', ' ')}: {value}" for name, value in report["totals"].items()]
    lines += ["", "## Findings", ""]
    if not report["findings"]:
        lines += ["No findings.", ""]
    for item in report["findings"]:
        lines += [
            f"### {item['status'].capitalize()}: {_md(item['title'])}",
            "",
            f"- Location: {item['file']}:{item['line_start']}-{item['line_end']}",
            f"- Category: {item['category']}, severity: {item['severity']}",
            f"- Claim: {_md(item['explanation'])}",
        ]
        if item["reason"]:
            lines.append(f"- Validator: {_md(item['reason'])}")
        lines += ["- Evidence:", "", *[f"    {line}" for line in item["quote"].splitlines()], ""]
    lines += ["## Not reviewed", ""]
    if not report["not_reviewed"]:
        lines.append("None.")
    lines += [
        f"- {_md(entry['chunk'])}: {_md(entry['reason'])}" for entry in report["not_reviewed"]
    ]
    return "\n".join(lines) + "\n"


def write_reports(folder: Path, report: dict[str, Any], secret: str | None) -> tuple[Path, Path]:
    """Write review_report.json and review_report.md, with the API key scrubbed from both."""
    folder.mkdir(parents=True, exist_ok=True)
    json_path = folder / "review_report.json"
    md_path = folder / "review_report.md"
    json_text = hide_keys(scrub(json.dumps(report, indent=2) + "\n", secret), os.environ)
    md_text = hide_keys(scrub(safe_text(render_markdown(report)), secret), os.environ)
    json_path.write_text(json_text, encoding="utf-8")
    md_path.write_text(md_text, encoding="utf-8")
    return json_path, md_path


def exit_code(report: dict[str, Any], fail_on: str) -> int:
    """0: the review is complete and nothing needs action.
    1: a finding at the chosen level, a candidate that could not be validated, or a chunk
    that was not reviewed. (Bad input is 2, decided before this runs.)"""
    gating = FAIL_ON[fail_on] + ("not validated",)
    findings = [item for item in report["findings"] if item["status"] in gating]
    incomplete = bool(report["not_reviewed"])
    return 1 if findings or incomplete else 0


def _validate_and_print(
    chunk: Chunk,
    result: ChunkResult,
    rules: dict[str, str],
    config: ModelConfig,
    usage: Usage,
    cache: ReplyCache | None,
    tools: ToolContext,
    show_rejected: bool,
    tally: Counter[str],
    records: list[Record],
) -> None:
    """Stage 2 for each evidence-backed candidate; record and print the outcomes."""
    for finding in result.findings:
        check = validate_candidate(finding, chunk, rules, config, usage, cache=cache, tools=tools)
        tally[check.status] += 1
        if check.status in ("confirmed", "potential", "not validated"):
            records.append(
                Record(
                    check.status,
                    finding.file,
                    finding.line_start,
                    finding.line_end,
                    finding.category,
                    finding.severity,
                    finding.title,
                    finding.evidence_quote,
                    finding.explanation,
                    check.reason,
                )
            )
        where = show(f"{finding.file}:{finding.line_start}  {finding.title}")
        reason = show(check.reason)
        if check.status in ("confirmed", "potential"):
            note = f"  ({reason})" if reason else ""
            print(f"  {check.status:<10} {where}{note}")
        elif check.status == "not validated":
            print(f"  not validated {where}  ({reason})")
        elif show_rejected:
            print(f"    rejected by validator {where}  ({reason})")


def _usage_line(label: str, usage: Usage) -> str:
    return (
        f"{label} calls: {usage.calls}  input tokens: {usage.input_tokens}  "
        f"output tokens: {usage.output_tokens}  retries: {usage.retries}  "
        f"cache hits: {usage.cache_hits}"
    )


def _review(source: Path, args: argparse.Namespace) -> int:
    """Run Stage 1 and Stage 2 on each chunk (or the first --limit); print, report, set the code."""
    try:
        rules = load_rules()
        config = load_config(
            os.environ, provider=args.provider, model=args.model, base_url=args.base_url
        )
    except InputError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    if args.report and Path(args.report).resolve().is_relative_to(source.resolve()):
        print("error: the report folder is inside the reviewed repository", file=sys.stderr)
        return 2
    scan = scan_repo(source)
    chunks, failures = chunk_repo(scan)
    index = build_index(chunks)
    links = build_links(index)
    # The validator's tools see exactly the files the scanner accepted, and nothing else.
    tools = ToolContext(source, frozenset(found.rel for found in scan.files), index)
    cache = open_cache(os.environ)
    selected = chunks[: args.limit] if args.limit else chunks
    left_out = len(chunks) - len(selected)
    usage = Usage()  # Stage 1 calls
    stage2 = Usage()  # Stage 2 (validator) calls, counted on their own line
    tally: Counter[str] = Counter()
    records: list[Record] = []
    not_reviewed_list: list[tuple[str, str]] = []
    reviewed = evidence = rejected_total = dropped = 0
    not_reviewed = len(failures) + left_out
    for rel in failures:
        print(f"{rel}  not reviewed (unreadable)")
        not_reviewed_list.append((rel, "unreadable"))
    for chunk in selected:
        result = review_chunk(chunk, build_context(chunk, links), rules, config, usage, cache=cache)
        label = show(f"{chunk.rel}:{chunk.start}-{chunk.end}  {chunk.symbol}")
        if result.status == "reviewed":
            reviewed += 1
            evidence += len(result.findings)
            rejected_total += len(result.rejected)
            dropped += result.dropped
            print(f"{label}  reviewed")
            if args.show_rejected:
                for item, reason in result.rejected:
                    print(
                        show(
                            f"    rejected by gate {item.file}:{item.line_start}"
                            f"  {item.title}  ({reason})"
                        )
                    )
            _validate_and_print(
                chunk,
                result,
                rules,
                config,
                stage2,
                cache,
                tools,
                args.show_rejected,
                tally,
                records,
            )
        else:
            not_reviewed += 1
            print(f"{label}  not reviewed: {result.reason}")
            not_reviewed_list.append((label, result.reason))
    for chunk in chunks[len(selected) :]:
        not_reviewed_list.append((f"{chunk.rel}:{chunk.start}-{chunk.end}", "left out by --limit"))
    print(f"\nreviewed: {reviewed}  not reviewed: {not_reviewed}")
    if left_out:
        print(f"left out by --limit: {left_out}")
    print(
        f"candidates: {evidence + rejected_total}  evidence-backed: {evidence}  "
        f"rejected by gate: {rejected_total}  dropped malformed: {dropped}"
    )
    print(
        f"validated: confirmed {tally['confirmed']}  potential {tally['potential']}  "
        f"rejected by validator {tally['rejected']}  not validated {tally['not validated']}"
    )
    print(_usage_line("stage 1", usage))
    print(_usage_line("stage 2", stage2))
    totals = {
        "chunks_reviewed": reviewed,
        "chunks_not_reviewed": not_reviewed,
        "candidates": evidence + rejected_total,
        "rejected_by_gate": rejected_total,
        "rejected_by_validator": tally["rejected"],
        "confirmed": tally["confirmed"],
        "potential": tally["potential"],
        "not_validated": tally["not validated"],
        "dropped_malformed": dropped,
        "stage1_calls": usage.calls,
        "stage2_calls": stage2.calls,
        "input_tokens": usage.input_tokens + stage2.input_tokens,
        "output_tokens": usage.output_tokens + stage2.output_tokens,
    }
    report = build_report(records, totals, not_reviewed_list)
    if args.report:
        json_path, md_path = write_reports(Path(args.report), report, config.api_key)
        print(f"reports: {json_path}  {md_path}")
    return exit_code(report, args.fail_on or "confirmed")


def main(argv: list[str] | None = None) -> int:
    """Review a folder, zip or Git URL with Stage 1. --list and --dry-run make no model calls."""
    parser = argparse.ArgumentParser(
        prog="code_review_engine", description="Review a folder, .zip archive or Git URL."
    )
    parser.add_argument("source", help="folder, .zip archive or Git URL")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--list", action="store_true", help="list the files to review and what was skipped"
    )
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="show what each chunk would send, with token estimates; makes no model calls",
    )
    parser.add_argument(
        "--limit",
        type=positive_int,
        metavar="N",
        help="review only the first N chunks (cost guard)",
    )
    parser.add_argument(
        "--show-rejected",
        action="store_true",
        help="print each candidate the evidence gate rejected, with the reason",
    )
    parser.add_argument(
        "--report",
        metavar="FOLDER",
        help="write review_report.json and review_report.md here (never inside the reviewed repo)",
    )
    parser.add_argument(
        "--fail-on",
        choices=("confirmed", "potential"),
        help="exit 1 for findings at this level (default: confirmed); also 1 if a chunk "
        "was not reviewed or a candidate was not validated",
    )
    parser.add_argument("--provider", help="anthropic, openai, openrouter or openai-compatible")
    parser.add_argument("--model", help="the model id, exactly as your provider names it")
    parser.add_argument("--base-url", help="server address, e.g. http://localhost:11434/v1")
    args = parser.parse_args(argv)
    review_only = args.list or args.dry_run
    if args.limit is not None and review_only:
        parser.error("--limit applies to a review run only")
    if args.show_rejected and review_only:
        parser.error("--show-rejected applies to a review run only")
    if (args.report or args.fail_on) and review_only:
        parser.error("--report and --fail-on apply to a review run only")
    try:
        load_dotenv()
    except ValueError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory(prefix="cra-") as tmp:
        try:
            source = resolve_source(args.source, Path(tmp))
        except InputError as err:
            print(f"error: {err}", file=sys.stderr)
            return 2
        if args.list:  # inside the block: the temp folder is still there
            _print_listing(scan_repo(source))
            return 0
        if args.dry_run:
            return _print_dry_run(source)
        return _review(source, args)


if __name__ == "__main__":
    sys.exit(main())
