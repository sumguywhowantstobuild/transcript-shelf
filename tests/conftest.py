import os
import secrets
import string
import time
import uuid

# No screen is needed (or wanted) to test the window: Qt draws into memory. Set before any Qt import, and left to
# an environment that sets it already (CI does).
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from study_transcriber.line import MemoryLine  # noqa: E402


@pytest.fixture(autouse=True)
def credential_target(monkeypatch):
    """No test ever touches the real laptop key. Every test gets its own Credential Manager target, so a test that
    stores a key stores it under a name nothing else reads, and the entry is removed when the test ends (also by a
    test that failed half-way). A parallel worker has other names, so runs never meet."""
    from fake_github import drain

    from study_transcriber import background, credential

    name = f"study-transcriber/test-{uuid.uuid4().hex}"
    monkeypatch.setattr(credential, "target", lambda: name)
    made: list[background.Background] = []
    real_init = background.Background.__init__

    def recording_init(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        made.append(self)

    monkeypatch.setattr(background.Background, "__init__", recording_init)
    yield name
    assert credential.target() == name != credential.PRODUCTION_TARGET
    # A job a failed test left held up (a key check waiting on a fake GitHub) must not finish later and write its key
    # under whatever name is current then: every fake is let go and every background thread of this test is ended and
    # waited for, before this test's entry is removed.
    stuck = drain(made)
    # Windows' store was seen to keep an entry after a delete when several programs were using it, and an entry left behind
    # is clutter in the person's own Credential Manager: so the delete is repeated until the entry is really gone.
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
    assert not stuck, stuck


@pytest.fixture
def canary():
    """A key-shaped value made fresh for each test (never written as a literal), to prove where a key can and cannot
    be found afterwards."""
    return "ghp_" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(36))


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
