import gc
import os
import secrets
import string
import sys
import time
import uuid

# No screen is needed (or wanted) to test the window: Qt draws into memory. Set before any Qt import, and left to
# an environment that sets it already (CI does).
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

import fake_credential  # noqa: E402
import qt_teardown  # noqa: E402
from ci_runner import on_ci_runner  # noqa: E402
from repo_original import RepoCopies  # noqa: E402
from transcript_shelf.line import MemoryLine  # noqa: E402

# Before any test: the real credential backend is covered for the whole life of this process, so only the active real_store
# test's own name can ever reach Windows' store (see fake_credential.BackendGuard).
GUARD = fake_credential.install_guard()


@pytest.fixture(autouse=True)
def credential_target(request, monkeypatch):
    """No test ever touches the real laptop key. Every test gets its own Credential Manager target, so a test that
    stores a key stores it under a name nothing else reads, and the entry is removed when the test ends (also by a
    test that failed half-way). A parallel worker has other names, so runs never meet.

    Windows' own store is not used by most tests: it was seen to roll an entry back or lose it a moment after a write that
    had read back correctly, when several test processes used it at once. A test gets ``fake_credential.MemoryStore``
    behind the same functions, unless it is marked ``real_store``: then it uses Windows' own store, and holds the
    cross-process lock for the whole test, so no two of them are in it together."""
    from fake_github import drain

    from transcript_shelf import background, credential

    lock = None
    name = f"transcript-shelf/test-{uuid.uuid4().hex}"
    if request.node.get_closest_marker("real_store") is not None:
        lock = fake_credential.RealStoreLock()
        lock.acquire()
        GUARD.allowed = name  # the one name the guard lets through to Windows, for this test only
    else:
        store = fake_credential.MemoryStore()
        monkeypatch.setattr(credential, "_write", store.write)
        monkeypatch.setattr(credential, "_read", store.read)
        monkeypatch.setattr(credential, "_delete", store.delete)
    monkeypatch.setattr(credential, "target", lambda: name)
    made: list[background.Background] = []
    real_init = background.Background.__init__

    def recording_init(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        made.append(self)

    monkeypatch.setattr(background.Background, "__init__", recording_init)
    yield name
    try:
        assert credential.target() == name != credential.PRODUCTION_TARGET
        # A job a failed test left held up (a key check waiting on a fake GitHub) must not finish later and write its key
        # under whatever name is current then: every fake is let go and every background thread of this test is ended and
        # waited for, before this test's entry is removed.
        stuck = drain(made)
        # Windows' store was seen to keep an entry after a delete when several programs were using it, and an entry left
        # behind is clutter in the person's own Credential Manager: so the delete is repeated until the entry is gone.
        for _ in range(20):
            credential.delete()
            try:
                if not credential.exists():
                    break
            except credential.CredentialError:
                break  # a test that broke the reader on purpose: the entry cannot be looked at, the delete was asked
            time.sleep(0.05)
        else:
            pytest.fail(f"the test's Credential Manager entry {name} could not be removed")
        if stuck:
            # A credential job that cannot be ended is a fault of the worker, not of one test: the guard stays shut, and
            # the worker stops before another test can run beside it.
            GUARD.allowed = None
            pytest.exit(f"a background thread of {request.node.nodeid} did not end: {stuck}", returncode=3)
        refused, GUARD.refused[:] = list(GUARD.refused), []
        assert not refused, f"the real credential store was reached by something that is not this test: {refused}"
    finally:
        GUARD.allowed = None
        if lock is not None:
            lock.release()


@pytest.fixture(autouse=True)
def no_real_obsidian_list(tmp_path, monkeypatch):
    """No test reads the person's own Obsidian vault list (``%APPDATA%\\obsidian\\obsidian.json``): APPDATA is an empty
    folder of the test's own, so Open in Obsidian finds no list unless the test writes one."""
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata-none"))


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(item):
    """Around pytest-qt's own teardown (its wrapper is trylast, so this one is outside it), for a test that uses Qt, on
    the main thread: what is caught in reference cycles is freed before pytest-qt's first event pump (where a worker once
    died, with the collector running inside it); after everything, fixtures included, what is left for deletion is
    deleted and the cycles are freed again. Deletions wait until then, so no widget pytest-qt is about to close is gone
    first. See ``qt_teardown.finish_qt_objects``."""
    uses_qt = qt_teardown.uses_qt(item)
    if uses_qt:
        gc.collect()
    try:
        return (yield)
    finally:
        if uses_qt:
            qt_teardown.finish_qt_objects()


@pytest.fixture
def canary():
    """A key-shaped value made fresh for each test (never written as a literal), to prove where a key can and cannot
    be found afterwards."""
    return "ghp_" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(36))


@pytest.fixture(autouse=True)
def keep_own_path(monkeypatch):
    """The start checks add the saved search path's new places to ``PATH`` (``search_path.refresh``). A test that reaches the
    real refresh must not leave that in the test run: ``PATH`` is put back after every test (``monkeypatch`` records it)."""
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))


@pytest.fixture(autouse=True)
def keep_own_exe_search(monkeypatch):
    """Every entry point (``cli.main``, ``app.main_window``, the engine helper) switches Windows' search of the current
    folder for programs off for the whole process with ``NoDefaultCurrentDirectoryInExePath`` (``proc.harden_environment``).
    A test that reaches one must not leave that in the test run: the variable is put back (or taken away again) after every
    test. Set and then deleted, so ``monkeypatch`` records what it was, absent or not."""
    name = "NoDefaultCurrentDirectoryInExePath"
    monkeypatch.setenv(name, "1")
    monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def no_job_object(monkeypatch):
    """``app.main`` puts its own process in a kill-on-close job object. Tests that call it must not do
    that to pytest itself, so the call is replaced here; the real one is tested through a helper
    process (tests/helpers/spawn_child.py), and a test of ``main`` puts a recorder in its place."""
    monkeypatch.setattr("transcript_shelf.app.contain_self", lambda: None)


@pytest.fixture(autouse=True)
def no_app_mutex(monkeypatch):
    """``app.main_window`` and a running ``tshelf run`` hold the named mutex the installer looks for. A test run must
    not hold it (it would stop an install while the tests run); the real ones are tested in test_packaging.py and
    test_cli.py, under a made-up name."""
    monkeypatch.setattr("transcript_shelf.app.hold_mutex", lambda: None)
    monkeypatch.setattr("transcript_shelf.cli._hold_mutex", lambda: None)


from transcript_shelf import proc as _proc  # noqa: E402
from transcript_shelf import recycle as _recycle  # noqa: E402

REAL_SHELL_CALL = _recycle._shell_call  # the real one, for the one test that reaches it with the step after it replaced

REAL_OPEN_SETTINGS_FILE = _proc.open_settings_file  # the real one, for the test that checks it with a recorder in place


@pytest.fixture(autouse=True)
def no_real_notepad(monkeypatch):
    """``proc.open_settings_file`` starts Windows' Notepad on the person's screen. No test may: the window takes it at
    start, so a stand-in that fails the test is put in its place; a test that needs it replaces it again."""

    def refuse(path):
        pytest.fail(f"a test reached the real Notepad opener for {path}")

    monkeypatch.setattr(_proc, "open_settings_file", refuse)


@pytest.fixture(autouse=True)
def no_motion(monkeypatch):
    """The setup screen reads Windows' "Animation effects" setting (``motion.reduced``) each time it is shown. No test may depend
    on the machine it runs on, so every test sees animation effects off, and nothing moves; a test of motion turns it back on
    with ``monkeypatch.setattr(motion, "reduced", lambda: False)`` (and test_motion.py holds the real function)."""
    from transcript_shelf import motion

    monkeypatch.setattr(motion, "reduced", lambda: True)


REAL_OPEN_WINDOWS_SECURITY = _proc.open_windows_security  # the real one, checked with ``start_outside`` recorded


@pytest.fixture(autouse=True)
def no_real_windows_security(monkeypatch):
    """``proc.open_windows_security`` opens Windows Security on the person's screen. No test may: the window takes it at
    start, so a stand-in that fails the test is put in its place; a test that needs it replaces it again."""

    def refuse():
        pytest.fail("a test reached the real Windows Security opener")

    monkeypatch.setattr(_proc, "open_windows_security", refuse)


def _on_ci_runner() -> bool:
    return on_ci_runner(dict(os.environ), sys.platform)


def collect_windows_runner_tests(items, env: dict[str, str], platform: str) -> None:
    """A test marked ``windows_runner`` reaches the real Recycle Bin call, so it runs only on CI's hosted Windows runner and
    is skipped everywhere else (on a laptop it is the guard below, not luck, that keeps the real Recycle Bin out of a run).

    On GitHub Actions on Windows a runner that is not recognised (``RUNNER_ENVIRONMENT`` missing, empty, renamed or new) must
    not turn the proof into a skip that nobody sees among the other skips: the run stops instead. Only a runner that says it is
    self-hosted (somebody's own PC) is skipped, as a laptop is."""
    marked = [item for item in items if item.get_closest_marker("windows_runner") is not None]
    if on_ci_runner(env, platform):
        return
    if (marked and platform == "win32" and env.get("GITHUB_ACTIONS") == "true"
            and env.get("RUNNER_ENVIRONMENT") != "self-hosted"):
        raise pytest.UsageError(
            f"{len(marked)} test(s) marked windows_runner would be skipped on GitHub Actions because RUNNER_ENVIRONMENT is "
            f"{env.get('RUNNER_ENVIRONMENT')!r}, not 'github-hosted': the real Recycle Bin call would go unproved. "
            "Fix tests/ci_runner.py for this runner.")
    skip = pytest.mark.skip(reason="reaches the real Recycle Bin: runs only on CI's hosted Windows runner")
    for item in marked:
        item.add_marker(skip)


def pytest_collection_modifyitems(config, items):
    collect_windows_runner_tests(items, dict(os.environ), sys.platform)


WHOLE_RUN = 3000  # selected tests: more than any one file or hand-picked few, and well under the whole suite


def refuse_a_slow_whole_run(config, selected: int) -> None:
    """The whole suite in one process takes several times as long as on every core, and a plain ``pytest`` runs it that way
    without a word. So it stops and names the two ways to ask: ``-n auto``, or ``-n 0`` for one process on purpose. Without
    xdist (``-p no:xdist``) there is no choice to make, and a listing runs no test."""
    option = config.option
    lists_only = option.collectonly or option.showfixtures or option.show_fixtures_per_test or option.setupplan
    if (selected < WHOLE_RUN or lists_only or hasattr(config, "workerinput")
            or not config.pluginmanager.hasplugin("xdist")):
        return
    if option.numprocesses is None and option.dist == "no":
        raise pytest.UsageError(
            f"{selected} tests in one process would take a very long time. Add -n auto to use every core, or -n 0 if "
            "one process is what you want.")


def pytest_collection_finish(session):
    """After ``-k``, ``-m`` and ``--deselect`` have taken their tests out, so the count is of what would run."""
    refuse_a_slow_whole_run(session.config, len(session.items))


@pytest.fixture(scope="session")
def repo_copy(tmp_path_factory):
    """``repo_copy(path)`` puts a temp git repo with one commit at ``path`` (see ``repo_original.RepoCopies``)."""
    return RepoCopies(lambda: tmp_path_factory.mktemp("repo-original"))


@pytest.fixture(autouse=True)
def no_real_recycle_bin(request, monkeypatch):
    """``recycle._shell_call`` is the one call that moves a file to the Windows Recycle Bin. No test may reach it: it is looked up
    at call time, so replacing the module's name here is what every caller gets, however it imported the function, and a stand-in
    that fails the test is put in its place. Only a test marked ``windows_runner``, on CI's hosted runner (a machine thrown away
    after the job), keeps the real one; a test that needs a Recycle Bin answer replaces it again with its own."""
    from transcript_shelf import recycle

    if request.node.get_closest_marker("windows_runner") is not None and _on_ci_runner():
        return

    def refuse(path, flags):
        pytest.fail(f"a test reached the real Recycle Bin call for {path}")

    monkeypatch.setattr(recycle, "_shell_call", refuse)


@pytest.fixture(params=["memory", "store"])
def line(request, tmp_path):
    """The same line protocol tests run against the in-memory line and the one on disk."""
    if request.param == "memory":
        yield MemoryLine()
        return
    from transcript_shelf.linestore import LineStore

    store = LineStore(tmp_path / "line.db")
    yield store
    store.close()
