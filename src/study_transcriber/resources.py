"""Package files (the engine's requirements, the helper, later fonts and the scaffold), found one way from the
source tree and from the PyInstaller bundle."""

import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

# The files first setup puts into a new transcripts folder: stored name (inside ``scaffold/``) -> the name it is copied
# under. Stored under names that are not live in the code repo (a file named CLAUDE.md or .gitignore would act here).
# Nothing copies them in this module; first setup does.
#
# The stored name ``study-transcriber-repo.txt`` and the marker's name ``.study-transcriber-repo`` are fixed format labels, not the
# product's name: every library made before the rename has the marker, and the tool files notes only where it is.
REQUIRED_SCAFFOLD = {
    "README.md": "README.md",
    "gitignore.txt": ".gitignore",
    "deleted.json": "deleted.json",
    "local-claude.md": "CLAUDE.md",
    "study-transcriber-repo.txt": ".study-transcriber-repo",
    "transcripts.base": "transcripts.base",
    "how-to.md": "how-to.md",
}
# A plain folder (no git) gets the marker, which the tool needs before it files anything, and its own README.
FOLDER_SCAFFOLD = {
    "folder-readme.md": "README.md",
    "study-transcriber-repo.txt": ".study-transcriber-repo",
}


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
