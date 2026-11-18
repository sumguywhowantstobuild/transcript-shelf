"""Package files (the engine's requirements, the helper, later fonts and the scaffold), found one way from the
source tree and from the PyInstaller bundle."""

import sys
from pathlib import Path, PurePosixPath, PureWindowsPath


def path(name: str) -> Path:
    """The file ``name`` inside the package: a relative path written with ``/`` (``engine/requirements-engine.txt``).
    An absolute name, a drive or a ``..`` part raises ValueError, so a name can never reach outside the package. The
    file is not checked to exist."""
    parts = _parts(name)
    if getattr(sys, "frozen", False):
        base = Path(sys._MEIPASS) / "study_transcriber"  # PyInstaller's unpack folder
    else:
        base = Path(__file__).parent
    return base.joinpath(*parts)


def _parts(name: str) -> list[str]:
    if not name:
        raise ValueError("an empty resource name")
    for flavour in (PurePosixPath, PureWindowsPath):  # reject a rooted or drive name whichever way it is written
        pure = flavour(name)
        if pure.is_absolute() or pure.root or pure.drive:
            raise ValueError(f"resource name must be relative: {name!r}")
    parts = name.replace("\\", "/").split("/")
    if any(part in ("", "..") for part in parts):
        raise ValueError(f"resource name must stay inside the package: {name!r}")
    return [part for part in parts if part != "."]
