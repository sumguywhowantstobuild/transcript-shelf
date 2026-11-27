"""One copy at a time: the server the first copy listens on, and the second copy's ask to show it (``instance.py``).

A client that blocks while the server's event loop is the test itself would deadlock, so every client here is a helper
process (``tests/helpers/pipe_client.py`` for raw bytes, ``tests/helpers/ask_show.py`` for the real ask)."""

import ast
import inspect
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from study_transcriber import instance
from study_transcriber.instance import InstanceServer, ask_first_to_show, server_name

HELPERS = Path(__file__).parent / "helpers"
PIPE_CLIENT = HELPERS / "pipe_client.py"
ASK_SHOW = HELPERS / "ask_show.py"


@pytest.fixture
def name():
    return f"study-transcriber-test-{uuid.uuid4().hex}"


@pytest.fixture
def shown():
    return []


@pytest.fixture
def refreshed():
    return []


@pytest.fixture
def server(qtbot, name, shown, refreshed):
    found = InstanceServer(name, lambda: shown.append(1), on_refresh=lambda: refreshed.append(1))
    assert found.listen() is True
    yield found
    found.close()


def start_helper(*args) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, *map(str, args)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)


def finish(qtbot, helper: subprocess.Popen, seconds: float = 20) -> tuple[int, str]:
    """Wait for the helper while the test's event loop keeps serving it; returns its exit code and output."""
    try:
        qtbot.waitUntil(lambda: helper.poll() is not None, timeout=int(seconds * 1000))
        out = helper.stdout.read()
        assert helper.returncode in (0, 3), helper.stderr.read()
        return helper.returncode, out.strip()
    finally:
        helper.kill()
        helper.wait()
        helper.stdout.close()
        helper.stderr.close()


def send(qtbot, name: str, payload: bytes, hold: float = 0.0) -> bytes:
    """What the server answered to ``payload`` on a fresh connection (b"" when it closed without answering)."""
    code, out = finish(qtbot, start_helper(PIPE_CLIENT, name, payload.hex(), hold))
    assert code == 0
    return ast.literal_eval(out)


# -- the name ------------------------------------------------------------------------------------


def test_the_name_carries_the_users_sid():
    result = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=30)
    sid = result.stdout.strip().strip('"').split('","')[1]
    assert sid.startswith("S-1-5-") and server_name() == f"study-transcriber-{sid}"


# -- the server ----------------------------------------------------------------------------------


def test_show_brings_the_window_forward_and_gets_ok(qtbot, server, name, shown):
    assert send(qtbot, name, b"show\n") == b"ok\n"
    assert shown == [1]


@pytest.mark.parametrize("hold", [0.3, 1.5])
def test_a_second_copy_that_reads_late_still_gets_ok(qtbot, server, name, shown, hold):
    # Windows throws away what the client has not read when the server closes its end, so the server must leave the
    # pipe open after "ok" until the client goes (seen on GitHub's busy runner: shown, yet the ask said False).
    assert send(qtbot, name, b"show\n", hold=hold) == b"ok\n"
    assert shown == [1]


def test_after_ok_a_client_that_stays_is_let_go_after_the_hold(qtbot, server, name, shown, monkeypatch):
    monkeypatch.setattr(instance, "_REPLY_HOLD_MS", 600)
    code, out = finish(qtbot, start_helper(PIPE_CLIENT, name, b"show\n".hex(), 0, "stay"))
    reply, closed, seconds = ast.literal_eval(out)
    assert code == 0 and reply == b"ok\n" and shown == [1]
    # The pipe stayed open after "ok" (not closed at once, as before) and the server let go of it by itself.
    assert closed == b"" and 0.4 <= seconds < 5


def test_after_ok_a_client_that_sends_more_is_let_go_at_once(qtbot, server, name, shown, monkeypatch):
    monkeypatch.setattr(instance, "_REPLY_HOLD_MS", 4000)
    code, out = finish(qtbot, start_helper(PIPE_CLIENT, name, b"show\n".hex(), 0, "more"))
    reply, closed, seconds = ast.literal_eval(out)
    assert code == 0 and reply == b"ok\n" and shown == [1]
    assert closed == b"" and seconds < 3  # well before the hold: bytes after "ok" end the connection


def test_the_reply_hold_outlasts_the_asks_default_wait():
    default = inspect.signature(instance.ask_first_to_show).parameters["timeout"].default
    assert instance._REPLY_HOLD_MS >= default * 1000 * 1.5


def test_the_reply_hold_outlasts_the_refresh_asks_default_wait_too():
    default = inspect.signature(instance.ask_first_to_refresh).parameters["timeout"].default
    assert instance._REPLY_HOLD_MS >= default * 1000 * 1.5


def test_show_without_a_newline_is_accepted_too(qtbot, server, name, shown):
    assert send(qtbot, name, b"show", hold=0.4) == b"ok\n"
    assert shown == [1]


@pytest.mark.parametrize("payload", [
    b"SHOW\n", b"Show\n", b"show\r\n", b"show \n", b" show\n", b"show\n\n", b"showshow\n",
    b"show\nshow\n", b"sho", b"shows\n", b"\n", b"show\x00", b"x" * 100, b"show\n" + b"x" * 100, b"\xff\xfe",
    b"quit\n", b"sh\nw",
    # near-misses of the second word, each as wrong as the ones above are for the first
    b"REFRESH\n", b"Refresh\n", b"refresh\r\n", b"refresh \n", b" refresh\n", b"refresh\n\n", b"refreshrefresh\n",
    b"refresh\nrefresh\n", b"refres", b"refreshes\n", b"showrefresh\n", b"refreshshow\n", b"refresh\x00",
    b"refresh\n" + b"x" * 100, b"re\nfresh", b"refresh" + b" " * 70 + b"\n",
])
def test_anything_else_gets_no_reply_and_no_call(qtbot, server, name, shown, refreshed, payload):
    assert send(qtbot, name, payload) == b""
    assert shown == [] and refreshed == []


def test_unknown_instance_message_ignored(qtbot, server, name, shown, refreshed):
    # The words are "show" and "refresh"; anything else is ignored like any stranger's bytes.
    assert send(qtbot, name, b"anything at all\n") == b"" and send(qtbot, name, b"refreshh\n") == b""
    assert shown == [] and refreshed == []
    assert send(qtbot, name, b"show\n") == b"ok\n" and shown == [1]  # and the server still serves the real word
    assert send(qtbot, name, b"refresh\n") == b"ok\n" and refreshed == [1]


# -- the second word: refresh --------------------------------------------------------------------


def test_refresh_is_answered_ok_and_refreshes_without_showing(qtbot, server, name, shown, refreshed):
    assert send(qtbot, name, b"refresh\n") == b"ok\n"
    assert refreshed == [1] and shown == []  # the window draws; it does not come to the front


def test_refresh_without_a_newline_is_accepted_too(qtbot, server, name, shown, refreshed):
    assert send(qtbot, name, b"refresh", hold=0.4) == b"ok\n"
    assert refreshed == [1] and shown == []


def test_a_second_copy_that_reads_a_refresh_answer_late_still_gets_ok(qtbot, server, name, refreshed):
    assert send(qtbot, name, b"refresh\n", hold=1.0) == b"ok\n"
    assert refreshed == [1]


def test_each_refresh_calls_once_even_when_the_window_callback_raises(qtbot, name):
    calls = []

    def boom():
        calls.append(1)
        raise RuntimeError("window gone")

    found = InstanceServer(name, lambda: None, on_refresh=boom)
    assert found.listen() is True
    try:
        assert send(qtbot, name, b"refresh\n") in (b"ok\n", b"")
        assert send(qtbot, name, b"refresh\n") in (b"ok\n", b"")
        assert calls == [1, 1]
    finally:
        found.close()


def test_a_server_with_no_refresh_callback_treats_refresh_as_a_stranger_word(qtbot, name, shown):
    found = InstanceServer(name, lambda: shown.append(1))
    assert found.listen() is True
    try:
        assert send(qtbot, name, b"refresh\n") == b"" and shown == []
        assert send(qtbot, name, b"show\n") == b"ok\n" and shown == [1]
    finally:
        found.close()


def test_a_message_over_the_limit_is_dropped_even_if_it_starts_with_show(qtbot, server, name, shown):
    assert instance.MAX_MESSAGE == 64
    assert send(qtbot, name, b"show" + b" " * 70 + b"\n") == b""
    assert shown == []


def test_a_client_that_says_nothing_is_dropped_after_a_second(qtbot, server, name, shown):
    started = time.monotonic()
    assert send(qtbot, name, b"", hold=0) == b""  # connects, writes nothing, then waits for the server to let go
    assert 0.8 <= time.monotonic() - started < 6
    assert shown == []


def test_a_client_that_closes_at_once_is_ignored(qtbot, server, name, shown):
    socket = QLocalSocket()
    socket.connectToServer(name)
    assert socket.waitForConnected(3000)
    socket.disconnectFromServer()
    qtbot.wait(300)
    assert shown == []


def test_the_server_keeps_answering_after_bad_clients(qtbot, server, name, shown):
    assert send(qtbot, name, b"x" * 100) == b""
    assert send(qtbot, name, b"show\n") == b"ok\n"
    assert send(qtbot, name, b"show\n") == b"ok\n"
    assert shown == [1, 1]


def test_each_show_calls_once_even_when_the_window_callback_raises(qtbot, name):
    calls = []

    def boom():
        calls.append(1)
        raise RuntimeError("window gone")

    found = InstanceServer(name, boom)
    assert found.listen() is True
    try:
        assert send(qtbot, name, b"show\n") in (b"ok\n", b"")
        assert send(qtbot, name, b"show\n") in (b"ok\n", b"")
        assert calls == [1, 1]
    finally:
        found.close()


def test_the_pipe_is_for_the_current_user_only(server):
    assert server._server.socketOptions() & QLocalServer.SocketOption.UserAccessOption


def test_after_close_nobody_answers(qtbot, name, shown):
    found = InstanceServer(name, lambda: shown.append(1))
    assert found.listen() is True
    found.close()
    started = time.monotonic()
    code, out = finish(qtbot, start_helper(ASK_SHOW, name, 0.6))
    assert code == 0 and out.startswith("False") and shown == []
    assert time.monotonic() - started < 10


# -- the second copy's ask -----------------------------------------------------------------------


def test_the_ask_gets_ok_from_the_first_copy_and_the_window_is_shown_once(qtbot, server, name, shown):
    code, out = finish(qtbot, start_helper(ASK_SHOW, name, 3.0))
    assert code == 0 and out.split()[0] == "True", out  # the answer and its seconds: a timeout or a wrong reply
    assert shown == [1]


def test_the_ask_says_false_within_its_time_when_nothing_listens(qtbot, name):
    code, out = finish(qtbot, start_helper(ASK_SHOW, name, 0.8))
    answer, seconds = out.split()
    assert answer == "False" and 0.7 <= float(seconds) < 3


def test_the_ask_retries_until_the_first_copy_listens(qtbot, name, shown):
    helper = start_helper(ASK_SHOW, name, 6.0)  # starts asking before anything listens
    qtbot.wait(700)
    found = InstanceServer(name, lambda: shown.append(1))
    assert found.listen() is True
    try:
        code, out = finish(qtbot, helper)
        assert code == 0 and out.split()[0] == "True" and shown == [1], (out, shown)
    finally:
        found.close()


def listening_fake(qtbot, name, reply: bytes | None):
    """A first copy that is not ours: accepts, and answers ``reply`` (or says nothing when None)."""
    fake = QLocalServer()
    assert fake.listen(name)
    kept = []

    def accepted():
        socket = fake.nextPendingConnection()
        kept.append(socket)
        if reply is not None:
            socket.readyRead.connect(lambda: (socket.write(reply), socket.flush()))

    fake.newConnection.connect(accepted)
    return fake, kept


@pytest.mark.parametrize("reply", [b"nope\n", b"ok", b"OK\n", b"ok\nok\n", b"okay\n", b"\n"])
def test_the_ask_is_true_only_for_exactly_ok(qtbot, name, reply):
    fake, kept = listening_fake(qtbot, name, reply)
    try:
        code, out = finish(qtbot, start_helper(ASK_SHOW, name, 1.0))
        assert code == 0 and out.split()[0] == "False"
    finally:
        fake.close()


def test_the_ask_gives_up_at_its_time_when_the_first_copy_never_answers(qtbot, name):
    fake, kept = listening_fake(qtbot, name, None)
    try:
        code, out = finish(qtbot, start_helper(ASK_SHOW, name, 1.0))
        answer, seconds = out.split()
        assert answer == "False" and 0.9 <= float(seconds) < 4
        assert kept  # it did connect: what failed was the answer
    finally:
        fake.close()


def test_the_ask_allows_any_process_to_take_the_foreground_once(qapp, name, monkeypatch):
    calls = []
    monkeypatch.setattr(instance, "_allow_foreground", lambda: calls.append(1))
    assert ask_first_to_show(name, 0.5) is False
    assert calls == [1]


def test_the_ask_allows_the_foreground_before_it_connects(qtbot, name, monkeypatch):
    class Stop(Exception):
        pass

    def allow():
        raise Stop

    fake = QLocalServer()
    assert fake.listen(name)
    monkeypatch.setattr(instance, "_allow_foreground", allow)
    try:
        with pytest.raises(Stop):
            ask_first_to_show(name, 0.5)
        qtbot.wait(200)
        assert fake.hasPendingConnections() is False  # nothing had connected when the call stopped
    finally:
        fake.close()


ASK_REFRESH = HELPERS / "ask_refresh.py"


def test_the_refresh_ask_gets_ok_and_the_window_draws_once_without_coming_forward(qtbot, server, name, shown, refreshed):
    code, out = finish(qtbot, start_helper(ASK_REFRESH, name, 3.0))
    assert code == 0 and out.split()[0] == "True", out
    assert refreshed == [1] and shown == []


def test_the_refresh_ask_says_false_at_once_when_no_window_listens(qtbot, name):
    code, out = finish(qtbot, start_helper(ASK_REFRESH, name, 3.0))
    answer, seconds = out.split()
    assert answer == "False" and float(seconds) < 1.5  # no retry: a closed window is the normal case, not worth a wait


def test_the_refresh_ask_does_not_retry_until_the_first_copy_listens(qtbot, name, refreshed):
    helper = start_helper(ASK_REFRESH, name, 3.0)  # asks before anything listens: the answer is False, not a wait
    code, out = finish(qtbot, helper)
    assert code == 0 and out.split()[0] == "False" and refreshed == []


@pytest.mark.parametrize("reply", [b"nope\n", b"ok", b"OK\n", b"ok\nok\n", b"okay\n", b"\n"])
def test_the_refresh_ask_is_true_only_for_exactly_ok(qtbot, name, reply):
    fake, kept = listening_fake(qtbot, name, reply)
    try:
        code, out = finish(qtbot, start_helper(ASK_REFRESH, name, 1.0))
        assert code == 0 and out.split()[0] == "False"
    finally:
        fake.close()


def test_the_refresh_ask_gives_up_at_its_time_when_the_first_copy_never_answers(qtbot, name):
    fake, kept = listening_fake(qtbot, name, None)
    try:
        code, out = finish(qtbot, start_helper(ASK_REFRESH, name, 1.0))
        answer, seconds = out.split()
        assert answer == "False" and 0.9 <= float(seconds) < 4 and kept
    finally:
        fake.close()


def test_the_refresh_ask_never_allows_the_foreground(qapp, name, monkeypatch):
    calls = []
    monkeypatch.setattr(instance, "_allow_foreground", lambda: calls.append(1))
    assert instance.ask_first_to_refresh(name, 0.3) is False
    assert calls == []


def test_the_real_foreground_call_runs():
    instance._allow_foreground()  # no error, whatever the answer
