#!/usr/bin/env python3
"""Score a review report against the planted-bug answer key. Standard library only.

    python benchmarks/score.py review_report.json [--repo benchmarks/planted-repo]

Recall: planted bugs matched by a reported finding (confirmed or potential).
Precision: reported findings that match a bug. Each bug can be matched once.
Fabricated evidence: any finding whose quote is not in the file it names.

Exit 0 when CLAUDE.md's thresholds hold (recall >= 70%, precision >= 85%, no fabricated
evidence). Exit 1 when they do not. Exit 2 for bad input.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DEFAULT_REPO = HERE / "planted-repo"
DEFAULT_KEY = HERE / "answer_key.json"
RECALL_MIN = 0.70
PRECISION_MIN = 0.85
REPORTED = ("confirmed", "potential")


def _normal(text: str) -> str:
    """Line endings folded and trailing spaces removed, as the evidence gate does."""
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").split("\n")]
    return "\n".join(lines).strip("\n")


def quote_in_file(quote: str, repo: Path, rel: str) -> bool:
    try:
        text = (repo / rel).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return _normal(quote) in _normal(text)


def matches(finding: dict[str, Any], bug: dict[str, Any]) -> bool:
    return (
        finding["file"] == bug["file"]
        and finding["line_start"] <= bug["end"]
        and bug["start"] <= finding["line_end"]
    )


def score(report: dict[str, Any], bugs: list[dict[str, Any]], repo: Path) -> dict[str, Any]:
    reported = [item for item in report["findings"] if item["status"] in REPORTED]
    matched: dict[str, dict[str, Any]] = {}
    true_positives = 0
    for finding in reported:
        bug = next(
            (b for b in bugs if b["id"] not in matched and matches(finding, b)),
            None,
        )
        if bug is not None:
            matched[bug["id"]] = finding
            true_positives += 1
    fabricated = [
        item for item in report["findings"] if not quote_in_file(item["quote"], repo, item["file"])
    ]
    recall = len(matched) / len(bugs) if bugs else 0.0
    # With nothing reported there are no false positives, so precision is vacuously 1.0.
    precision = true_positives / len(reported) if reported else 1.0
    return {
        "bugs": len(bugs),
        "found": [bug for bug in bugs if bug["id"] in matched],
        "missed": [bug for bug in bugs if bug["id"] not in matched],
        "reported": len(reported),
        "true_positives": true_positives,
        "false_positives": [
            item for item in reported if not any(matches(item, bug) for bug in bugs)
        ],
        "recall": recall,
        "precision": precision,
        "fabricated": fabricated,
    }


def render(result: dict[str, Any]) -> tuple[str, bool]:
    passed = (
        result["recall"] >= RECALL_MIN
        and result["precision"] >= PRECISION_MIN
        and not result["fabricated"]
    )
    lines = [
        f"planted bugs found: {len(result['found'])}/{result['bugs']}  "
        f"recall {result['recall']:.1%}  (needs {RECALL_MIN:.0%})",
        f"reported findings: {result['reported']}  true positives: {result['true_positives']}  "
        f"precision {result['precision']:.1%}  (needs {PRECISION_MIN:.0%})",
        f"fabricated evidence: {len(result['fabricated'])}  (needs 0)",
    ]
    for bug in result["missed"]:
        lines.append(
            f"missed {bug['id']}: {bug['file']}:{bug['start']}-{bug['end']}  {bug['summary']}"
        )
    for item in result["false_positives"]:
        lines.append(f"false positive: {item['file']}:{item['line_start']}  {item['title']}")
    for item in result["fabricated"]:
        lines.append(f"fabricated: {item['file']}:{item['line_start']}  quote not in the file")
    lines.append(f"result: {'PASS' if passed else 'FAIL'}")
    return "\n".join(lines) + "\n", passed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score a review report against the answer key.")
    parser.add_argument("report", type=Path, help="review_report.json from --report")
    parser.add_argument(
        "--repo", type=Path, default=DEFAULT_REPO, help="the repo that was reviewed"
    )
    parser.add_argument("--key", type=Path, default=DEFAULT_KEY, help="the answer key")
    args = parser.parse_args(argv)
    try:
        report = json.loads(args.report.read_text(encoding="utf-8"))
        bugs = json.loads(args.key.read_text(encoding="utf-8"))["bugs"]
    except (OSError, ValueError, KeyError) as err:
        print(f"error: cannot read the report or the key: {err}", file=sys.stderr)
        return 2
    if report.get("version") != 1:
        print("error: unsupported report version", file=sys.stderr)
        return 2
    text, passed = render(score(report, bugs, args.repo))
    print(text, end="")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
