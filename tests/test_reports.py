from __future__ import annotations

import json

from code_review_engine import (
    Record,
    build_report,
    dedupe,
    exit_code,
    render_markdown,
    scrub,
    write_reports,
)


def record(status="confirmed", line=2, title="Returns a constant", file="a.py", category="bug"):
    return Record(
        status=status,
        file=file,
        line_start=line,
        line_end=line,
        category=category,
        severity="high",
        title=title,
        quote="return 1",
        explanation="Always returns 1.",
        reason="checked",
    )


def report_with(*records, not_reviewed=()):
    totals = {"confirmed": 0}
    return build_report(list(records), totals, list(not_reviewed))


def test_the_same_finding_twice_is_reported_once_with_the_strongest_status():
    kept, merged = dedupe([record("potential"), record("confirmed")])
    assert [r.status for r in kept] == ["confirmed"]
    assert merged == 1


def test_titles_that_differ_only_in_case_or_spaces_are_the_same_finding():
    kept, merged = dedupe(
        [record(title="Returns a constant"), record(title="  returns A CONSTANT ")]
    )
    assert len(kept) == 1
    assert merged == 1


def test_different_lines_are_different_findings():
    kept, merged = dedupe([record(line=2), record(line=3)])
    assert len(kept) == 2
    assert merged == 0


def test_findings_are_ordered_by_strength_then_place():
    kept, _ = dedupe(
        [record("potential", line=9), record("confirmed", line=5), record("potential", line=1)]
    )
    assert [(r.status, r.line_start) for r in kept] == [
        ("confirmed", 5),
        ("potential", 1),
        ("potential", 9),
    ]


def test_a_confirmed_finding_fails_by_default():
    assert exit_code(report_with(record("confirmed")), "confirmed") == 1


def test_a_potential_finding_fails_only_when_asked():
    potential = report_with(record("potential"))
    assert exit_code(potential, "confirmed") == 0
    assert exit_code(potential, "potential") == 1


def test_a_candidate_that_could_not_be_validated_fails_the_run():
    assert exit_code(report_with(record("not validated")), "confirmed") == 1


def test_a_chunk_that_was_not_reviewed_fails_the_run():
    report = report_with(not_reviewed=[("a.py:1-2", "provider error")])
    assert exit_code(report, "confirmed") == 1


def test_a_complete_review_with_nothing_found_passes():
    assert exit_code(report_with(), "confirmed") == 0


def test_markdown_shows_the_finding_its_location_and_its_evidence():
    text = render_markdown(report_with(record("confirmed")))
    assert "### Confirmed: Returns a constant" in text
    assert "- Location: a.py:2-2" in text
    assert "    return 1" in text  # the evidence is indented as a code block
    assert "## Not reviewed\n\nNone." in text


def test_markdown_lists_the_chunks_that_were_not_reviewed():
    text = render_markdown(report_with(not_reviewed=[("b.py:1-2", "provider error")]))
    assert "- b.py:1-2: provider error" in text
    assert "No findings." in text


def test_the_api_key_is_scrubbed_and_nothing_else_changes():
    assert scrub("token sk-SECRET here", "sk-SECRET") == "token *** here"
    assert scrub("no secret", None) == "no secret"


def test_reports_are_written_with_the_key_scrubbed(tmp_path):
    report = report_with(record(title="uses sk-SECRET"))
    folder = tmp_path / "out" / "reports"
    json_path, md_path = write_reports(folder, report, "sk-SECRET")
    for path in (json_path, md_path):
        assert "sk-SECRET" not in path.read_text()
    assert json.loads(json_path.read_text())["findings"][0]["title"] == "uses ***"


def test_the_json_report_has_a_version_and_its_totals():
    report = build_report([record(), record()], {"candidates": 2}, [])
    assert report["version"] == 1
    assert report["totals"] == {"candidates": 2, "duplicates_merged": 1}
    assert len(report["findings"]) == 1
