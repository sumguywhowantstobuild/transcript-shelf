"""The package files the bundle carries, as PyInstaller's ``datas`` (source file, destination folder under ``_internal``).

``resources.path(name)`` looks in ``_internal\\study_transcriber\\<name>`` when frozen, so each file keeps its place
inside ``study_transcriber``. The list is the package-data of ``pyproject.toml`` plus the engine's pins and the helper
the engine runs; ``tests/test_packaging.py`` fakes the bundle from this function and checks every name the code asks for.
"""

from pathlib import Path

# (folder inside the package, file pattern). The folder "." is the package's own top.
PACKAGE_DATA = (
    ("fonts", "*"),  # the four IBM Plex files and their OFL licence text
    ("phone", "*.json"),
    ("scaffold", "*"),
    ("data", "*.wav"),
    ("engine", "requirements-engine.txt"),
    (".", "engine_helper.py"),
)


def datas(package_dir: Path) -> list[tuple[str, str]]:
    """Every file, listed one by one (a pattern that matches nothing is an error, not a quietly smaller bundle)."""
    found = []
    for folder, pattern in PACKAGE_DATA:
        files = sorted(path for path in (package_dir / folder).glob(pattern) if path.is_file())
        if not files:
            raise FileNotFoundError(f"no package file matches {folder}/{pattern} under {package_dir}")
        destination = "study_transcriber" if folder == "." else f"study_transcriber/{folder}"
        found.extend((str(path), destination) for path in files)
    return found
