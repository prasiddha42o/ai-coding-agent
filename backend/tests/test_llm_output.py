"""Tests for the LLM-output normalizers in backend.agents.llm_output, and
that what they produce always validates against the read schemas."""
import pytest
from pydantic import ValidationError

from backend.agents.llm_output import clean_path, clean_plan_steps, clean_review_notes
from backend.schemas.change import ReviewNote
from backend.schemas.plan import PlanRequest, PlanStep


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("src/app.py", "src/app.py"),
        ("  /src/app.py ", "src/app.py"),
        ("./src/app.py", "src/app.py"),
        ("src\\app.py", "src/app.py"),
        ("", None),
        ("   ", None),
        (None, None),
        (42, None),
    ],
)
def test_clean_path(raw, expected):
    assert clean_path(raw) == expected


def test_clean_plan_steps_repairs_malformed_steps():
    raw = [
        {"title": "Add model", "description": "Create it", "affected_files": ["/a.py", "a.py", 3]},
        {"title": "No description"},
        {"description": "No title or files"},
        {"title": "", "description": ""},
        "not a dict",
    ]

    steps = clean_plan_steps(raw)

    assert [step["title"] for step in steps] == ["Add model", "No description", "No title or files"]
    assert steps[0]["affected_files"] == ["a.py"]
    for step in steps:
        PlanStep.model_validate(step)


@pytest.mark.parametrize("raw", [None, "steps", {"title": "x"}])
def test_clean_plan_steps_rejects_non_lists(raw):
    assert clean_plan_steps(raw) == []


def test_clean_review_notes_repairs_malformed_notes():
    raw = [
        {"severity": "error", "message": "SQL injection", "line": 12},
        {"severity": "critical", "message": "Unknown severity"},
        {"severity": "warning", "message": "Bad line", "line": "12"},
        {"severity": "info", "message": "Bool line", "line": True},
        {"severity": "error"},
        "not a dict",
    ]

    notes = clean_review_notes(raw)

    assert [note["severity"] for note in notes] == ["error", "info", "warning", "info"]
    assert [note["line"] for note in notes] == [12, None, None, None]
    for note in notes:
        ReviewNote.model_validate(note)


@pytest.mark.parametrize("prompt", ["", "   ", "x" * 10_001])
def test_plan_request_rejects_blank_or_huge_prompts(prompt):
    with pytest.raises(ValidationError):
        PlanRequest(prompt=prompt)


def test_plan_request_strips_whitespace():
    assert PlanRequest(prompt="  add tests  ").prompt == "add tests"
