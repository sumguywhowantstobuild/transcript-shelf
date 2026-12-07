"""The saved search path, seen without a restart (Task 16b).

A running program keeps the ``PATH`` it started with. A program installed after the tool opened (winget puts FFmpeg, Git or Deno
in a place it adds to the saved ``Path`` in the registry) is therefore not found until the tool is opened again. ``refresh``
reads the saved machine and user ``Path`` (read-only) and **appends** what is not already in the tool's own ``PATH``. Appends
only: an install may add a place to look, but never changes which program wins, so a program the tool already finds keeps its
place. Every program the tool starts afterwards inherits it (each launcher passes no environment or builds one from
``os.environ`` when it runs). Called on the Qt main thread only (the start checks and the setup screen's checks).
"""

import os
import winreg
from collections.abc import Callable

_MACHINE_KEY = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
_USER_KEY = "Environment"


def _read_value(root: int, sub_key: str) -> str:
    """The saved ``Path`` under one key, expanded when it is stored as expandable; ``""`` when the key or value is missing,
    unreadable or not text."""
    try:
        with winreg.OpenKey(root, sub_key, 0, winreg.KEY_READ) as key:
            value, kind = winreg.QueryValueEx(key, "Path")
        if not isinstance(value, str):
            return ""
        return winreg.ExpandEnvironmentStrings(value) if kind == winreg.REG_EXPAND_SZ else value
    except OSError:
        return ""


def _read_registry() -> tuple[str, str]:
    """``(machine_path, user_path)`` as the registry saves them. Reads only; nothing is written anywhere."""
    return _read_value(winreg.HKEY_LOCAL_MACHINE, _MACHINE_KEY), _read_value(winreg.HKEY_CURRENT_USER, _USER_KEY)


def _same(entry: str) -> str:
    """An entry as compared: letter case, surrounding quotes and a trailing ``\\`` or ``/`` do not make a different place."""
    return entry.strip().strip('"').strip().rstrip("\\/").lower().replace("/", "\\")


def refresh(read: Callable[[], tuple[str, str]] = _read_registry) -> list[str]:
    """Append the saved search path's new entries to this process's ``PATH``, machine entries before user entries, each in its
    saved order; return the entries added. The entries already there keep their place and order. An empty part, an entry that is
    already there (however it is spelled) and one still holding an unexpanded ``%`` are left out. Anything that goes wrong
    reading adds nothing and raises nothing."""
    try:
        machine, user = read()
    except Exception:  # a refresh is a convenience: it never stops the window from opening or checking
        return []
    current = os.environ.get("PATH", "")
    known = {_same(part) for part in current.split(";")}
    added: list[str] = []
    for saved in (machine, user):
        if not isinstance(saved, str):
            continue
        for part in saved.split(";"):
            entry = part.strip().strip('"').strip()
            key = _same(entry)
            if not key or "%" in entry or key in known:
                continue
            known.add(key)
            added.append(entry)
    if added:
        base = current[:-1] if current.endswith(";") else current
        os.environ["PATH"] = ";".join([base, *added] if base else added)
    return added
