"""The package files the bundle carries, as PyInstaller's ``datas`` (source file, destination folder under ``_internal``).

``resources.path(name)`` looks in ``_internal\\transcript_shelf\\<name>`` when frozen, so each file keeps its place
inside ``transcript_shelf``. The list is the package-data of ``pyproject.toml`` plus the engine's pins and the helper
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


# Files PyInstaller's binary analysis picks up from the machine that builds, not from Python or the wheels, so two machines
# would make two different bundles (and no fixed licence list could name them). Both are left out of the bundle:
#   - libssl-3-x64.dll and libcrypto-3-x64.dll: Qt's TLS hook takes any copy on the PATH (a Git for Windows one). The program
#     uses Qt for local sockets only, and Qt falls back to Windows' own TLS without them.
#   - ucrtbase.dll and every api-ms-win-*.dll: the Universal C Runtime, taken from a Windows SDK on the build machine (CI's
#     runner). It is part of Windows 10 and 11, the only Windows the program supports, so Windows provides its own.
_BUILD_MACHINE_NAMES = frozenset({"libssl-3-x64.dll", "libcrypto-3-x64.dll", "ucrtbase.dll"})
_BUILD_MACHINE_PREFIX = "api-ms-win-"


def is_build_machine_copy(name: str) -> bool:
    """Whether a file named ``name`` inside the bundle is one of the build-machine copies above (capitals are ignored)."""
    base = name.replace("\\", "/").rpartition("/")[2].lower()
    return base in _BUILD_MACHINE_NAMES or (base.startswith(_BUILD_MACHINE_PREFIX) and base.endswith(".dll"))


def without_build_machine_copies(binaries: list[tuple]) -> list[tuple]:
    """PyInstaller's binaries (each ``(name inside the bundle, source file, type)``) without the build-machine copies."""
    return [entry for entry in binaries if not is_build_machine_copy(entry[0])]


def datas(package_dir: Path) -> list[tuple[str, str]]:
    """Every file, listed one by one (a pattern that matches nothing is an error, not a quietly smaller bundle)."""
    found = []
    for folder, pattern in PACKAGE_DATA:
        files = sorted(path for path in (package_dir / folder).glob(pattern) if path.is_file())
        if not files:
            raise FileNotFoundError(f"no package file matches {folder}/{pattern} under {package_dir}")
        destination = "transcript_shelf" if folder == "." else f"transcript_shelf/{folder}"
        found.extend((str(path), destination) for path in files)
    return found
