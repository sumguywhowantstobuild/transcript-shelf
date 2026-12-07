"""Run every check this project has, in one call, from the repo's own environment:

    .venv\\Scripts\\python.exe scripts\\check.py              (tests on every core)
    .venv\\Scripts\\python.exe scripts\\check.py --workers 4  (fewer cores, e.g. while builders share the laptop)
    .venv\\Scripts\\python.exe scripts\\check.py --serial     (tests one at a time)

The tests, the secret scan of the whole git history (every branch and tag), the audit of every pinned requirements
file and of the deploy tool's npm lockfile (site/package-lock.json) and the private-marker search of the history run side by side. Each one's output goes to .check-logs\\<name>.log;
the screen shows one line per check. The exit code is 0 only when every check ran and passed: a check whose program is
missing, or whose precondition is not met, counts as a failure (NOT RUN), so a silent skip cannot pass.
CI runs the same kinds of check in its own jobs (pip-audit there, OSV-Scanner here), so the two audits may not always
agree. The secret scan reads committed history only, as CI's does: a key in an uncommitted file is not seen.

The ``private`` check needs the maintainer's private marker list (a file outside the repository, named by the
environment variable TRANSCRIPT_SHELF_PRIVATE_MARKERS). It first asks GitHub (through ``gh``) which pull requests were opened
from this repository's own branches, fetches only their heads into refs/remotes/pull/<number>/head and removes any other
refs/remotes/pull/* ref, saves the listing it used inside the clone's git folder (the test reads that copy and never calls ``gh``:
the tests hide the person's own settings folder, where ``gh`` keeps its sign-in), then runs only the test that searches every ref
for the markers. A pull request from a fork is never
fetched: its commits are a stranger's, and one holding an email address or a token-shaped string would otherwise fail the check for
good. If ``gh`` is missing or the listing fails, the check fails with the reason. Without the variable, or with a file that
cannot be read, it is NOT RUN and the run fails: the test alone would be skipped, and a skip passes.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

ROOT = Path(__file__).resolve().parent.parent
PRIVATE_MARKERS_VARIABLE = "TRANSCRIPT_SHELF_PRIVATE_MARKERS"
MARKER_TEST = "test_history_holds_no_private_marker"
PULL_REFS = "refs/remotes/pull/"  # where the heads of this repository's own pull requests are kept in a clone
PULL_LISTING = "repos/{owner}/{repo}/pulls?state=all&per_page=100"  # every state (open, closed, merged); gh fills the placeholders in
PULL_LISTING_FILE = "transcript-shelf-pull-listing.json"  # the listing the private check's step used, kept in the clone's git folder


@dataclass(frozen=True)
class Check:
    name: str
    cmd: list[str]
    how_to_get: str = ""
    before: tuple[list[str], ...] = ()  # commands run first, in order, into the same log; one that fails ends the check
    unmet: str = ""  # a reason the check cannot run at all: it is then NOT RUN (and the whole run fails)


@dataclass(frozen=True)
class Result:
    name: str
    state: str  # "passed", "failed" or "not_run"
    code: int | None
    seconds: float
    log: Path
    why: str = ""


class PullListingError(Exception):
    """The list of pull requests could not be read; the message says why, in plain words."""


def _json_values(text: str) -> list[object]:
    """Every JSON value in ``text``, one after the other (``gh api --paginate`` prints one array per page)."""
    decoder = json.JSONDecoder()
    values, at = [], 0
    while True:
        while at < len(text) and text[at] in " \t\r\n":
            at += 1
        if at >= len(text):
            break
        value, at = decoder.raw_decode(text, at)
        values.append(value)
    if not values:
        raise ValueError("the pull-request listing is empty")
    return values


def own_branch_pull_numbers(listing: str) -> list[int]:
    """The numbers of the pull requests opened from this repository's own branches, from GitHub's pull-request listing (the
    REST answer, any state, one array per page): the head's repository is the base's. A pull request from a fork, or whose head
    repository is gone (null), is left out. An answer that is not the expected shape raises ValueError: it is never read as
    "no pull requests", which would let the check pass on nothing."""
    numbers: set[int] = set()
    for page in _json_values(listing):
        if not isinstance(page, list):
            raise ValueError("a page of the pull-request listing is not a list")
        for item in page:
            if not isinstance(item, dict):
                raise ValueError("a pull request in the listing is not an object")
            number = item.get("number")
            if not isinstance(number, int) or isinstance(number, bool) or number < 1:
                raise ValueError("a pull request in the listing has no usable number")
            head, base = item.get("head"), item.get("base")
            if not isinstance(head, dict) or "repo" not in head or not isinstance(base, dict) or not isinstance(base.get("repo"), dict):
                raise ValueError(f"pull request {number} in the listing lacks its head or base repository")
            base_name = base["repo"].get("full_name")
            if not isinstance(base_name, str) or not base_name:
                raise ValueError(f"pull request {number} in the listing names no base repository")
            if head["repo"] is None:
                continue  # the head's repository was deleted: not one of our branches
            head_name = head["repo"].get("full_name") if isinstance(head["repo"], dict) else None
            if not isinstance(head_name, str) or not head_name:
                raise ValueError(f"pull request {number} in the listing names no head repository")
            if head_name.casefold() == base_name.casefold():
                numbers.add(number)
    return sorted(numbers)


def pull_head_refspecs(numbers: list[int]) -> list[str]:
    """Exactly one refspec for each number: that pull request's head, kept in refs/remotes/pull/<number>/head. (Not in
    refs/remotes/pull/<number>: a pull request's own CI run holds refs/remotes/pull/<number>/merge, and git cannot create a ref
    with that name next to it.)"""
    return [f"+refs/pull/{n}/head:{PULL_REFS}{n}/head" for n in sorted(set(numbers))]


def fetch_pull_heads(root: Path, numbers: list[int]) -> list[str]:
    """The command that fetches those pull requests' heads, so a search of every ref reads them (read-only, no tags); an empty
    list when there are none ("git fetch origin" alone would fetch something else)."""
    refspecs = pull_head_refspecs(numbers)
    return ["git", "-C", str(root), "fetch", "--quiet", "--no-tags", "origin", *refspecs] if refspecs else []


def list_pull_requests(root: Path, which: Callable[[str], str | None] = shutil.which,
                       run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> str:
    """GitHub's pull-request listing (every state, every page) for the repository in ``root``, read through the signed-in ``gh``."""
    gh = which("gh")
    if gh is None:
        raise PullListingError("gh (the GitHub command line) is not installed or not on the path, so the pull requests cannot be "
                               "listed; get it with: winget install GitHub.cli, then sign in with: gh auth login")
    try:
        done = run([gh, "api", "--paginate", PULL_LISTING], cwd=root, stdin=subprocess.DEVNULL, capture_output=True, timeout=180)
    except subprocess.TimeoutExpired:
        raise PullListingError("gh did not answer in time, so the pull requests cannot be listed") from None
    except OSError as error:
        raise PullListingError(f"gh could not be started ({type(error).__name__})") from None
    if done.returncode != 0:
        why = done.stderr.decode("utf-8", errors="replace").strip()[:300]
        raise PullListingError(f"gh could not list the pull requests (exit {done.returncode})" + (f": {why}" if why else ""))
    return done.stdout.decode("utf-8", errors="replace")


def saved_pull_listing_path(root: Path) -> Path:
    """Where the private check's step saves the listing it used: inside the clone's git folder, so never a file of the project."""
    try:
        done = subprocess.run(["git", "-C", str(root), "rev-parse", "--git-path", PULL_LISTING_FILE], stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise PullListingError(f"git could not run ({type(error).__name__}), so the clone's git folder cannot be found") from None
    if done.returncode != 0:
        raise PullListingError("git could not find the clone's git folder: " + done.stderr.decode("utf-8", errors="replace").strip()[:300])
    path = Path(done.stdout.decode("utf-8", errors="replace").strip())
    return path if path.is_absolute() else Path(root) / path  # (git gives it relative to the folder it ran in)


def read_saved_pull_listing(root: Path) -> str:
    """The listing the private check's step saved for the marker test, which never calls gh itself: the tests hide the person's own
    settings folder, where gh keeps its sign-in."""
    path = saved_pull_listing_path(root)
    try:
        return path.read_bytes().decode("utf-8", errors="replace")
    except FileNotFoundError:
        raise PullListingError("no saved pull-request listing: run scripts\\check.py, whose private check lists the pull requests "
                               "and saves the listing before this test") from None
    except OSError as error:
        raise PullListingError(f"the saved pull-request listing could not be read ({type(error).__name__})") from None


def _forget_saved_pull_listing(root: Path) -> None:
    """Removes an older saved listing when the step fails before it gets that far. Best effort: if git cannot even find the git
    folder, the marker test cannot read the clone either, so it fails anyway."""
    try:
        saved_pull_listing_path(root).unlink(missing_ok=True)
    except (PullListingError, OSError):
        pass


def fetch_own_pull_heads(root: Path, listing: Callable[[], str] | None = None) -> int:
    """The private check's step before its test: list the pull requests, fetch the heads of the ones from this repository's own
    branches, and remove every other refs/remotes/pull/* ref the clone holds (an older fetch of every head left them), so a
    stranger's pull request is never in what the marker search reads. The listing it used is saved for the marker test once every
    step worked; an older copy is removed first, so a step that fails leaves none. Prints what it did or why it could not; 0 on
    success."""
    try:
        text = listing() if listing is not None else list_pull_requests(root)
        numbers = own_branch_pull_numbers(text)
    except (PullListingError, ValueError) as error:
        _forget_saved_pull_listing(root)
        print(f"The pull requests of this repository's own branches could not be listed, so the check cannot run: {error}")
        return 1
    try:
        saved = saved_pull_listing_path(root)
        saved.unlink(missing_ok=True)  # an older run's copy goes before anything else can fail
    except PullListingError as error:
        print(f"The check cannot run: {error}")
        return 1
    except OSError as error:
        print(f"The older saved pull-request listing could not be removed ({type(error).__name__}), so the check cannot run")
        return 1
    wanted = {f"{PULL_REFS}{n}/head" for n in numbers}  # (an older fetch's plain refs/remotes/pull/<n> go first: they would block these)
    try:
        held = subprocess.run(["git", "-C", str(root), "for-each-ref", "--format=%(refname)", PULL_REFS], stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=120)
        if held.returncode != 0:
            print("git could not list the clone's pull-request refs: " + held.stderr.decode("utf-8", errors="replace").strip()[:300])
            return 1
        stale = [ref for ref in held.stdout.decode("utf-8", errors="replace").split() if ref not in wanted]
        for ref in stale:
            code = subprocess.run(["git", "-C", str(root), "update-ref", "-d", ref], stdin=subprocess.DEVNULL,
                                  capture_output=True, timeout=120).returncode
            if code != 0:
                print(f"could not remove {ref}, which is not a pull request of this repository's own branches")
                return 1
        command = fetch_pull_heads(root, numbers)
        code = subprocess.run(command, stdin=subprocess.DEVNULL, timeout=600).returncode if command else 0
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"git could not run ({type(error).__name__})")
        return 1
    if code != 0:
        print(f"git could not fetch the pull-request heads (exit {code})")
        return 1
    try:
        saved.write_bytes(text.encode("utf-8"))
    except OSError as error:
        print(f"The pull-request listing could not be saved for the marker test ({type(error).__name__})")
        return 1
    print(f"{len(numbers)} pull-request heads from this repository's own branches fetched"
          + (f" (numbers {', '.join(map(str, numbers))})" if numbers else "; nothing to fetch")
          + f"; {len(stale)} other pull-request refs removed")
    return 0


def _marker_list_problem(environ: Mapping[str, str]) -> str:
    """Why the private marker list cannot be used ("" when it can). Names the variable, never the file's path."""
    value = environ.get(PRIVATE_MARKERS_VARIABLE, "")
    if not value:
        return (f"{PRIVATE_MARKERS_VARIABLE} is not set: the private marker list lives only on the maintainer's computer, and "
                "the history is not searched for its markers without it")
    path = Path(value)
    if not path.is_file() or not os.access(path, os.R_OK):
        return f"{PRIVATE_MARKERS_VARIABLE} does not name a readable file"
    return ""


def default_checks(root: Path, python: str, workers: str | None,
                   environ: Mapping[str, str] | None = None) -> list[Check]:
    """The project's checks. ``workers`` is pytest-xdist's ``-n`` value, or None for one process."""
    environ = os.environ if environ is None else environ
    # A node id relative to the folder pytest runs in (the repo, see run_checks): given as an absolute path, pytest's
    # --deselect matches nothing.
    marker_test = f"tests/test_public_repo.py::{MARKER_TEST}"
    tests = [python, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--deselect", marker_test]  # (the private check runs it)
    tests += ["-p", "no:xdist"] if workers is None else ["-n", workers]
    # -rP puts the test's own summary (what it read, how many binary blobs it could only search as bytes) in the log.
    private = [python, "-m", "pytest", "-q", "-rP", "-p", "no:cacheprovider", "-p", "no:xdist", marker_test]
    # --log-opts=--all: every branch and tag, not only the checked-out one (a repository made public shows them all).
    secrets = ["gitleaks", "git", str(root), "--no-banner", "--redact", "--log-opts=--all"]
    deps = ["osv-scanner", "scan", "source"]
    # The engine's pins sit inside the package, so the installed app carries them; they are audited like the rest.
    pin_files = sorted(root.glob("requirements*.txt")) + sorted(
        (root / "src" / "transcript_shelf" / "engine").glob("requirements*.txt"))
    # The deploy tool's npm packages (site/package-lock.json, hashes and all) are audited too; OSV-Scanner reads that file natively.
    pin_files += sorted((root / "site").glob("package-lock.json"))
    for pins in pin_files:
        deps += ["-L", str(pins)]
    return [
        Check("tests", tests),
        Check("secrets", secrets, how_to_get="winget install Gitleaks.Gitleaks"),
        Check("deps", deps, how_to_get="winget install Google.OSVScanner"),
        # The step before it is this script's own mode: it lists the pull requests, fetches the own-branch heads and fails with a reason.
        Check("private", private, unmet=_marker_list_problem(environ),
              before=([python, str(Path(__file__).resolve()), "--fetch-own-pull-heads", str(root)],)),
    ]


TIMEOUT_SECONDS = 20 * 60  # far above any check's normal time; a hung scan must not hold the command for good


def _run_one(check: Check, logs: Path, cwd: Path, timeout: float) -> Result:
    log = logs / f"{check.name}.log"
    if check.unmet:
        _note(log, check.unmet)
        return Result(check.name, "not_run", None, 0.0, log, why=check.unmet)
    steps = [*check.before, check.cmd]
    for step in steps:
        if shutil.which(step[0]) is None:
            why = f"{step[0]} not found" + (f"; get it with: {check.how_to_get}" if check.how_to_get else "")
            _note(log, why)
            return Result(check.name, "not_run", None, 0.0, log, why=why)
    started = time.monotonic()
    code = 0
    try:
        with log.open("wb") as out:
            for step in steps:  # a step that fails ends the check: the main command never runs after a failed fetch
                code = subprocess.run(step, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out,
                                      stderr=subprocess.STDOUT, timeout=timeout).returncode
                if code != 0:
                    break
    except subprocess.TimeoutExpired:
        return Result(check.name, "failed", None, time.monotonic() - started, log,
                      why=f"stopped after {timeout:.0f} s")
    except OSError as error:
        why = f"could not start ({type(error).__name__})"
        _note(log, why)
        return Result(check.name, "not_run", None, time.monotonic() - started, log, why=why)
    seconds = time.monotonic() - started
    return Result(check.name, "passed" if code == 0 else "failed", code, seconds, log)


def _note(log: Path, why: str) -> None:
    try:
        log.write_text(f"not run: {why}\n", encoding="utf-8")
    except OSError:
        pass  # the summary line still says why


def run_checks(checks: list[Check], logs: Path, cwd: Path = ROOT,
               timeout: float = TIMEOUT_SECONDS) -> list[Result]:
    """Every check at once, each in its own thread; one result per check, in the order given. A check whose thread
    ended without a result counts as not run, so no check can drop out of the summary."""
    logs.mkdir(parents=True, exist_ok=True)
    results: list[Result | None] = [None] * len(checks)

    def work(index: int, check: Check) -> None:
        results[index] = _run_one(check, logs, cwd, timeout)

    threads = [threading.Thread(target=work, args=(i, c), daemon=True) for i, c in enumerate(checks)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return [r if r is not None else Result(c.name, "not_run", None, 0.0, logs / f"{c.name}.log",
                                           why="the check stopped without a result")
            for r, c in zip(results, checks)]


def summary(results: list[Result]) -> list[str]:
    lines = []
    for r in results:
        if r.state == "passed":
            lines.append(f"PASS     {r.name} ({r.seconds:.0f} s)")
        elif r.state == "failed":
            how = r.why or f"exit {r.code}"
            lines.append(f"FAIL     {r.name}: {how} after {r.seconds:.0f} s; see {r.log}")
        else:
            lines.append(f"NOT RUN  {r.name}: {r.why}")
    return lines


def exit_code(results: list[Result]) -> int:
    """0 only when there was at least one check and every one passed."""
    return 0 if results and all(r.state == "passed" for r in results) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run every check of this project in one call.")
    parser.add_argument("--workers", default="auto", help="test processes for pytest-xdist (default: auto)")
    parser.add_argument("--serial", action="store_true", help="run the tests in one process")
    parser.add_argument("--logs", default=str(ROOT / ".check-logs"), help="folder for each check's log")
    parser.add_argument("--fetch-own-pull-heads", metavar="REPO", help="(used by the private check) fetch the heads of the pull "
                        "requests opened from this repository's own branches into REPO, and nothing else")
    parser.add_argument("--own-pull-refspecs", action="store_true", help="(used by CI's secret scan) read GitHub's pull-request "
                        "listing on standard input and print the fetch refspec of each pull request from the repository's own branches")
    args = parser.parse_args(argv)
    if args.fetch_own_pull_heads:
        return fetch_own_pull_heads(Path(args.fetch_own_pull_heads))
    if args.own_pull_refspecs:
        try:
            refspecs = pull_head_refspecs(own_branch_pull_numbers(sys.stdin.buffer.read().decode("utf-8", errors="replace")))
        except ValueError as error:
            print(f"The pull-request listing could not be read: {error}", file=sys.stderr)
            return 1
        for refspec in refspecs:  # (none: nothing is printed, not even an empty line)
            print(refspec)
        return 0
    workers = None if args.serial else args.workers
    checks = default_checks(ROOT, sys.executable, workers)
    started = time.monotonic()
    results = run_checks(checks, Path(args.logs))
    for line in summary(results):
        print(line)
    print(f"{'All checks passed' if exit_code(results) == 0 else 'Checks failed'} in {time.monotonic() - started:.0f} s")
    return exit_code(results)


if __name__ == "__main__":
    sys.exit(main())
