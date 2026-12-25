"""A temp git repo with one commit, for the tests that need a library or a backup to work on.

Making one takes eight git starts, and hundreds of tests want one, so ``RepoCopies`` makes each kind once and hands every
test a copy of its folder (the ``repo_copy`` fixture). A copy shares nothing with the one it came from."""

import shutil
import subprocess
from pathlib import Path


def git(repo, *args, check=True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=check)


def local_identity(path: Path) -> None:
    """The repo's own identity (CI has none), no signing, and no hooks: a laptop's machine-wide hooks path may
    refuse commits by an author it does not know."""
    for name, value in (("user.name", "Test"), ("user.email", "test@example.invalid"),
                        ("commit.gpgsign", "false"), ("core.autocrlf", "false"),
                        ("core.hooksPath", str(path.parent / "no-hooks"))):
        git(path, "config", name, value)


def make_repo(path: Path, name: str = "README.md", text: str = "transcripts\n") -> Path:
    """A repo on main with its own identity and one commit, which adds the file ``name``."""
    path.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True, capture_output=True)
    local_identity(path)
    (path / name).write_text(text, encoding="utf-8")
    git(path, "add", "--", name)
    git(path, "commit", "-q", "-m", "first")
    return path


class RepoCopies:
    """``copies(path, name, text)`` is ``make_repo(path, name, text)``, made by git the first time only."""

    def __init__(self, new_folder):
        self._new_folder = new_folder  # each call gives an empty folder of its own, which nothing else writes in
        self._originals: dict[tuple[str, str], Path] = {}

    def __call__(self, path: Path, name: str = "README.md", text: str = "transcripts\n") -> Path:
        original = self._originals.get((name, text))
        if original is None:
            original = make_repo(self._new_folder() / "original", name, text)
            # git's sample hooks: more files than the rest of the folder, and never run
            shutil.rmtree(original / ".git" / "hooks", ignore_errors=True)
            self._originals[name, text] = original
        return Path(shutil.copytree(original, path))
