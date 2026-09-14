"""Agent write-path safety and the Git agent's commit scoping. No database:
uses throwaway git repositories under tmp_path."""
import git
import pytest

from backend.agents.git_session_agent import commit_files
from backend.core.exceptions import ValidationAppError
from backend.utils.fs import resolve_agent_path


@pytest.fixture
def repo_root(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    repo = git.Repo.init(root)
    with repo.config_writer() as config:
        config.set_value("user", "name", "Test")
        config.set_value("user", "email", "test@example.com")
    (root / "app.py").write_text("v1\n")
    (root / "old.py").write_text("old\n")
    repo.git.add(A=True)
    repo.index.commit("initial")
    return root


@pytest.mark.parametrize("path", ["app.py", "src/new.py", "a/../b.py", ".github/workflows/ci.yml", ".gitignore"])
def test_ordinary_paths_are_allowed(repo_root, path):
    assert resolve_agent_path(repo_root, path) is not None


@pytest.mark.parametrize(
    "path",
    [
        ".git/hooks/pre-commit",
        ".git/config",
        ".GIT/config",
        "sub/.git/config",
        "../outside.py",
        "/etc/passwd",
        "",
        ".",
    ],
)
def test_dangerous_paths_are_refused(repo_root, path):
    assert resolve_agent_path(repo_root, path) is None


def test_symlink_into_git_dir_is_refused(repo_root):
    (repo_root / "innocent").symlink_to(repo_root / ".git")
    assert resolve_agent_path(repo_root, "innocent/hooks/pre-commit") is None


def test_commit_includes_only_the_given_files(repo_root):
    (repo_root / "app.py").write_text("v2\n")
    (repo_root / "old.py").unlink()
    (repo_root / "leftover.txt").write_text("test-run junk\n")  # not part of the plan

    sha, branch = commit_files(repo_root, ["app.py", "old.py"], "feat: change app")

    repo = git.Repo(repo_root)
    committed = repo.commit(sha)
    assert set(committed.stats.files) == {"app.py", "old.py"}
    assert branch == repo.active_branch.name
    assert "leftover.txt" in repo.untracked_files


def test_commit_ignores_previously_staged_files(repo_root):
    repo = git.Repo(repo_root)
    (repo_root / "stale.py").write_text("from an abandoned plan\n")
    repo.git.add("stale.py")
    (repo_root / "app.py").write_text("v2\n")

    sha, _ = commit_files(repo_root, ["app.py"], "fix: app")

    assert set(repo.commit(sha).stats.files) == {"app.py"}


def test_untracked_deleted_file_does_not_break_staging(repo_root):
    (repo_root / "app.py").write_text("v2\n")
    sha, _ = commit_files(repo_root, ["app.py", "never-existed.py"], "fix: app")
    assert set(git.Repo(repo_root).commit(sha).stats.files) == {"app.py"}


def test_nothing_to_commit_raises(repo_root):
    with pytest.raises(ValidationAppError, match="Nothing to commit"):
        commit_files(repo_root, ["app.py"], "chore: no-op")
