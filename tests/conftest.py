import gc
import os
import secrets
import string
import time
import uuid

# No screen is needed (or wanted) to test the window: Qt draws into memory. Set before any Qt import, and left to
# an environment that sets it already (CI does).
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

import fake_credential  # noqa: E402
import qt_teardown  # noqa: E402
from study_transcriber.line import MemoryLine  # noqa: E402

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

    from study_transcriber import background, credential

    lock = None
    name = f"study-transcriber/test-{uuid.uuid4().hex}"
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
def no_job_object(monkeypatch):
    """``app.main`` puts its own process in a kill-on-close job object. Tests that call it must not do
    that to pytest itself, so the call is replaced here; the real one is tested through a helper
    process (tests/helpers/spawn_child.py), and a test of ``main`` puts a recorder in its place."""
    monkeypatch.setattr("study_transcriber.app.contain_self", lambda: None)


@pytest.fixture(autouse=True)
def no_app_mutex(monkeypatch):
    """``app.main_window`` and a running ``transcriber run`` hold the named mutex the installer looks for. A test run must
    not hold it (it would stop an install while the tests run); the real ones are tested in test_packaging.py and
    test_cli.py, under a made-up name."""
    monkeypatch.setattr("study_transcriber.app.hold_mutex", lambda: None)
    monkeypatch.setattr("study_transcriber.cli._hold_mutex", lambda: None)


from study_transcriber import proc as _proc  # noqa: E402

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
    from study_transcriber import motion

    monkeypatch.setattr(motion, "reduced", lambda: True)


REAL_OPEN_WINDOWS_SECURITY = _proc.open_windows_security  # the real one, checked with ``start_outside`` recorded


@pytest.fixture(autouse=True)
def no_real_windows_security(monkeypatch):
    """``proc.open_windows_security`` opens Windows Security on the person's screen. No test may: the window takes it at
    start, so a stand-in that fails the test is put in its place; a test that needs it replaces it again."""

    def refuse():
        pytest.fail("a test reached the real Windows Security opener")

    monkeypatch.setattr(_proc, "open_windows_security", refuse)


@pytest.fixture(params=["memory", "store"])
def line(request, tmp_path):
    """The same line protocol tests run against the in-memory line and the one on disk."""
    if request.param == "memory":
        yield MemoryLine()
        return
    from study_transcriber.linestore import LineStore

    store = LineStore(tmp_path / "line.db")
    yield store
    store.close()
