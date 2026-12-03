"""The build's one source of values, read from the package's own files so nothing is typed twice.

    python packaging/version_info.py version          prints the version (``_version.py``), for the installer's define
    python packaging/version_info.py mutex            prints the app's mutex name (``APP_MUTEX`` in ``mutex.py``)
    python packaging/version_info.py write <file>     writes the Windows version resource PyInstaller reads

The mutex name is read from ``mutex.py``'s source (not imported) so ``installer.iss``'s ``AppMutex`` and the mutex the
window and a running command hold cannot differ.
"""

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "src" / "study_transcriber"
VERSION_FILE = PACKAGE / "_version.py"
APP_FILE = PACKAGE / "mutex.py"  # where ``APP_MUTEX`` is assigned (the window and the command both import it)

NAME = "Transcript Shelf"
DESCRIPTION = "Transcript Shelf: turns video links into transcript notes"


def _assigned_string(source_file: Path, name: str) -> str:
    """The string a module assigns to ``name`` at its top level, found without running the module. Exactly one such
    assignment must exist."""
    tree = ast.parse(source_file.read_text(encoding="utf-8"))
    values = [node.value.value for node in tree.body
              if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
              and any(isinstance(target, ast.Name) and target.id == name for target in node.targets)]
    if len(values) != 1 or not values[0]:
        raise ValueError(f"{source_file} must assign {name} to one non-empty string exactly once")
    return values[0]


def read_version(version_file: Path = VERSION_FILE) -> str:
    """The version, three numbers joined by dots (a Windows version resource holds only numbers)."""
    version = _assigned_string(version_file, "__version__")
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError(f"the version {version!r} must be three numbers joined by dots, such as 1.2.3")
    return version


def read_mutex_name(app_file: Path = APP_FILE) -> str:
    name = _assigned_string(app_file, "APP_MUTEX")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", name):  # one plain word: it is passed on a command line
        raise ValueError(f"the mutex name {name!r} may hold only letters, digits, dots, dashes and underscores")
    return name


def resource_text(version: str) -> str:
    """The text PyInstaller turns into the program's version resource (what Explorer shows under Properties)."""
    numbers = ", ".join([*version.split("."), "0"])
    return f"""VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=({numbers}),
    prodvers=({numbers}),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable('040904B0', [
        StringStruct('FileDescription', '{DESCRIPTION}'),
        StringStruct('FileVersion', '{version}'),
        StringStruct('InternalName', '{NAME}'),
        StringStruct('ProductName', '{NAME}'),
        StringStruct('ProductVersion', '{version}'),
      ])
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


def write(target: Path, version_file: Path = VERSION_FILE) -> None:
    Path(target).write_text(resource_text(read_version(version_file)), encoding="utf-8", newline="\n")


def main(argv: list[str]) -> int:
    try:
        if argv == ["version"]:
            print(read_version())
        elif argv == ["mutex"]:
            print(read_mutex_name())
        elif len(argv) == 2 and argv[0] == "write":
            write(Path(argv[1]))
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except (OSError, ValueError, SyntaxError) as error:
        print(f"version_info.py: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
