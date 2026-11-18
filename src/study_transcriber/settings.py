"""The working folder and the settings file.

The working folder is ``%LOCALAPPDATA%\\study-transcriber`` unless the environment sets
``STUDY_TRANSCRIBER_HOME`` (the tests do). ``settings.env`` in it holds ``NAME=value``
lines; ``#`` starts a comment line, an empty value keeps the default, and an unknown name
stops the tool with a message, so a typo never passes silently. Defaults match this laptop.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

DEFAULT_WORD_LIST = "Claude Code, Claude, Anthropic, n8n, Make, Zapier, GitHub, Python."
NAMES = ("HUB_PATH", "HUB_PYTHON", "TRANSCRIPTS_PATH", "TRANSCRIPTS_REMOTE", "ENGINE_PATH", "YTDLP_PATH", "WORD_LIST")
# Names an earlier version read. A settings file that still holds one gets its own message, not the unknown-name one.
REMOVED_NAMES = ("BUZZ_PATH", "BUZZ_MODEL_SIZE")


class SettingsError(Exception):
    """The settings file could not be used; the message says which line and why."""


@dataclass(frozen=True)
class Settings:
    hub: Path  # only the home of the note checker; notes are not written here
    hub_python: Path
    transcripts: Path  # the transcripts repo, where notes are written
    transcripts_remote: str  # its GitHub copy; empty means the tool never pushes
    engine: Path  # the speech engine folder the engine setup builds (python\, libs\, model\, engine.json)
    ytdlp: Path
    word_list: str
    home: Path


def home_dir(env: Mapping[str, str]) -> Path:
    override = env.get("STUDY_TRANSCRIBER_HOME")
    if override:
        return Path(override)
    return Path(env.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "study-transcriber"


def load_settings(home: Path, env: Mapping[str, str]) -> Settings:
    values = _read(home / "settings.env")
    profile = Path(env.get("USERPROFILE") or Path.home())
    hub =Path(values.get("HUB_PATH") or profile / "projects" / "notes")
    return Settings(
        hub=hub,
        hub_python=Path(values.get("HUB_PYTHON") or hub / ".venv" / "Scripts" / "python.exe"),
        transcripts=Path(values.get("TRANSCRIPTS_PATH") or profile / "projects" / "transcripts"),
        transcripts_remote=values.get("TRANSCRIPTS_REMOTE", ""),
        engine=Path(values.get("ENGINE_PATH") or home / "engine"),
        ytdlp=Path(values.get("YTDLP_PATH") or home / "yt-dlp.exe"),
        word_list=values.get("WORD_LIST") or DEFAULT_WORD_LIST,
        home=home,
    )


def _read(path: Path) -> dict[str, str]:
    """The non-empty values in the file; no file means all defaults. utf-8-sig reads a
    file Notepad saved with a byte-order mark the same as one without."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    except (UnicodeDecodeError, OSError):  # e.g. UTF-16 from PowerShell 5.1's >, or not a file
        raise SettingsError("settings.env could not be read; save it as a UTF-8 text file") from None
    values: dict[str, str] = {}
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition("=")
        name = name.strip()
        if not sep:
            raise SettingsError(f"settings.env line {number} is not NAME=value")
        if name in REMOVED_NAMES:
            raise SettingsError(f"settings.env line {number} has {name}, which is no longer used: "
                                "the tool no longer uses Buzz. Remove that line.")
        if name not in NAMES:
            raise SettingsError(f"settings.env line {number} has an unknown name {name}; "
                                f"the names are {', '.join(NAMES)}")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1].strip()  # Explorer's "Copy as path" adds a pair of quotes
        if value:
            values[name] = value
    return values
