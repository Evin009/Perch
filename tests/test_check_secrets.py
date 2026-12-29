"""The CI secret check, run on throwaway git repos that hold only empty files."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "check_secrets.sh"

CAUGHT_BEFORE = [
    "credentials.json", "config/token.json", ".env", ".env.local", ".env.d/prod",
    "perch.db", "perch.db-wal", "perch.db-shm", "perch.db-journal",
    "perch.sqlite", "perch.sqlite3", "m.gguf", "m.safetensors", "m.bin",
]
MISSED_BEFORE = [
    "café.db", "données/token.json", 'quo"te.db', "tab\there.db", "new\nline.db",
    "client_secret_123-abc.apps.googleusercontent.com.json",
    "config/client_secret_123.json",
    "perch.sqlite-wal", "perch.sqlite-shm", "perch.sqlite-journal",
    "perch.sqlite3-wal", "perch.sqlite3-shm", "perch.sqlite3-journal",
]
ALLOWED = [
    "README.md", "café.md", "perch/db.py", "my_credentials.json", "token.json.md",
    "environment.env.py", "client_secret_notes.md", "client_secret_docs/a.json", "a b.txt",
]


class Repo:
    def __init__(self, path):
        self.path = path
        # Ignores the real git config, so the identity and settings stay in here.
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(
            GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
            GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.invalid",
            GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.invalid",
        )

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.path, env=self.env,
            check=True, capture_output=True, text=True,
        ).stdout.strip()

    def add(self, *names):
        for name in names:
            file = self.path / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
        return self.commit()

    def remove(self, name):
        (self.path / name).unlink()
        return self.commit()

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "change")
        return self.git("rev-parse", "HEAD")

    def check(self, base, head="HEAD"):
        return subprocess.run(
            ["/bin/bash", str(SCRIPT), base, head], cwd=self.path, env=self.env,
            capture_output=True, text=True,
        )


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    repo = Repo(path)
    repo.git("init", "-q", "-b", "main")
    repo.base = repo.add(*ALLOWED)
    return repo


def test_clean_repo_passes(repo):
    repo.add("perch/new.py")
    result = repo.check(repo.base)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("name", CAUGHT_BEFORE + MISSED_BEFORE)
def test_bad_name_fails(repo, name):
    commit = repo.add(name)
    result = repo.check(repo.base)
    assert result.returncode == 1
    if name.isprintable():
        assert f"{commit} {name}\n" in result.stdout


@pytest.mark.parametrize("name", CAUGHT_BEFORE + MISSED_BEFORE)
def test_gitignore_covers_the_same_names(repo, name):
    (repo.path / ".gitignore").write_text((ROOT / ".gitignore").read_text())
    repo.git("check-ignore", "-q", "--", name)  # exits 1 if not ignored


def test_gitignore_leaves_other_names_alone(repo):
    (repo.path / ".gitignore").write_text((ROOT / ".gitignore").read_text())
    assert repo.git("ls-files", "--cached", "--ignored", "--exclude-standard") == ""


def test_secret_added_then_removed_fails(repo):
    commit = repo.add("token.json")
    repo.remove("token.json")
    result = repo.check(repo.base)
    assert result.returncode == 1
    assert f"{commit} token.json\n" in result.stdout


def test_secret_removed_on_a_merged_branch_fails(repo):
    """What CI sees: HEAD is a merge commit, and the PR commits sit on its second parent."""
    repo.git("switch", "-q", "-c", "pr")
    commit = repo.add("token.json")
    repo.remove("token.json")
    repo.git("switch", "-q", "main")
    base = repo.add("other.md")
    repo.git("merge", "-q", "--no-ff", "-m", "merge", "pr")
    result = repo.check(base)
    assert result.returncode == 1
    assert f"{commit} token.json\n" in result.stdout


def test_secret_added_by_the_merge_commit_itself_fails(repo):
    repo.git("switch", "-q", "-c", "pr")
    repo.add("feature.md")
    repo.git("switch", "-q", "main")
    repo.git("merge", "-q", "--no-ff", "--no-commit", "pr")
    commit = repo.add("token.json")
    repo.remove("token.json")
    result = repo.check(repo.base)
    assert result.returncode == 1
    assert f"{commit} token.json\n" in result.stdout


def test_only_the_range_and_all_modes(repo):
    repo.add("token.json")
    clean = repo.remove("token.json")
    assert repo.check(clean).returncode == 0  # already on the base, not from this PR
    assert repo.check("--all").returncode == 1


@pytest.mark.parametrize("base", ["", "0" * 40, "1" * 40])
def test_missing_base_fails(repo, base):
    result = repo.check(base)
    assert result.returncode == 2
    assert "not in this clone" in result.stderr


def test_shallow_clone_fails(repo, tmp_path):
    repo.add("token.json")
    repo.remove("token.json")
    repo.git("clone", "-q", "--depth", "1", repo.path.as_uri(), str(tmp_path / "shallow"))
    repo.path = tmp_path / "shallow"
    result = repo.check("HEAD")
    assert result.returncode == 2
    assert "shallow" in result.stderr


def test_file_name_is_not_run_or_split(repo):
    repo.add("$(touch pwned).db", "x\n::error::fake.db")
    result = repo.check(repo.base)
    assert result.returncode == 1
    assert "$(touch pwned).db" in result.stdout
    assert not (repo.path / "pwned").exists()
    assert not any(line.startswith("::") for line in result.stdout.splitlines())
