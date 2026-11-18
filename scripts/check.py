"""Run every check this project has, in one call, from the repo's own environment:

    .venv\\Scripts\\python.exe scripts\\check.py              (tests on every core)
    .venv\\Scripts\\python.exe scripts\\check.py --workers 4  (fewer cores, e.g. while builders share the laptop)
    .venv\\Scripts\\python.exe scripts\\check.py --serial     (tests one at a time)

The tests, the secret scan of the whole git history and the audit of every pinned requirements file run side by side.
Each one's output goes to .check-logs\\<name>.log; the screen shows one line per check. The exit code is 0 only when
every check ran and passed: a check whose program is missing counts as a failure, so a silent skip cannot pass.
CI runs the same kinds of check in its own jobs (pip-audit there, OSV-Scanner here), so the two audits may not always
agree. The secret scan reads committed history only, as CI's does: a key in an uncommitted file is not seen.
"""

import argparse
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Check:
    name: str
    cmd: list[str]
    how_to_get: str = ""


@dataclass(frozen=True)
class Result:
    name: str
    state: str  # "passed", "failed" or "not_run"
    code: int | None
    seconds: float
    log: Path
    why: str = ""


def default_checks(root: Path, python: str, workers: str | None) -> list[Check]:
    """The project's checks. ``workers`` is pytest-xdist's ``-n`` value, or None for one process."""
    tests = [python, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    tests += ["-p", "no:xdist"] if workers is None else ["-n", workers]
    secrets = ["gitleaks", "git", str(root), "--no-banner", "--redact"]
    deps = ["osv-scanner", "scan", "source"]
    # The engine's pins sit inside the package, so the installed app carries them; they are audited like the rest.
    pin_files = sorted(root.glob("requirements*.txt")) + sorted(
        (root / "src" / "study_transcriber" / "engine").glob("requirements*.txt"))
    for pins in pin_files:
        deps += ["-L", str(pins)]
    return [
        Check("tests", tests),
        Check("secrets", secrets, how_to_get="winget install Gitleaks.Gitleaks"),
        Check("deps", deps, how_to_get="winget install Google.OSVScanner"),
    ]


TIMEOUT_SECONDS = 20 * 60  # far above any check's normal time; a hung scan must not hold the command for good


def _run_one(check: Check, logs: Path, cwd: Path, timeout: float) -> Result:
    log = logs / f"{check.name}.log"
    if shutil.which(check.cmd[0]) is None:
        why = f"{check.cmd[0]} not found" + (f"; get it with: {check.how_to_get}" if check.how_to_get else "")
        _note(log, why)
        return Result(check.name, "not_run", None, 0.0, log, why=why)
    started = time.monotonic()
    try:
        with log.open("wb") as out:
            code = subprocess.run(check.cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out,
                                  stderr=subprocess.STDOUT, timeout=timeout).returncode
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
    args = parser.parse_args(argv)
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
