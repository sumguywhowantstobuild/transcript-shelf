"""The one check command (scripts/check.py): every check in one call, side by side, with a log each and a plain
summary. The checks themselves are faked here with small Python programs, so these tests run in a second or two."""

import importlib.util
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location("check_script", ROOT / "scripts" / "check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = _load()


def _fake(tmp_path: Path, name: str, body: str) -> list[str]:
    script = tmp_path / f"{name}.py"
    script.write_text(body, encoding="utf-8")
    return [sys.executable, "-I", str(script)]


def test_all_pass_exits_0_and_logs_each(tmp_path):
    checks = [check.Check("one", _fake(tmp_path, "one", "print('fine one')")),
              check.Check("two", _fake(tmp_path, "two", "print('fine two')"))]
    logs = tmp_path / "logs"
    results = check.run_checks(checks, logs)
    assert [r.state for r in results] == ["passed", "passed"]
    assert check.exit_code(results) == 0
    assert "fine one" in (logs / "one.log").read_text(encoding="utf-8")
    assert "fine two" in (logs / "two.log").read_text(encoding="utf-8")


def test_one_failing_check_exits_1_and_is_named(tmp_path):
    checks = [check.Check("good", _fake(tmp_path, "good", "pass")),
              check.Check("bad", _fake(tmp_path, "bad", "import sys; print('broke'); sys.exit(3)"))]
    results = check.run_checks(checks, tmp_path / "logs")
    assert check.exit_code(results) == 1
    lines = check.summary(results)
    assert any(line.startswith("FAIL") and "bad" in line and "exit 3" in line for line in lines)
    assert any(line.startswith("PASS") and "good" in line for line in lines)


def test_missing_program_is_not_run_and_fails(tmp_path):
    checks = [check.Check("ghost", ["no-such-program-anywhere-1234", "--version"], how_to_get="winget install Ghost")]
    results = check.run_checks(checks, tmp_path / "logs")
    assert results[0].state == "not_run"
    assert check.exit_code(results) == 1
    line = check.summary(results)[0]
    assert line.startswith("NOT RUN") and "ghost" in line and "winget install Ghost" in line


def test_checks_run_at_the_same_time(tmp_path):
    """Each fake marks its arrival, then waits until all three have arrived: that only finishes if they really run at
    once (one after another, the first would wait out its deadline and fail), so load can slow it but not fail it."""
    marks = tmp_path / "marks"
    marks.mkdir()
    body = (
        "import pathlib, sys, time\n"
        f"marks = pathlib.Path({str(marks)!r})\n"
        "(marks / sys.argv[1]).touch()\n"
        "deadline = time.monotonic() + 60\n"
        "while len(list(marks.iterdir())) < 3:\n"
        "    if time.monotonic() > deadline:\n"
        "        sys.exit(9)\n"
        "    time.sleep(0.05)\n"
    )
    checks = [check.Check(n, _fake(tmp_path, "wait", body) + [n]) for n in ("a", "b", "c")]
    results = check.run_checks(checks, tmp_path / "logs")
    assert [r.state for r in results] == ["passed", "passed", "passed"]


def test_program_found_but_not_startable_is_not_run_and_named(tmp_path):
    bogus = tmp_path / "bogus.exe"
    bogus.write_text("not a program", encoding="utf-8")
    checks = [check.Check("good", _fake(tmp_path, "good", "pass")), check.Check("broken", [str(bogus)])]
    results = check.run_checks(checks, tmp_path / "logs")
    assert [r.name for r in results] == ["good", "broken"]
    assert results[1].state == "not_run"
    assert check.exit_code(results) == 1
    assert any(line.startswith("NOT RUN") and "broken" in line and "could not start" in line
               for line in check.summary(results))


def test_stuck_check_is_stopped_and_fails(tmp_path):
    checks = [check.Check("stuck", _fake(tmp_path, "stuck", "import time; time.sleep(30)"))]
    started = time.monotonic()
    results = check.run_checks(checks, tmp_path / "logs", timeout=1)
    assert time.monotonic() - started < 15
    assert results[0].state == "failed"
    assert "stopped after" in check.summary(results)[0]


def test_no_checks_is_not_a_pass():
    assert check.exit_code([]) == 1


def test_output_goes_to_the_log_not_the_screen(tmp_path, capsys):
    checks = [check.Check("noisy", _fake(tmp_path, "noisy", "print('x' * 5000)"))]
    check.run_checks(checks, tmp_path / "logs")
    assert "x" * 100 not in capsys.readouterr().out


def test_default_checks_cover_tests_secrets_and_deps(tmp_path):
    """The secrets check scans every ref (``--log-opts=--all``); its own proof, on a throwaway repository, is
    ``test_the_full_history_scan_sees_a_secret_on_another_branch`` in test_public_repo.py."""
    for name in ("requirements-dev.txt", "requirements-build.txt"):
        (tmp_path / name).write_text("", encoding="utf-8")
    checks = check.default_checks(tmp_path, python="py.exe", workers="auto")
    by_name = {c.name: c.cmd for c in checks}
    assert set(by_name) == {"tests", "secrets", "deps", "private"}
    assert by_name["tests"][:3] == ["py.exe", "-m", "pytest"] and by_name["tests"][-2:] == ["-n", "auto"]
    assert by_name["secrets"][:2] == ["gitleaks", "git"] and "--redact" in by_name["secrets"]
    # Every ref, not only the checked-out branch: what the repository shows once it is public is every branch and tag.
    assert "--log-opts=--all" in by_name["secrets"]
    deps = by_name["deps"]
    assert deps[:3] == ["osv-scanner", "scan", "source"]
    assert deps.count("-L") == 2 and str(tmp_path / "requirements-dev.txt") in deps


VARIABLE = "TRANSCRIPT_SHELF_PRIVATE_MARKERS"


def _private(tmp_path, environ):
    (tmp_path / "requirements-dev.txt").write_text("", encoding="utf-8")
    return next(c for c in check.default_checks(tmp_path, python="py.exe", workers="auto", environ=environ)
                if c.name == "private")


def test_private_check_is_not_run_and_the_whole_run_fails_when_the_marker_list_is_missing(tmp_path):
    """Without the list the private-marker test would only skip, and a skip passes: so the check says NOT RUN, with the
    reason, and the run's exit code is 1 (a check that did not run is never a pass)."""
    unreadable = tmp_path / "no-such-list.md"
    for environ in ({}, {VARIABLE: ""}, {VARIABLE: str(unreadable)}, {VARIABLE: str(tmp_path)}):
        private = _private(tmp_path, environ)
        assert private.unmet and VARIABLE in private.unmet, environ
        results = check.run_checks([check.Check("good", _fake(tmp_path, "good", "pass")), private], tmp_path / "logs")
        assert [r.state for r in results] == ["passed", "not_run"], environ
        assert check.exit_code(results) == 1
        line = check.summary(results)[1]
        assert line.startswith("NOT RUN") and "private" in line and VARIABLE in line
        assert str(unreadable) not in line  # the reason names the variable, not a private path


def test_private_check_runs_only_the_marker_test_after_fetching_the_pull_request_heads(tmp_path):
    listing = tmp_path / "list.md"
    listing.write_text("```markers\nMU-Marker\n```\n", encoding="utf-8")
    private = _private(tmp_path, {VARIABLE: str(listing)})
    assert private.unmet == ""
    assert private.cmd[:3] == ["py.exe", "-m", "pytest"] and "-rP" in private.cmd  # the passing summary reaches its log
    assert private.cmd[-1] == "tests/test_public_repo.py::test_history_holds_no_private_marker"  # relative to the repo, where it runs
    (fetch,) = private.before
    assert fetch[:4] == ["git", "-C", str(tmp_path), "fetch"] and "origin" in fetch
    assert fetch[-1] == "+refs/pull/*/head:refs/remotes/pull/*" and check.fetch_pull_heads(tmp_path) == fetch
    # The tests check leaves that test to this one (it needs the fetch first), and no other check has a step before it.
    tests = next(c for c in check.default_checks(tmp_path, python="py.exe", workers="auto") if c.name == "tests")
    assert "--deselect" in tests.cmd and tests.cmd[tests.cmd.index("--deselect") + 1].endswith("::test_history_holds_no_private_marker")
    assert [c.name for c in check.default_checks(tmp_path, "py.exe", "auto") if c.before] == ["private"]


MARKER_TEST = "test_history_holds_no_private_marker"


def _collected(*args: str) -> list[str]:
    """The test ids pytest collects from the repo (as check.py runs it, with the repo as its working folder)."""
    done = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "-p", "no:xdist",
                           "tests/test_public_repo.py", *args], cwd=ROOT, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=300)
    assert done.returncode == 0, done.stdout + done.stderr
    return [line for line in done.stdout.splitlines() if line.startswith("tests/")]


def test_the_deselect_the_tests_check_builds_really_leaves_out_the_marker_test(tmp_path):
    """The node id must be relative to the folder pytest runs in (the repo): given as an absolute path, pytest matches nothing
    and the marker test would run in the tests check too, in a race with the private check's fetch."""
    assert check.run_checks.__defaults__[0] == ROOT  # check.py runs every check with the repo as its working folder
    everything = _collected()
    assert len(everything) > 40 and sum(MARKER_TEST in line for line in everything) == 1
    tests = next(c.cmd for c in check.default_checks(ROOT, python="py.exe", workers="auto") if c.name == "tests")
    deselect = tests[tests.index("--deselect") + 1]
    left = _collected("--deselect", deselect)
    assert len(left) == len(everything) - 1 and not any(MARKER_TEST in line for line in left)
    # The check fires: the absolute form (what this once built) leaves the marker test in.
    absolute = str(ROOT / "tests" / "test_public_repo.py") + "::" + MARKER_TEST
    assert len(_collected("--deselect", absolute)) == len(everything)
    # The private check's own run selects exactly that one test, by the same node id.
    private = next(c.cmd for c in check.default_checks(ROOT, python="py.exe", workers="auto") if c.name == "private")
    (only,) = _collected_target(private[-1])
    assert MARKER_TEST in only


def _collected_target(node_id: str) -> list[str]:
    done = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "-p", "no:xdist",
                           node_id], cwd=ROOT, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=300)
    assert done.returncode == 0, done.stdout + done.stderr
    return [line for line in done.stdout.splitlines() if line.startswith("tests/")]


def test_a_step_before_a_check_runs_first_in_the_same_log_and_a_failure_stops_it(tmp_path):
    ran = tmp_path / "ran"
    mark = _fake(tmp_path, "mark", f"import pathlib; pathlib.Path({str(ran)!r}).write_text('main ran')")
    first = _fake(tmp_path, "first", "print('step one')")
    ok = check.run_checks([check.Check("two", mark, before=(first,))], tmp_path / "logs")
    assert ok[0].state == "passed" and ran.read_text() == "main ran"
    assert "step one" in (tmp_path / "logs" / "two.log").read_text(encoding="utf-8")
    ran.unlink()
    broken = _fake(tmp_path, "broken", "import sys; print('fetch failed'); sys.exit(4)")
    bad = check.run_checks([check.Check("two", mark, before=(broken,))], tmp_path / "logs")
    assert bad[0].state == "failed" and bad[0].code == 4 and not ran.exists()  # the main command never ran
    assert "fetch failed" in (tmp_path / "logs" / "two.log").read_text(encoding="utf-8")
    assert check.exit_code(bad) == 1
    missing = check.run_checks([check.Check("two", mark, before=(["no-such-program-anywhere-1234"],))], tmp_path / "logs")
    assert missing[0].state == "not_run" and check.exit_code(missing) == 1 and not ran.exists()


def test_deps_audit_includes_the_engine_requirements_inside_the_package(tmp_path):
    """The engine's pins live in the package (src/transcript_shelf/engine), not at the repo root, so a root-only
    search would miss them."""
    engine = tmp_path / "src" / "transcript_shelf" / "engine"
    engine.mkdir(parents=True)
    (engine / "requirements-engine.txt").write_text("", encoding="utf-8")
    (engine / "requirements-engine.in").write_text("", encoding="utf-8")  # the input list is not a pin file
    (tmp_path / "requirements-dev.txt").write_text("", encoding="utf-8")
    deps = next(c.cmd for c in check.default_checks(tmp_path, python="py.exe", workers="auto") if c.name == "deps")
    assert str(engine / "requirements-engine.txt") in deps
    assert str(tmp_path / "requirements-dev.txt") in deps
    assert deps.count("-L") == 2 and not any(part.endswith(".in") for part in deps)


def test_the_real_repo_audit_covers_the_engine_requirements():
    deps = next(c.cmd for c in check.default_checks(ROOT, python="py.exe", workers="auto") if c.name == "deps")
    assert str(ROOT / "src" / "transcript_shelf" / "engine" / "requirements-engine.txt") in deps


def test_deps_audit_includes_the_deploy_tools_npm_lockfile(tmp_path):
    """Task 8 fix round: site/package-lock.json (wrangler and everything under it) was audited nowhere. OSV-Scanner reads it natively,
    so it is one more ``-L`` file; with no lockfile there is nothing to add."""
    (tmp_path / "requirements-dev.txt").write_text("", encoding="utf-8")
    plain = next(c.cmd for c in check.default_checks(tmp_path, python="py.exe", workers="auto") if c.name == "deps")
    assert plain.count("-L") == 1 and not any(part.endswith("package-lock.json") for part in plain)
    (tmp_path / "site").mkdir()
    (tmp_path / "site" / "package-lock.json").write_text("{}", encoding="utf-8")
    with_lock = next(c.cmd for c in check.default_checks(tmp_path, python="py.exe", workers="auto") if c.name == "deps")
    assert with_lock.count("-L") == 2 and str(tmp_path / "site" / "package-lock.json") in with_lock
    real = next(c.cmd for c in check.default_checks(ROOT, python="py.exe", workers="auto") if c.name == "deps")
    assert str(ROOT / "site" / "package-lock.json") in real


def test_serial_runs_tests_without_workers(tmp_path):
    (tmp_path / "requirements-dev.txt").write_text("", encoding="utf-8")
    checks = check.default_checks(tmp_path, python="py.exe", workers=None)
    tests = next(c.cmd for c in checks if c.name == "tests")
    assert "-n" not in tests and "-p" in tests and "no:xdist" in tests


def test_main_returns_the_exit_code(tmp_path, monkeypatch):
    monkeypatch.setattr(check, "default_checks",
                        lambda root, python, workers: [check.Check("bad", _fake(tmp_path, "m", "raise SystemExit(1)"))])
    assert check.main(["--logs", str(tmp_path / "logs")]) == 1


@pytest.mark.parametrize("workers, expected", [(None, "auto"), ("8", "8")])
def test_workers_option(tmp_path, monkeypatch, workers, expected):
    seen = {}

    def fake_defaults(root, python, workers):
        seen["workers"] = workers
        return []

    monkeypatch.setattr(check, "default_checks", fake_defaults)
    argv = ["--logs", str(tmp_path / "logs")] + (["--workers", workers] if workers else [])
    assert check.main(argv) == 1  # no checks given: never a pass
    assert seen["workers"] == expected


def test_serial_option_turns_workers_off(tmp_path, monkeypatch):
    seen = {}

    def fake_defaults(root, python, workers):
        seen["workers"] = workers
        return []

    monkeypatch.setattr(check, "default_checks", fake_defaults)
    check.main(["--logs", str(tmp_path / "logs"), "--serial"])
    assert seen["workers"] is None
