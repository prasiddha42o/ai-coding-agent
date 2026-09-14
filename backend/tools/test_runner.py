"""Detects and executes a repository's test suite (pytest / Jest / npm test).

Best-effort and deterministic — no LLM involved, this is mechanical tool
execution. It does not install the target repository's dependencies first
(auto-installing arbitrary third-party packages on every test run is its
own meaningful trust boundary, out of scope here) — if the runner or the
repo's own deps aren't already available in this environment, the run comes
back as an ERROR result with a clear explanation, not a silent false negative.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from backend.core.config import get_settings
from backend.models.enums import TestRunner, TestStatus


# Stored in TestRun.output and sent to the browser; a runaway suite can print
# megabytes. The end of the output (summary, last failures) matters most.
_MAX_OUTPUT_CHARS = 200_000

# pytest's closing summary, e.g. "== 2 failed, 5 passed, 1 skipped in 0.31s ==".
_PYTEST_SUMMARY_RE = re.compile(r"\b\d+ (?:passed|failed|errors?|skipped)\b.* in [\d.]+s")
_PYTEST_COUNT_RE = re.compile(r"(\d+) (passed|failed|errors?|skipped)\b")


@dataclass
class StackTraceEntry:
    test_name: str
    message: str
    trace: str | None = None


@dataclass
class TestRunResult:
    runner: TestRunner
    command: str
    status: TestStatus
    passed_count: int = 0
    failed_count: int = 0
    skipped_count: int = 0
    duration_ms: int = 0
    output: str = ""
    stack_traces: list[StackTraceEntry] = field(default_factory=list)


def detect_runner(repo_root: Path, metadata: dict | None = None) -> TestRunner:
    package_json = repo_root / "package.json"
    if package_json.exists():
        try:
            package = json.loads(package_json.read_text(encoding="utf-8", errors="ignore"))
        except (json.JSONDecodeError, OSError):
            package = {}
        deps = {**package.get("dependencies", {}), **package.get("devDependencies", {})}
        if "jest" in deps:
            return TestRunner.JEST
        if "test" in package.get("scripts", {}):
            return TestRunner.NPM

    has_pytest_files = (
        (repo_root / "pytest.ini").exists()
        or any(repo_root.glob("test_*.py"))
        or any(repo_root.glob("tests/**/*.py"))
        or any(repo_root.glob("**/test_*.py"))
    )
    if has_pytest_files or (metadata or {}).get("language") == "Python":
        return TestRunner.PYTEST

    return TestRunner.UNKNOWN


def run_tests(repo_root: Path, runner: TestRunner) -> TestRunResult:
    if runner == TestRunner.PYTEST:
        return _run_pytest(repo_root)
    if runner == TestRunner.JEST:
        return _run_jest(repo_root)
    if runner == TestRunner.NPM:
        return _run_npm_test(repo_root)
    return TestRunResult(
        runner=TestRunner.UNKNOWN,
        command="",
        status=TestStatus.SKIPPED,
        output="No supported test runner (pytest / Jest / npm test) was detected in this repository.",
    )


def _as_text(stream: str | bytes | None) -> str:
    # TimeoutExpired carries *bytes* even when run(text=True) was used.
    if isinstance(stream, bytes):
        return stream.decode("utf-8", errors="replace")
    return stream or ""


def _truncate(output: str) -> str:
    if len(output) <= _MAX_OUTPUT_CHARS:
        return output
    return "[output truncated — showing the end]\n" + output[-_MAX_OUTPUT_CHARS:]


def _execute(command: list[str], cwd: Path) -> tuple[int, str, int]:
    settings = get_settings()
    # Keep test runs from littering the workspace with bytecode caches.
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    started = time.monotonic()
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            capture_output=True,
            text=True,
            errors="replace",
            env=env,
            timeout=settings.command_timeout_seconds,
        )
    except FileNotFoundError:
        return 127, f"Command not found: {command[0]}", 0
    except subprocess.TimeoutExpired as exc:
        output = (
            _as_text(exc.stdout)
            + _as_text(exc.stderr)
            + f"\n[test run timed out after {settings.command_timeout_seconds}s]"
        )
        return 124, _truncate(output), int((time.monotonic() - started) * 1000)
    output = _truncate(result.stdout + result.stderr)
    return result.returncode, output, int((time.monotonic() - started) * 1000)


def _pytest_counts(output: str) -> dict[str, int]:
    """Counts from pytest's final summary line only. Searching the whole
    output (as before) matched the first "<n> error" anywhere — a logged
    "404 error" from the code under test turned a green run red."""
    summary = next(
        (line for line in reversed(output.splitlines()) if _PYTEST_SUMMARY_RE.search(line)), ""
    )
    counts = {"passed": 0, "failed": 0, "error": 0, "skipped": 0}
    for number, label in _PYTEST_COUNT_RE.findall(summary):
        counts["error" if label.startswith("error") else label] += int(number)
    return counts


def _run_pytest(repo_root: Path) -> TestRunResult:
    if shutil.which("pytest"):
        command = ["pytest", "-q", "--tb=short", "-p", "no:cacheprovider"]
    elif shutil.which("python3"):
        command = ["python3", "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider"]
    else:
        return TestRunResult(
            runner=TestRunner.PYTEST,
            command="pytest",
            status=TestStatus.ERROR,
            output="Neither pytest nor python3 is available in this environment.",
        )

    returncode, output, duration_ms = _execute(command, repo_root)
    counts = _pytest_counts(output)
    passed, failed, skipped, errors = (
        counts["passed"], counts["failed"], counts["skipped"], counts["error"]
    )

    if returncode == 124:
        status = TestStatus.ERROR
    elif returncode == 5:  # pytest: no tests collected
        status = TestStatus.ERROR
    elif failed > 0 or errors > 0:
        status = TestStatus.FAILED
    elif returncode == 0:
        status = TestStatus.PASSED
    else:
        status = TestStatus.ERROR

    stack_traces = [
        StackTraceEntry(test_name=name, message=message.strip())
        for name, message in re.findall(r"^FAILED (\S+)(?: - (.*))?$", output, re.MULTILINE)
    ]

    return TestRunResult(
        runner=TestRunner.PYTEST,
        command=" ".join(command),
        status=status,
        passed_count=passed,
        failed_count=failed,
        skipped_count=skipped,
        duration_ms=duration_ms,
        output=output,
        stack_traces=stack_traces,
    )


def _run_jest(repo_root: Path) -> TestRunResult:
    if shutil.which("npx") is None:
        return TestRunResult(
            runner=TestRunner.JEST, command="npx jest", status=TestStatus.ERROR,
            output="npx is not available in this environment.",
        )

    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
        report_path = Path(tmp.name)

    # --no-install: run the project's own Jest, never fetch whatever version
    # npm resolves today (unpinned code from the registry, run on this host).
    command = ["npx", "--no-install", "jest", "--json", f"--outputFile={report_path}"]
    returncode, output, duration_ms = _execute(command, repo_root)

    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        report = None
    finally:
        report_path.unlink(missing_ok=True)

    if report is None:
        status = TestStatus.ERROR if returncode != 0 else TestStatus.PASSED
        return TestRunResult(
            runner=TestRunner.JEST, command=" ".join(command), status=status,
            duration_ms=duration_ms, output=output,
        )

    passed, failed, skipped = report.get("numPassedTests", 0), report.get("numFailedTests", 0), report.get("numPendingTests", 0)
    status = TestStatus.PASSED if report.get("success") else TestStatus.FAILED

    stack_traces = []
    for test_file in report.get("testResults", []):
        for assertion in test_file.get("assertionResults", []):
            if assertion.get("status") == "failed":
                stack_traces.append(
                    StackTraceEntry(
                        test_name=assertion.get("fullName", "unknown test"),
                        message="\n".join(assertion.get("failureMessages", []))[:2000],
                    )
                )

    return TestRunResult(
        runner=TestRunner.JEST,
        command=" ".join(command),
        status=status,
        passed_count=passed,
        failed_count=failed,
        skipped_count=skipped,
        duration_ms=duration_ms,
        output=output,
        stack_traces=stack_traces,
    )


def _run_npm_test(repo_root: Path) -> TestRunResult:
    if shutil.which("npm") is None:
        return TestRunResult(
            runner=TestRunner.NPM, command="npm test", status=TestStatus.ERROR,
            output="npm is not available in this environment.",
        )

    command = ["npm", "test", "--silent"]
    returncode, output, duration_ms = _execute(command, repo_root)
    # `npm test` delegates to an arbitrary script — no standard machine-readable
    # summary, so pass/fail is inferred from the exit code alone.
    status = TestStatus.PASSED if returncode == 0 else TestStatus.FAILED

    return TestRunResult(
        runner=TestRunner.NPM, command=" ".join(command), status=status,
        duration_ms=duration_ms, output=output,
    )
