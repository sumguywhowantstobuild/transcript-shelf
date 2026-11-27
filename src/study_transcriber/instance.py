"""One copy at a time, and a second launch brings the first to the front.

The first copy listens on a local pipe named from the user's SID (``server_name``), so another account's copy is never
reached and the pipe is for this user only. A second launch (``ask_first_to_show``) connects, says ``show`` and waits
for ``ok``. The command (``transcriber add``) says ``refresh`` the same way (``ask_first_to_refresh``), so a window that
is open draws the line it has just been given links in. The server accepts only those two exact words: anything else,
anything long, or silence is disconnected with no reply and no call, so a stranger's bytes on the pipe can do nothing.
"""

import ctypes
import time
from collections.abc import Callable
from ctypes import wintypes

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

WORD_SHOW = "show"  # bring the window to the front
WORD_REFRESH = "refresh"  # draw the line again now (the command has added links)
MAX_MESSAGE = 64  # bytes read from a client before it is dropped
_WAIT_MS = 1000  # how long a client has to send its word
# After "ok" the pipe stays open until the client goes: Windows throws away what the client has not read when the
# server closes its end. This is only the failsafe for a client that never goes; it outlasts the ask's default wait
# (``ask_first_to_show``'s 3 s), the only wait the tool uses.
_REPLY_HOLD_MS = 5000
_SETTLE_MS = 150  # a bare "show" (no newline) is believed once nothing more has come for this long
_ASFW_ANY = 0xFFFFFFFF  # AllowSetForegroundWindow: any process may take the foreground
_TOKEN_QUERY = 0x0008
_TOKEN_USER = 1
_RETRY_SECONDS = 0.1


def server_name() -> str:
    """``study-transcriber-`` and the current user's SID (``S-1-5-21-...``)."""
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                             ctypes.POINTER(wintypes.DWORD)]
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = wintypes.DWORD()
        advapi32.GetTokenInformation(token, _TOKEN_USER, None, 0, ctypes.byref(size))  # asks how big
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(token, _TOKEN_USER, buffer, size, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        sid_pointer = ctypes.c_void_p.from_buffer(buffer).value  # TOKEN_USER starts with the pointer to the SID
        text = ctypes.c_void_p()
        if not advapi32.ConvertSidToStringSidW(sid_pointer, ctypes.byref(text)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return "study-transcriber-" + ctypes.wstring_at(text.value)
        finally:
            kernel32.LocalFree(text)
    finally:
        kernel32.CloseHandle(token)


class _Client(QObject):
    """One connection to the server: reads what it sends and answers only the exact word."""

    closed = Signal(object)

    def __init__(self, socket: QLocalSocket, words: dict[str, Callable[[], None]], parent: QObject) -> None:
        super().__init__(parent)
        self._socket = socket
        socket.setParent(self)
        self._words = {word.encode(): call for word, call in words.items()}  # the words it answers, and what each calls
        self._buffer = b""
        self._finished = False
        self._replied = False
        socket.setReadBufferSize(MAX_MESSAGE + 1)  # memory stays bounded however much a client sends
        self._wait = QTimer(self)
        self._wait.setSingleShot(True)
        self._wait.timeout.connect(self._drop)
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.timeout.connect(self._answer)
        socket.readyRead.connect(self._read)
        socket.disconnected.connect(self._gone)

    def start(self) -> None:
        """Begin the wait for the client's word (after the server is listening to ``closed``)."""
        self._wait.start(_WAIT_MS)
        if self._socket.bytesAvailable():
            self._read()

    def _read(self) -> None:
        if self._finished:
            if self._replied:  # after "ok" a client only closes; anything it sends ends the connection
                self._drop()
            return
        self._settle.stop()
        self._buffer += bytes(self._socket.read(MAX_MESSAGE + 1))
        if len(self._buffer) > MAX_MESSAGE:
            self._drop()
        elif self._buffer.endswith(b"\n") and self._buffer[:-1] in self._words:
            self._answer(self._buffer[:-1])
        elif self._buffer in self._words:
            self._settle.start(_SETTLE_MS)  # "show\n" may still be coming in a second piece
        elif not any((word + b"\n").startswith(self._buffer) for word in self._words):
            self._drop()

    def _answer(self, word: bytes | None = None) -> None:
        """Answer the word that has come (the settle timer gives none: the buffer is then the whole word)."""
        if self._finished:
            return
        call = self._words[self._buffer if word is None else word]
        self._finished = True
        self._wait.stop()  # the word has come: nothing may drop the connection while the window is called
        self._settle.stop()
        try:
            call()
        except Exception:  # the window's own fault must not leave the second copy waiting on the pipe
            pass
        self._socket.write(b"ok\n")
        self._socket.flush()
        self._replied = True
        self._wait.start(_REPLY_HOLD_MS)  # the client closes once it has read "ok"; this drops one that never does

    def _gone(self) -> None:
        if not self._finished and self._buffer in self._words:  # "show" and then it closed: no one to answer
            self._finished = True
            try:
                self._words[self._buffer]()
            except Exception:
                pass
        self._end()

    def _drop(self) -> None:
        self._finished = True
        self._socket.abort()
        self._end()

    def _end(self) -> None:
        self._wait.stop()
        self._settle.stop()
        self.closed.emit(self)


class InstanceServer(QObject):
    """The first copy's listening side. Main thread only."""

    def __init__(self, name: str, on_show: Callable[[], None], parent: QObject | None = None, *,
                 on_refresh: Callable[[], None] | None = None) -> None:
        """``on_show`` answers ``show``; ``on_refresh``, when given, answers ``refresh`` (a server with none treats
        ``refresh`` like any other stranger's word)."""
        super().__init__(parent)
        self._name = name
        self._words: dict[str, Callable[[], None]] = {WORD_SHOW: on_show}
        if on_refresh is not None:
            self._words[WORD_REFRESH] = on_refresh
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.newConnection.connect(self._accept)
        self._clients: set[_Client] = set()

    def listen(self) -> bool:
        """False when the pipe cannot be taken (another copy holds it, or Windows refuses)."""
        return self._server.listen(self._name)

    def close(self) -> None:
        self._server.close()
        for client in list(self._clients):
            client._drop()

    def _accept(self) -> None:
        while self._server.hasPendingConnections():
            client = _Client(self._server.nextPendingConnection(), self._words, self)
            client.closed.connect(self._release)
            self._clients.add(client)
            client.start()

    def _release(self, client: _Client) -> None:
        self._clients.discard(client)
        client.deleteLater()


def _allow_foreground() -> None:
    """Let the first copy take the foreground when it is asked to show itself (Windows lets only the process that
    has it, or one it names, do that)."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
    user32.AllowSetForegroundWindow(_ASFW_ANY)


def ask_first_to_show(name: str, timeout: float = 3.0) -> bool:
    """The second copy: allow the foreground, connect (retrying, since the first copy may hold the lock before it
    listens), say ``show`` and wait for ``ok``. True only on that exact answer, all within ``timeout`` seconds."""
    _allow_foreground()
    return _ask(name, WORD_SHOW, timeout, retry=True)


def ask_first_to_refresh(name: str, timeout: float = 1.5) -> bool:
    """The command's ask: connect once (no window is a normal answer, and the line is read again by a window that opens
    later), say ``refresh`` and wait for ``ok``. True only on that exact answer, all within ``timeout`` seconds. It never
    gives the foreground away: the window is only to draw, not to come forward."""
    return _ask(name, WORD_REFRESH, timeout, retry=False)


def _ask(name: str, word: str, timeout: float, retry: bool) -> bool:
    deadline = time.monotonic() + timeout

    def left_ms() -> int:
        return max(1, int((deadline - time.monotonic()) * 1000))

    socket = QLocalSocket()
    try:
        while True:
            if time.monotonic() >= deadline:
                return False
            socket.connectToServer(name)
            if socket.waitForConnected(min(left_ms(), int(_RETRY_SECONDS * 1000))):
                break
            socket.abort()
            if not retry:
                return False
            time.sleep(max(0.0, min(_RETRY_SECONDS, deadline - time.monotonic())))
        socket.write(word.encode() + b"\n")
        if not socket.waitForBytesWritten(left_ms()):
            return False
        data = b""
        while not data.endswith(b"\n") and time.monotonic() < deadline:
            if not socket.waitForReadyRead(left_ms()):
                break
            data += bytes(socket.readAll())
        data += bytes(socket.readAll())
        return data == b"ok\n"
    finally:
        socket.abort()
