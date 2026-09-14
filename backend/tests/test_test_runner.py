"""Testing-agent tooling: pytest summary parsing, timeout handling, output
truncation, and ZIP root flattening. No database."""
import subprocess

import pytest

from backend.tools import test_runner
from backend.utils.fs import flatten_single_root


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("....\n4 passed in 0.10s\n", {"passed": 4, "failed": 0, "error": 0, "skipped": 0}),
        (
            "FAILED t.py::test_a - assert 1 == 2\n"
            "===== 1 failed, 3 passed, 2 skipped, 1 warning in 0.31s =====\n",
            {"passed": 3, "failed": 1, "error": 0, "skipped": 2},
        ),
        ("E   ImportError\n== 2 errors in 0.05s ==\n", {"passed": 0, "failed": 0, "error": 2, "skipped": 0}),
        # Log lines from the code under test must not be mistaken for the summary.
        (
            "GET /missing -> 404 error\nretrying: 3 failed attempts\n5 passed in 1.20s\n",
            {"passed": 5, "failed": 0, "error": 0, "skipped": 0},
        ),
        ("no tests ran in 0.01s\n", {"passed": 0, "failed": 0, "error": 0, "skipped": 0}),
    ],
)
def test_pytest_counts_come_from_the_summary_line(output, expected):
    assert test_runner._pytest_counts(output) == expected


def test_timeout_with_byte_output_does_not_crash(monkeypatch, tmp_path):
    def fake_run(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="pytest", timeout=1, output=b"partial out\n", stderr=b"err\n")

    monkeypatch.setattr(test_runner.subprocess, "run", fake_run)
    returncode, output, _ = test_runner._execute(["pytest"], tmp_path)

    assert returncode == 124
    assert "partial out" in output and "err" in output and "timed out" in output


def test_long_output_keeps_the_end():
    output = "x" * (test_runner._MAX_OUTPUT_CHARS + 50) + "5 passed in 1s"
    truncated = test_runner._truncate(output)
    assert truncated.endswith("5 passed in 1s")
    assert len(truncated) < len(output)


def test_flatten_ignores_macos_metadata(tmp_path):
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / "main.py").write_text("")
    (tmp_path / "__MACOSX").mkdir()
    (tmp_path / "__MACOSX" / "._main.py").write_text("")

    flatten_single_root(tmp_path)

    assert sorted(p.name for p in tmp_path.iterdir()) == ["main.py"]


def test_flatten_handles_child_with_same_name_as_wrapper(tmp_path):
    (tmp_path / "project" / "project").mkdir(parents=True)
    (tmp_path / "project" / "project" / "inner.py").write_text("")
    (tmp_path / "project" / "setup.py").write_text("")

    flatten_single_root(tmp_path)

    assert sorted(p.name for p in tmp_path.iterdir()) == ["project", "setup.py"]
    assert (tmp_path / "project" / "inner.py").exists()
