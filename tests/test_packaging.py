"""Task 19, half B: the bundle and the installer. What can be checked without building: one version number for the
package, the Windows version resource and the installer; the named mutex Inno's ``AppMutex`` looks for; the bundle's
folder layout found through ``resources.path``; and the shape of ``installer.iss``, ``build.ps1`` and the spec. The real
build (PyInstaller, then ISCC) is ``packaging/build.ps1`` and the CI job; the live check runs the installer."""

import ast
import ctypes
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import types
import uuid
from ctypes import wintypes
from pathlib import Path

import pytest

from transcript_shelf import _version, app, resources

ROOT = Path(__file__).resolve().parent.parent
PACKAGING = ROOT / "packaging"
PACKAGE = ROOT / "src" / "transcript_shelf"
ISS = PACKAGING / "installer.iss"
BUILD_PS1 = PACKAGING / "build.ps1"
SPEC = PACKAGING / "transcriber.spec"
CI = ROOT / ".github" / "workflows" / "ci.yml"
SYNCHRONIZE = 0x00100000
REAL_HOLD_MUTEX = app.hold_mutex  # conftest's autouse fixture replaces the module's own with a no-op for every test


def load(name: str) -> types.ModuleType:
    """A script from ``packaging/`` loaded by path (it is not a package)."""
    spec = importlib.util.spec_from_file_location(f"packaging_{name}", PACKAGING / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def version_info():
    return load("version_info")


@pytest.fixture(scope="module")
def bundle_files():
    return load("bundle_files")


def run_script(name: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(PACKAGING / name), *args], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=60)


def iss_lines() -> list[str]:
    return ISS.read_text(encoding="utf-8").splitlines()


def directives(section: str) -> dict[str, str]:
    """The ``Name=Value`` lines of every ``[section]`` block of the installer script, comments and blanks left out."""
    found: dict[str, str] = {}
    active = False
    for line in iss_lines():
        text = line.strip()
        if text.startswith("["):
            active = text.lower() == f"[{section.lower()}]"
        elif active and text and not text.startswith(";") and not text.startswith("#") and "=" in text:
            name, _, value = text.partition("=")
            found[name.strip()] = value.strip()
    return found


# ---- test_version_single_source ---------------------------------------------------------------------------------

def test_version_single_source(version_info, tmp_path):
    """The package, the Windows version resource and the installer's define all read ``_version.py``."""
    version = _version.__version__
    assert re.fullmatch(r"\d+\.\d+\.\d+", version)
    assert version_info.read_version() == version  # the script reads the same file the package does

    resource = tmp_path / "version.txt"
    version_info.write(resource)
    text = resource.read_text(encoding="utf-8")
    numbers = ", ".join([*version.split("."), "0"])
    assert f"filevers=({numbers})" in text and f"prodvers=({numbers})" in text
    assert len(re.findall(rf"StringStruct\('(?:File|Product)Version', '{re.escape(version)}'\)", text)) == 2

    ran = run_script("version_info.py", "version")  # what build.ps1 passes to the installer
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.strip() == version

    # The installer takes it as a define the build passes in; no version number is typed in the script or the build.
    iss = ISS.read_text(encoding="utf-8")
    assert directives("Setup")["AppVersion"] == "{#AppVersion}"
    assert re.search(r"(?im)^#ifndef AppVersion\s*\n\s*#error", iss), "a missing define must stop the compile"
    assert not re.search(r"\b\d+\.\d+\.\d+\b", iss.replace("Inno Setup 7.1", "")), "a version typed into installer.iss"
    build = BUILD_PS1.read_text(encoding="utf-8")
    assert re.search(r"version_info\.py'\)\s*,\s*'version'", build), "build.ps1 must read the version from version_info.py"
    assert re.search(r"/DAppVersion=", build), "build.ps1 must pass the version to ISCC"
    assert version not in build


def test_the_version_comes_from_the_file_it_is_given(version_info, tmp_path):
    changed = tmp_path / "_version.py"
    changed.write_text('__version__ = "9.8.7"\n', encoding="utf-8")
    assert version_info.read_version(changed) == "9.8.7"
    resource = tmp_path / "version.txt"
    version_info.write(resource, changed)
    text = resource.read_text(encoding="utf-8")
    assert "filevers=(9, 8, 7, 0)" in text and "'9.8.7'" in text
    assert _version.__version__ not in text.replace("9.8.7", "")  # nothing of the real version leaks in


@pytest.mark.parametrize("content", [
    '__version__ = "1.2"\n', '__version__ = "1.2.3rc1"\n', '__version__ = "1.2.3.4"\n', '__version__ = ""\n', "x = 1\n", "",
    '__version__ = "1.2.3"\n__version__ = "1.2.4"\n',
])
def test_a_version_that_is_not_three_numbers_stops_the_build(version_info, tmp_path, content):
    bad = tmp_path / "_version.py"
    bad.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError):
        version_info.read_version(bad)


def test_the_version_resource_loads_in_pyinstaller(version_info, tmp_path):
    """Only where PyInstaller is installed (the build's own environment): its loader accepts the file."""
    versioninfo = pytest.importorskip("PyInstaller.utils.win32.versioninfo")
    resource = tmp_path / "version.txt"
    version_info.write(resource)
    loaded = versioninfo.load_version_info_from_text_file(str(resource))
    major, minor, patch = (int(part) for part in _version.__version__.split("."))
    assert (loaded.ffi.fileVersionMS, loaded.ffi.fileVersionLS) == ((major << 16) | minor, patch << 16)
    assert (loaded.ffi.productVersionMS, loaded.ffi.productVersionLS) == ((major << 16) | minor, patch << 16)


# ---- test_mutex_created_at_start --------------------------------------------------------------------------------

def open_mutex(name: str) -> int | None:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenMutexW(SYNCHRONIZE, False, name)
    if handle:
        kernel32.CloseHandle(handle)
    return handle or None


def close_handle(handle: int) -> None:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle(handle)


def test_mutex_created_at_start(monkeypatch, qapp):
    """The named mutex exists for as long as the app runs (Inno's ``AppMutex`` looks for it), and the start creates it."""
    name = f"transcript-shelf-test-{uuid.uuid4().hex}"
    assert open_mutex(name) is None  # the look-up can tell "not there" from "there"
    handle = app.create_mutex(name)
    assert handle
    try:
        assert open_mutex(name) is not None
    finally:
        close_handle(handle)
    assert open_mutex(name) is None  # gone with its last handle: it lives only while the app does

    # The real name is one constant, and the start-up creates it first, before anything that could end the run.
    assert isinstance(app.APP_MUTEX, str) and app.APP_MUTEX
    order = []
    monkeypatch.setattr(app, "hold_mutex", lambda: order.append("mutex"))

    def cannot_contain():
        order.append("contain")
        raise OSError("no job object")

    monkeypatch.setattr(app, "contain_self", cannot_contain)
    monkeypatch.setattr(app, "_error_box", lambda text, more="": order.append("box"))
    monkeypatch.setattr(app.theme, "apply", lambda application, mode: None)
    assert app.main_window([]) == 1
    assert order == ["mutex", "contain", "box"]


def test_hold_mutex_keeps_the_named_mutex_for_the_life_of_the_process(monkeypatch):
    made = []
    monkeypatch.setattr(app, "_held", None)
    monkeypatch.setattr(app, "create_mutex", lambda name: made.append(name) or 4242)
    REAL_HOLD_MUTEX()
    REAL_HOLD_MUTEX()  # the second call keeps the first handle: one mutex per process
    assert made == [app.APP_MUTEX] and app._held == 4242


def test_a_mutex_that_cannot_be_created_never_stops_the_app(monkeypatch):
    class NoKernel:
        @staticmethod
        def WinDLL(*args, **kwargs):
            raise OSError("no kernel32")

    from transcript_shelf import mutex

    monkeypatch.setattr(mutex, "ctypes", NoKernel)
    assert mutex.create_mutex("transcript-shelf-test-never") is None
    mutex.close_mutex(None)  # and nothing to let go of
    monkeypatch.setattr(app, "_held", None)
    REAL_HOLD_MUTEX()  # no error
    assert app._held is None


def test_the_one_mutex_name_and_its_functions_live_in_a_module_without_qt(tmp_path):
    """End-of-plan review, F2: the command holds the app's mutex too, and the command loads no Qt, so the name and the
    functions that make and close it are in ``mutex.py`` (``app.py`` and ``cli.py`` both use them)."""
    app_source = (PACKAGE / "app.py").read_text(encoding="utf-8")
    assert not re.search(r"(?m)^APP_MUTEX\s*=", app_source) and "def create_mutex" not in app_source
    code = ("import sys\n"
            "from transcript_shelf import cli, mutex\n"
            "print(mutex.APP_MUTEX, any(name.startswith('PySide6') for name in sys.modules))\n")
    ran = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.split() == [app.APP_MUTEX, "False"]


def test_the_installer_looks_for_the_apps_own_mutex_name(version_info):
    assert version_info.read_mutex_name() == app.APP_MUTEX  # read from mutex.py's source, not typed twice
    assert version_info.APP_FILE.name == "mutex.py"
    assert directives("Setup")["AppMutex"] == "{#AppMutexName}"
    iss = ISS.read_text(encoding="utf-8")
    assert re.search(r"(?im)^#ifndef AppMutexName\s*\n\s*#error", iss)
    assert app.APP_MUTEX not in iss and app.APP_MUTEX not in BUILD_PS1.read_text(encoding="utf-8")
    assert "/DAppMutexName=" in BUILD_PS1.read_text(encoding="utf-8")
    ran = run_script("version_info.py", "mutex")
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.strip() == app.APP_MUTEX


# ---- test_resources_found_in_bundle_layout ----------------------------------------------------------------------

def literal_resource_names() -> set[str]:
    """Every file name the code passes to ``resources.path`` as a plain string, found in the source."""
    found = set()
    for source in PACKAGE.glob("*.py"):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "path"
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "resources"
                    and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                found.add(node.args[0].value)
    return found


def names_the_code_asks_for() -> set[str]:
    from transcript_shelf import phone_screen, theme

    names = literal_resource_names()
    names |= set(theme.FONT_FILES)
    names.add(phone_screen.SHORTCUT_FILE)
    names |= {f"scaffold/{stored}" for stored in (*resources.REQUIRED_SCAFFOLD, *resources.FOLDER_SCAFFOLD)}
    return names


def fake_bundle(bundle_files, internal: Path) -> None:
    """What PyInstaller does with ``datas``: each source file copied into its destination folder under ``_internal``."""
    for source, destination in bundle_files.datas(PACKAGE):
        target = internal / destination
        target.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target / Path(source).name)


def test_resources_found_in_bundle_layout(bundle_files, tmp_path, monkeypatch):
    needed = names_the_code_asks_for()
    assert {"engine_helper.py", "engine/requirements-engine.txt", "data/test-clip.wav"} <= needed
    assert len(needed) >= 15  # four fonts, the phone file, the scaffold files, and the three above: not an empty list

    internal = tmp_path / "_internal"
    fake_bundle(bundle_files, internal)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(internal), raising=False)
    missing = sorted(name for name in needed if not resources.path(name).is_file())
    assert missing == []
    for name in sorted(needed):  # the bundled copy is the source file, byte for byte
        assert resources.path(name).read_bytes() == (PACKAGE / name).read_bytes()
    assert resources.path("engine_helper.py") == internal / "transcript_shelf" / "engine_helper.py"


def test_a_file_left_out_of_the_bundle_is_reported_missing(bundle_files, tmp_path, monkeypatch):
    """The check above can fail: with one file not copied, it names it."""
    internal = tmp_path / "_internal"
    fake_bundle(bundle_files, internal)
    (internal / "transcript_shelf" / "data" / "test-clip.wav").unlink()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(internal), raising=False)
    missing = sorted(name for name in names_the_code_asks_for() if not resources.path(name).is_file())
    assert missing == ["data/test-clip.wav"]


def test_the_bundle_holds_every_package_data_file_the_package_declares(bundle_files):
    """The patterns in ``pyproject.toml``'s package-data, plus the engine's pins and the helper, all reach the bundle."""
    import tomllib

    declared = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    patterns = declared["tool"]["setuptools"]["package-data"]["transcript_shelf"]
    expected = {path.relative_to(PACKAGE).as_posix() for pattern in patterns for path in PACKAGE.glob(pattern)}
    assert len(expected) >= 12
    expected |= {"engine/requirements-engine.txt", "engine_helper.py"}
    bundled = {(Path(destination) / Path(source).name).as_posix().removeprefix("transcript_shelf").lstrip("/")
               for source, destination in bundle_files.datas(PACKAGE)}
    assert bundled == expected


# ---- the installer script and the build --------------------------------------------------------------------------

def test_the_installer_is_per_user_with_a_stable_id_and_the_planned_folder():
    setup = directives("Setup")
    assert setup["PrivilegesRequired"] == "lowest"
    assert setup["DefaultDirName"] == r"{localappdata}\Programs\Transcript Shelf"
    # The id every released installer has carried (new with the rename, Task 0c): a different one (even a valid GUID) would
    # install beside the old one instead of upgrading it, with two uninstall entries pointing at the same files.
    assert setup["AppId"] == "{{77071219-F937-4B32-8466-11D08C3726E5}"
    assert setup["AppName"] == "Transcript Shelf"
    assert setup["ChangesEnvironment"] == "yes"
    assert setup["CloseApplications"] == "no"  # the mutex refuses a running app; setup never closes it on its own


def test_the_start_menu_and_desktop_shortcuts_open_the_windowed_program():
    icons = [line for line in iss_lines() if line.lstrip().startswith("Name:") and "Filename:" in line]
    assert len(icons) == 2
    assert all(r'Filename: "{app}\TranscriptShelf.exe"' in line for line in icons)
    assert any(line.lstrip().startswith('Name: "{autoprograms}\\Transcript Shelf"') for line in icons)
    desktop = [line for line in icons if "{autodesktop}" in line]
    assert len(desktop) == 1 and "Tasks: desktopicon" in desktop[0]  # the desktop one is optional
    tasks = [line for line in iss_lines() if line.startswith('Name: "desktopicon"')]
    assert len(tasks) == 1 and "unchecked" in tasks[0]


def section_entries(name: str) -> list[str]:
    """The non-comment lines of one ``[section]`` of the installer script."""
    lines = iss_lines()
    start = next(index for index, line in enumerate(lines) if line.strip().lower() == f"[{name.lower()}]")
    entries = []
    for line in lines[start + 1:]:
        if line.strip().startswith("["):
            break
        if line.strip() and not line.strip().startswith(";"):
            entries.append(line.strip())
    return entries


def test_an_upgrade_clears_only_the_old_library_and_licence_folders_before_copying():
    # A file the old build had and the new one dropped would otherwise stay in _internal and could be loaded; the licence
    # texts are rewritten with every build, so one for something that is gone must not stay behind either.
    assert section_entries("InstallDelete") == ['Type: filesandordirs; Name: "{app}\\_internal"',
                                                'Type: filesandordirs; Name: "{app}\\licences"']


def test_the_uninstall_runs_the_cleanup_first_as_the_frozen_connection_says():
    """End-of-plan review (2026-12-02): the clean-up runs from the windowed program, started in view. A hidden start would
    hide its Retry/Cancel and "Kept:" boxes (Windows applies the start flag to the first window a program shows), and the
    uninstaller would wait for a box nobody can see. The one flag is the wait: no ``runhidden``, no ``runminimized``."""
    entries = section_entries("UninstallRun")
    assert len(entries) == 1
    (entry,) = entries
    assert 'Filename: "{app}\\TranscriptShelf.exe"' in entry and 'Parameters: "--cleanup"' in entry
    assert "tshelf.exe" not in entry.lower().replace("transcriptshelf.exe", "")  # the console program deletes nothing
    flags = re.search(r'Flags: ([a-z ]+?);', entry).group(1).split()
    assert flags == ["waituntilterminated"]
    assert re.search(r'RunOnceId: "[A-Za-z]+"', entry)


def test_the_path_entry_is_added_once_and_only_that_entry_is_removed():
    """The pascal code is only compiled by Inno, so this reads its shape; the live check (plan, Step 5) runs it."""
    code = ISS.read_text(encoding="utf-8").partition("[Code]")[2]
    assert "[Code]" in ISS.read_text(encoding="utf-8")
    assert "HKCU" in code and "'Environment'" in code and "'Path'" in code
    assert "HKLM" not in code and "HKEY_LOCAL_MACHINE" not in code and "HKA" not in code  # the user's own, never the machine's
    assert "RegWriteExpandStringValue" in code and "RegQueryStringValue" in code
    assert "usPostUninstall" in code and "ssPostInstall" in code
    assert "RegDeleteValue" not in code  # the whole Path value is never deleted
    assert "setx" not in code.lower()  # setx truncates a long Path


def test_the_look_is_one_marked_block_and_nothing_else_names_the_wizard_style():
    iss = ISS.read_text(encoding="utf-8")
    begins = re.findall(r"(?m)^; ={3,} LOOK: begin", iss)
    ends = re.findall(r"(?m)^; ={3,} LOOK: end", iss)
    assert len(begins) == len(ends) == 1
    block = iss.partition(begins[0])[2].partition(ends[0])[0]
    assert re.search(r"(?m)^WizardStyle=modern dynamic$", block)
    outside = iss.replace(block, "")
    assert not re.search(r"(?im)^\s*(Wizard\w+|SetupIconFile|Disable\w*Page)\s*=", outside)
    assert directives("Setup")["DisableDirPage"] == "yes"  # the folder is fixed whatever look is picked
    for page in ("Welcome", "Dir", "ProgramGroup", "Ready", "Finished"):
        assert re.search(rf"(?m)^Disable{page}Page=", block), page


# ---- the look: Ariel's pick, look C in light and dark (2026-11-27) ------------------------------------------------

@pytest.fixture(scope="module")
def installer_art():
    return load("installer_art")


def test_the_five_pages_of_the_next_next_flow_are_on():
    setup = directives("Setup")
    for page in ("Welcome", "Ready", "Finished"):
        assert setup[f"Disable{page}Page"] == "no", page
    assert setup["DisableProgramGroupPage"] == "yes"
    assert setup["AlwaysShowDirOnReadyPage"] == "yes"  # the Ready page is a summary, not an empty page
    assert "desktopicon" in (PACKAGING / "installer.iss").read_text(encoding="utf-8")  # the Shortcuts page


def test_the_background_is_the_only_picture_in_light_and_dark():
    """One background per mode from the drawn folder, and Inno's own side pictures off in both modes (in dark mode an
    unset ``...DynamicDark`` brings back Inno's built-in box picture, seen on the first build)."""
    setup = directives("Setup")
    assert setup["WizardBackImageFile"] == r"{#ArtDir}\back-light-*.png"
    assert setup["WizardBackImageFileDynamicDark"] == r"{#ArtDir}\back-dark-*.png"
    for name in ("WizardImageFile", "WizardImageFileDynamicDark", "WizardSmallImageFile",
                 "WizardSmallImageFileDynamicDark"):
        assert setup[name] == "", name
    iss = ISS.read_text(encoding="utf-8")
    assert re.search(r"(?im)^#ifndef ArtDir\s*\n\s*#error", iss), "a missing ArtDir must stop the compile"
    build = BUILD_PS1.read_text(encoding="utf-8")
    assert "installer_art.py" in build and '"/DArtDir=$Art"' in build
    assert build.index("installer_art.py") < build.index("/DArtDir=")


def test_the_pictures_come_at_every_size_inno_lists(installer_art):
    """Inno Setup 7.1.1's help, WizardBackImageFile: the area at 100% to 250% display scaling."""
    assert installer_art.SIZES == ((596, 432), (796, 576), (994, 720), (1193, 864), (1272, 922), (1471, 1066),
                                   (1630, 1148))
    assert installer_art.MODES == ("light", "dark")


def test_the_art_script_draws_every_picture_at_its_size(installer_art, tmp_path, qapp):
    from PySide6.QtGui import QImage

    written = installer_art.write_all(tmp_path / "art")
    names = sorted(p.name for p in written)
    assert names == sorted(installer_art.file_name(m, s) for m in installer_art.MODES for s in installer_art.SIZES)
    for path in written:
        image = QImage(str(path))
        width, height = (int(n) for n in path.stem.rsplit("-", 1)[1].split("x"))
        assert (image.width(), image.height()) == (width, height), path.name
    light = QImage(str(tmp_path / "art" / "back-light-596x432.png"))
    dark = QImage(str(tmp_path / "art" / "back-dark-596x432.png"))
    assert light.pixelColor(300, 40).lightness() > 200  # the light picture is light behind the words
    assert dark.pixelColor(300, 40).lightness() < 50  # and the dark one dark


def test_the_faint_shelf_stays_clear_of_the_words_and_the_buttons(installer_art, qapp):
    """The top half (page titles and words) and the buttons' corner are plain background: no bar is drawn there."""
    image = installer_art.draw("dark", (596, 432))
    plain = installer_art.draw("dark", (596, 432))
    assert image == plain  # drawing is the same each time
    width, height = 596, 432
    base = image.pixelColor(width // 2, height // 4)
    for x in range(width // 2, width, 4):
        for y in range(0, int(height * 0.44), 4):
            assert abs(image.pixelColor(x, y).lightness() - base.lightness()) < 12, (x, y)
    for x in range(int(width * 0.78), width - 4, 4):  # Cancel's corner
        for y in range(int(height * 0.88), height - 2, 2):
            colour = image.pixelColor(x, y)
            assert colour.red() - colour.blue() < 30, (x, y)  # no amber bar under the buttons


def sealed_entry_run(tmp_path, entry: Path, program: str, *arguments: str) -> subprocess.CompletedProcess:
    """Run an entry file the way its program starts it, in a child sealed off from the real key and working folder: it
    points at a scratch folder, and the clean-up and every key call stop the child before doing anything. ``uninstall.main``
    is replaced by a recorder, so the real clean-up never runs. It prints the exit code, what ``uninstall.main`` was given,
    and whether Qt or the window's module was loaded."""
    code = ("import runpy, sys\n"
            "from transcript_shelf import credential, uninstall\n"
            "def refuse(*args, **kwargs):\n"
            "    raise SystemExit('the real clean-up or key was reached')\n"
            "uninstall.cleanup = refuse\n"
            "credential.delete = credential.save = credential.load = credential.exists = refuse\n"
            "seen = []\n"
            "uninstall.main = lambda argv: seen.append(argv) or 6\n"
            f"sys.argv = [{program!r}, *{list(arguments)!r}]\n"
            "try:\n"
            f"    runpy.run_path({str(entry)!r}, run_name='__main__')\n"
            "except SystemExit as ended:\n"
            "    print(ended.code, seen, any(name.startswith('PySide6') for name in sys.modules), "
            "'transcript_shelf.app' in sys.modules)\n")
    sealed = {**os.environ, "TRANSCRIPT_SHELF_HOME": str(tmp_path / "home"), "TEMP": str(tmp_path),
              "TMP": str(tmp_path), "LOCALAPPDATA": str(tmp_path / "appdata"), "USERPROFILE": str(tmp_path / "profile")}
    sealed.pop("STUDY_TRANSCRIBER_HOME", None)  # an override an older build read means nothing here
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                          timeout=60, env=sealed)


def test_the_windowed_programs_entry_hands_cleanup_to_the_uninstall_before_any_window_or_qt(tmp_path):
    """``TranscriptShelf.exe --cleanup`` (what the uninstaller runs) starts at the package's ``__main__.py``: the clean-up is
    handled first, with what follows the flag, and neither Qt nor the window's module is loaded."""
    result = sealed_entry_run(tmp_path, PACKAGE / "__main__.py", "TranscriptShelf.exe", "--cleanup")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "6 [[]] False False"
    result = sealed_entry_run(tmp_path, PACKAGE / "__main__.py", "TranscriptShelf.exe", "--cleanup", "extra")
    assert result.stdout.strip() == "6 [['extra']] False False"  # the uninstall itself refuses anything after the flag


def test_the_console_programs_entry_no_longer_cleans_up(tmp_path):
    """Review finding F6: ``tshelf --cleanup`` typed in a terminal (the install folder is on the person's PATH) must
    never delete the key, the settings, the line and the engine. The command refuses it in plain words, and never reaches
    the clean-up."""
    result = sealed_entry_run(tmp_path, PACKAGING / "cli_entry.py", "tshelf.exe", "--cleanup")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "2 [] False False"
    assert "Installed apps" in result.stderr and "--cleanup" in result.stderr


def test_the_build_script_stops_on_a_failed_step_and_checks_the_inno_version():
    build = BUILD_PS1.read_text(encoding="utf-8")
    assert "$ErrorActionPreference = 'Stop'" in build
    assert "--require-hashes" in build and "--only-binary=:all:" in build
    for name in ("requirements.txt", "requirements-dev.txt", "requirements-build.txt"):
        assert name in build
    assert "ISCC.exe" in build
    # Inno's programs carry no version resource and ISCC's banner prints none (seen on 7.1.1), so the compiler's own
    # version is checked inside the script: anything but 7.1.x stops the compile.
    iss = ISS.read_text(encoding="utf-8")
    assert re.search(r"(?m)^#if Ver < EncodeVer\(7, 1, 0\) \|\| Ver >= EncodeVer\(7, 2, 0\)\s*\n\s*#error", iss)
    assert "VersionInfo.FileVersion" not in build and "'/?'" not in build
    assert "Get-FileHash" in build and "SHA256" in build
    assert "LASTEXITCODE" in build  # every program's exit code is read


def test_the_spec_builds_two_programs_sharing_one_folder():
    spec = SPEC.read_text(encoding="utf-8")
    assert len(re.findall(r"(?m)^\w+ = EXE\(", spec)) == 2
    assert re.search(r"name='TranscriptShelf'", spec) and re.search(r"name='tshelf'", spec)
    assert len(re.findall(r"console=False", spec)) == 1 and len(re.findall(r"console=True", spec)) == 1
    assert len(re.findall(r"(?m)^\w+ = COLLECT\(", spec)) == 1  # one folder, one _internal
    assert "contents_directory='_internal'" in spec
    assert "bundle_files" in spec and "version_info" in spec
    assert "upx=False" in spec.replace(" ", "") or "upx=False" in spec


def test_both_programs_and_the_installer_carry_the_drawn_icon():
    """build.ps1 draws the icon file once (app_icon.py) before PyInstaller and hands that one file to the spec (after
    PyInstaller's ``--``) and to Inno Setup, so the programs and the installer can never show different marks."""
    build = BUILD_PS1.read_text(encoding="utf-8")
    assert "app_icon.py" in build and build.index("app_icon.py") < build.index("'-m', 'PyInstaller'")
    assert re.search(r"transcriber\.spec'\), '--', '--icon', \$Icon\)", build)
    assert '"/DIconFile=$Icon"' in build
    spec = SPEC.read_text(encoding="utf-8")
    assert len(re.findall(r"(?m)^\s+icon=str\(ICON\),$", spec)) == 2  # both programs
    assert "required=True" in spec and "--icon" in spec  # a spec run without the icon stops
    assert directives("Setup")["SetupIconFile"] == "{#IconFile}"
    assert re.search(r"(?im)^#ifndef IconFile\s*\n\s*#error", ISS.read_text(encoding="utf-8"))


def test_the_smoke_check_reads_the_bundle_and_stops_on_a_file_left_out(bundle_files, tmp_path):
    """The smoke note's marker comes from the built bundle, and a package file missing there stops the build."""
    smoke = load("smoke_note")
    bundle = tmp_path / "TranscriptShelf"
    fake_bundle(bundle_files, bundle / "_internal")
    assert smoke.missing_from_bundle(bundle) == []
    marker = bundle / "_internal" / "transcript_shelf" / "scaffold" / "study-transcriber-repo.txt"
    # Bytes only the bundle's copy has, so a smoke note that read the package's own marker instead would show it.
    marker.write_bytes(marker.read_bytes() + b"bundled copy\n")
    assert resources.path("scaffold/study-transcriber-repo.txt").read_bytes() != marker.read_bytes()
    rel = smoke.make(tmp_path / "smoke", bundle)
    assert (tmp_path / "smoke" / rel).is_file()
    assert (tmp_path / "smoke" / ".study-transcriber-repo").read_bytes() == marker.read_bytes()
    marker.unlink()
    assert smoke.missing_from_bundle(bundle) == ["transcript_shelf/scaffold/study-transcriber-repo.txt"]
    with pytest.raises(SystemExit, match="missing package files"):
        smoke.make(tmp_path / "smoke2", bundle)
    assert "$Smoke, $Bundle)" in BUILD_PS1.read_text(encoding="utf-8")


def test_a_push_never_cancels_the_pull_request_run_that_builds_the_installer():
    ci = CI.read_text(encoding="utf-8")
    group = re.search(r"(?m)^concurrency:\s*\n\s+group: (.+)$", ci).group(1)
    # The event and the ref stay in the group (a push never shares one with a pull request or tag run); only a push to main
    # takes its run's own number in place of the ref, so a later push never cancels the run a release will look for.
    assert group.strip() == ("${{ github.workflow }}-${{ github.event_name }}-"
                             "${{ github.ref == 'refs/heads/main' && github.run_id || github.ref }}")
    # The build script runs the smoke check; a second copy in CI drifted once already (it lost the bundle argument).
    assert "smoke_note.py" not in ci


def test_ci_builds_the_installer_on_main_pull_requests_and_tags_with_a_pinned_inno():
    ci = CI.read_text(encoding="utf-8")
    build = (CI.parent / "build-installer.yml").read_text(encoding="utf-8")  # the steps live in the reusable build
    assert "innosetup-7.1.1-x64.exe" in build
    assert "8a5a6711c3766a6e5fb74f280ba0e3551e719ce94538d901fdbd1f8f9920b3f0" in build
    assert "refs/tags/" in ci and "github.base_ref == 'main'" in ci and "refs/heads/main" in ci
    assert "upload-artifact" in build and re.search(r"(?<![A-Za-z])tshelf\.exe", build) and " check" in build
