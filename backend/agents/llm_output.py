"""Normalizes structured LLM output before it's persisted.

The tool schemas tell the model what shape to return, but nothing on our
side enforces it: a step without a description or a review note with an
unknown severity would be stored as-is and then fail Pydantic validation
on every later read of that plan (a 500, not a bad answer). Everything the
agents store from a model response goes through here first.
"""
from typing import Any

_REVIEW_SEVERITIES = {"info", "warning", "error"}


def clean_path(value: Any) -> str | None:
    """Repo-relative POSIX path, or None if the value isn't usable."""
    if not isinstance(value, str):
        return None
    path = value.strip().replace("\\", "/").lstrip("/")
    while path.startswith("./"):
        path = path[2:]
    return path or None


def _clean_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def clean_plan_steps(raw_steps: Any) -> list[dict]:
    if not isinstance(raw_steps, list):
        return []

    steps: list[dict] = []
    for raw in raw_steps:
        if not isinstance(raw, dict):
            continue
        title = _clean_text(raw.get("title"))
        description = _clean_text(raw.get("description"))
        if not title and not description:
            continue

        files: list[str] = []
        raw_files = raw.get("affected_files")
        for raw_file in raw_files if isinstance(raw_files, list) else []:
            path = clean_path(raw_file)
            if path and path not in files:
                files.append(path)

        steps.append(
            {
                "title": title or description[:80],
                "description": description,
                "affected_files": files,
            }
        )
    return steps


def clean_review_notes(raw_notes: Any) -> list[dict]:
    if not isinstance(raw_notes, list):
        return []

    notes: list[dict] = []
    for raw in raw_notes:
        if not isinstance(raw, dict):
            continue
        message = _clean_text(raw.get("message"))
        if not message:
            continue
        severity = raw.get("severity")
        line = raw.get("line")
        notes.append(
            {
                "severity": severity if severity in _REVIEW_SEVERITIES else "info",
                "message": message,
                # bool is an int subclass — exclude it explicitly.
                "line": line if isinstance(line, int) and not isinstance(line, bool) and line > 0 else None,
            }
        )
    return notes
