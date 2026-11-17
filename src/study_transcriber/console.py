"""The console: a line editor, the screen text, and the Windows terminal calls.

The line editor and ``render`` are plain functions of their input, so they run and are
tested without a console. Only ``Terminal`` touches ``msvcrt`` and ``ctypes``, and it
imports them when used.

Everything shown on screen goes through ``_clean`` first, so a control character (an
escape sequence from a pasted line, a message from a program) can never reach the
terminal as a command.
"""

import shutil
import sys
from dataclasses import dataclass

from study_transcriber.line import Item, Snapshot

# getwch() sends an arrow, navigation or function key as a prefix ("\x00" or "\xe0") and then a
# code (the PC scan-code table). "\xe0" is also the letter a-grave, so a prefix is only believed when
# the next character is a code its keys send. Swallowed after both prefixes: Home, Up, PgUp, Left,
# Right, End, Down, PgDn, Insert, Delete, F1 to F10, F11, F12; with Ctrl, the navigation keys
# (0x73-0x77, 0x84, 0x8D, 0x91-0x93); with Shift, Ctrl or Alt, F11 and F12 (0x87-0x8C). Swallowed
# after "\x00" only (a NUL is never typed text, and as "\xe0" codes they would eat letters and signs):
# Shift, Ctrl or Alt with F1 to F10 (0x54-0x71) and Alt with the navigation keys (0x97-0xA3).
# Enter, "\n", Backspace, Delete (0x7f) and Tab are never codes, so a line cannot merge with the next.
# Accepted cost: an a-grave typed straight before one of the "\xe0" codes is lost with it, and
# getwch cannot tell the two apart. The ASCII ones are the capitals G H I K M O P Q R S A B C D, the
# signs ; < = > ? @, and the lowercase s t u v w (Ctrl+Left, Right, End, PgDn, Home).
_NUL_PREFIX = "\x00"
_GRAVE_PREFIX = "\xe0"
_PLAIN_CODES = "GHIKMOPQRS;<=>?@ABCD\x85\x86"
_CTRL_NAVIGATION = "stuvw\x84\x8d\x91\x92\x93"
_MODIFIED_F11_F12 = "".join(chr(c) for c in range(0x87, 0x8D))
_MODIFIED_F1_TO_F10 = "".join(chr(c) for c in range(0x54, 0x72))
_ALT_NAVIGATION = "".join(chr(c) for c in range(0x97, 0xA4))
_GRAVE_CODES = frozenset(_PLAIN_CODES + _CTRL_NAVIGATION + _MODIFIED_F11_F12)
_NUL_CODES = _GRAVE_CODES | frozenset(_MODIFIED_F1_TO_F10 + _ALT_NAVIGATION)
_MAX_LISTED = 4  # links listed under Waiting and under Failed; the rest are counted
_ESTIMATE_SPEED = 28  # Buzz "small" transcribes about 28 times real time on this laptop


class LineEditor:
    """Turns single characters (typed, or a paste arriving one by one) into completed lines."""

    def __init__(self) -> None:
        self.buffer = ""
        self._prefix: str | None = None  # a special-key prefix waiting for its code
        self._high: str | None = None  # the first half of a UTF-16 surrogate pair
        self._after_cr = False  # a "\n" right after "\r" is the second half of Enter

    def feed(self, ch: str) -> list[str]:
        if self._prefix is not None:
            prefix, self._prefix = self._prefix, None
            if prefix == _GRAVE_PREFIX and ch in _GRAVE_CODES:
                self.buffer = self.buffer[:-1]  # take back the a-grave shown for it
                return []
            if prefix == _NUL_PREFIX and ch in _NUL_CODES:
                return []
        # getwch hands out a character outside the BMP (an emoji) as two surrogate units.
        if self._high is not None:
            high, self._high = self._high, None
            if "\udc00" <= ch <= "\udfff":
                ch = (high + ch).encode("utf-16", "surrogatepass").decode("utf-16")
        elif "\ud800" <= ch <= "\udbff":
            self._high = ch
            return []
        after_cr, self._after_cr = self._after_cr, False
        if ch == _NUL_PREFIX:
            self._prefix = ch
        elif ch == _GRAVE_PREFIX:
            self._prefix = ch
            self.buffer += ch  # shown at once; taken back if a scan code follows
        elif ch == "\r" or (ch == "\n" and not after_cr):
            self._after_cr = ch == "\r"
            line, self.buffer = self.buffer, ""
            return [line]
        elif ch == "\n":
            pass
        elif ch in ("\b", "\x7f"):
            self.buffer = self.buffer[:-1]
        elif ch == "\t":
            self.buffer += " "
        elif ch.isprintable():
            self.buffer += ch
        return []


@dataclass(frozen=True)
class Progress:
    step: str
    started: float
    duration_seconds: int | None
    downloaded_bytes: int | None = None  # how much a download has fetched so far, once it has said


def estimate_left(progress: Progress, now: float) -> float | None:
    """Seconds of transcribing left, never below 0; None when there is no estimate (download)."""
    if progress.step != "transcribe" or progress.duration_seconds is None:
        return None
    return max(0, progress.duration_seconds / _ESTIMATE_SPEED - (now - progress.started))


def _clean(text: str) -> str:
    """Replace every non-printable character (escape, C1 controls, newline, tab) with '?'."""
    return "".join(c if c.isprintable() else "?" for c in text)


def _fit(text: str, width: int) -> str:
    text = _clean(text)
    if len(text) <= width:
        return text
    return text[: width - 3] + "..." if width > 3 else text[: max(width, 0)]


def _clock(seconds: float) -> str:
    total = int(max(0, seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{secs:02}" if hours else f"{minutes}:{secs:02}"


def _left_text(left: float) -> str:
    if left < 1:
        return "almost done"
    if left < 120:
        return f"about {round(left)} s left"
    return f"about {round(left / 60)} min left"


def _label(item: Item) -> str:
    return f"{item.url}  [{item.topic}]" if item.topic else item.url


def _listing(title: str, items: list[Item], describe) -> list[str]:
    lines = [f"{title}: {len(items)}"]
    lines += [f"  {describe(i)}" for i in items[:_MAX_LISTED]]
    if len(items) > _MAX_LISTED:
        lines.append(f"  ... and {len(items) - _MAX_LISTED} more")
    return lines


def render(snap: Snapshot, progress: Progress | None, messages: list[str],
           buffer: str, now: float, width: int, notice: str = "") -> str:
    """The whole screen as text, ending with the prompt so the cursor sits after the typing. ``notice`` is a
    standing line (the backup that is pending) that stays above the messages for as long as it is given."""
    lines = [f"Done: {snap.done}"]
    if snap.current is None:
        lines.append("Now: nothing")
    else:
        lines.append(f"Now: {_label(snap.current)}")
        step = progress.step if progress else snap.current.step
        detail = f"  {step}" if step else "  starting"
        if progress:
            detail += f", {_clock(now - progress.started)}"
            if progress.step == "download" and progress.downloaded_bytes is not None:
                detail += f", {progress.downloaded_bytes / 1_000_000:.1f} MB so far"
            left = estimate_left(progress, now)
            if left is not None:
                detail += f", {_left_text(left)}"
        lines.append(detail)
    lines += _listing("Waiting", snap.waiting, _label)
    lines += _listing("Failed", snap.failed, lambda i: f"{i.url} - {i.step}: {i.message}")
    if notice:
        lines.append(notice)
    lines += messages
    return "\n".join([_fit(line, width) for line in lines] + [_prompt(buffer, width)])


def _prompt(buffer: str, width: int) -> str:
    """'> ' and the typing; when it does not fit, the end of it, so what is being typed stays visible."""
    typed = _clean(buffer)
    room = max(width - 2, 0)
    if len(typed) > room:
        typed = "..." + typed[len(typed) - (room - 3):] if room > 3 else typed[len(typed) - room:]
    return _fit("> " + typed, width)


class Terminal:
    """The real Windows console: raw key reads, VT output, the console mode."""

    _STD_OUTPUT_HANDLE = 0xFFFFFFF5  # -11 as an unsigned 32-bit number
    _ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004

    def __init__(self) -> None:
        self._saved_mode = None

    def enable_vt(self) -> None:
        """Turn on escape-sequence handling for output. Does nothing when output is not a console."""
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetStdHandle.restype = wintypes.HANDLE
        kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
        kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        handle = kernel32.GetStdHandle(self._STD_OUTPUT_HANDLE)
        mode = wintypes.DWORD()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return
        self._saved_mode = (kernel32, handle, mode.value)
        kernel32.SetConsoleMode(handle, mode.value | self._ENABLE_VIRTUAL_TERMINAL_PROCESSING)

    def restore(self) -> None:
        """Put the console mode back as it was found, and move off the prompt line."""
        if self._saved_mode is not None:
            kernel32, handle, mode = self._saved_mode
            kernel32.SetConsoleMode(handle, mode)
            self._saved_mode = None
        sys.stdout.write("\n")
        sys.stdout.flush()

    def read_char(self) -> str | None:
        """One waiting key press, or None at once when there is none."""
        import msvcrt

        return msvcrt.getwch() if msvcrt.kbhit() else None

    def width(self) -> int:
        return shutil.get_terminal_size(fallback=(80, 24)).columns

    def draw(self, text: str) -> None:
        sys.stdout.write("\x1b[H\x1b[J" + text)
        sys.stdout.flush()
