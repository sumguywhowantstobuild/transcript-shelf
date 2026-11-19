import os

# No screen is needed (or wanted) to test the window: Qt draws into memory. Set before any Qt import, and left to
# an environment that sets it already (CI does).
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from study_transcriber.line import MemoryLine  # noqa: E402


@pytest.fixture(autouse=True)
def no_job_object(monkeypatch):
    """``app.main`` puts its own process in a kill-on-close job object. Tests that call it must not do
    that to pytest itself, so the call is replaced here; the real one is tested through a helper
    process (tests/helpers/spawn_child.py), and a test of ``main`` puts a recorder in its place."""
    monkeypatch.setattr("study_transcriber.app.contain_self", lambda: None)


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
