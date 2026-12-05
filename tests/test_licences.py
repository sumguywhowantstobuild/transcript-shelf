"""Plan 3, Task 2: the open-source licence texts inside the installer.

``packaging/licences.py`` reads the built program folder file by file, names the component each file belongs to, and writes
that component's licence text into ``licences\\`` with a ``THIRD-PARTY-NOTICES.txt`` beside it. These tests run it on a small
made-up folder (the rules), on the real registry (every text it names exists and is the one recorded), and, for the Qt
libraries, on a copy of the PySide6 files this environment has. What needs the real bundle (every one of its files
accounted for) runs inside ``packaging/build.ps1``, so a local build and CI's installer job both stop on a miss."""

import hashlib
import importlib.util
import json
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PACKAGING = ROOT / "packaging"
SPEC = PACKAGING / "transcriber.spec"
ISS = PACKAGING / "installer.iss"
BUILD_PS1 = PACKAGING / "build.ps1"
SMOKE_PS1 = PACKAGING / "installer_smoke.ps1"
QT_DLLS_THE_PROBE_NEEDS = ("Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll")


def load_licences() -> types.ModuleType:
    spec = importlib.util.spec_from_file_location("packaging_licences", PACKAGING / "licences.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up by name
    spec.loader.exec_module(module)
    return module


def load_bundle_files() -> types.ModuleType:
    spec = importlib.util.spec_from_file_location("packaging_bundle_files", PACKAGING / "bundle_files.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def lic() -> types.ModuleType:
    return load_licences()


# ---- a small made-up world: two components, a made-up bundle, and a reader that returns made-up texts -------------------

def made_up_components(lic):
    return (
        lic.Component(key="mu-lib", name="Made-up Library", version="1.2.3", licence="MIT", files=("_internal/mu_lib/*.dll",),
                      texts=(lic.Text("vendored", "mu/LICENSE", "LICENSE.txt"),), where="https://mu.invalid/lib"),
        lic.Component(key="mu-font", name="Made-up Font", version="", licence="OFL-1.1", files=("_internal/fonts/*",),
                      modules=("mu_font",), texts=(lic.Text("bundle", "_internal/fonts/OFL.txt", "OFL.txt"),
                                                    lic.Text("statement", "Made-up statement.", "NOTICE.txt"))),
        lic.Component(key="mu-inno", name="Made-up Installer", version="7.1", licence="MIT", installer_only=True,
                      texts=(lic.Text("inno", "license.txt", "license.txt"),)),
    )


def made_up_bundle(root: Path) -> Path:
    bundle = root / "TranscriptShelf"
    for name in ("_internal/mu_lib/one.dll", "_internal/mu_lib/two.dll", "_internal/fonts/Mu-Regular.ttf",
                 "_internal/fonts/OFL.txt"):
        target = bundle / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"MU " + name.encode())
    return bundle


def made_up_reader(text):
    return {"vendored": b"MU vendored text\n", "bundle": b"MU bundle text\n", "inno": b"MU installer text\n"}.get(
        text.kind) or text.ref.encode()


def written_files(bundle: Path) -> set[str]:
    return {path.relative_to(bundle).as_posix() for path in (bundle / "licences").rglob("*") if path.is_file()}


# ---- installer_ships_every_third_party_licence ----------------------------------------------------------------------

def test_installer_ships_every_third_party_licence(lic, tmp_path):
    """Every component the inventory names has its licence texts in ``licences\\<key>\\``, and the notices name each one."""
    bundle = made_up_bundle(tmp_path)
    components = made_up_components(lic)
    written = lic.collect(bundle, components, reader=made_up_reader, installer=True)
    assert len(written) == 4  # the made-up world has exactly four texts: not an empty list that passes
    assert written_files(bundle) == {"licences/mu-lib/LICENSE.txt", "licences/mu-font/OFL.txt", "licences/mu-font/NOTICE.txt",
                                     "licences/mu-inno/license.txt"}
    assert (bundle / "licences" / "mu-lib" / "LICENSE.txt").read_bytes() == b"MU vendored text\n"
    notices = (bundle / lic.NOTICES_NAME).read_text(encoding="utf-8")
    for component in components:
        assert component.name in notices and component.licence in notices
    assert "licences\\mu-lib\\LICENSE.txt" in notices
    lic.verify(bundle, components, installer=True)  # what was written passes its own check


def test_without_the_installer_nothing_of_the_installer_is_written(lic, tmp_path):
    bundle = made_up_bundle(tmp_path)
    lic.collect(bundle, made_up_components(lic), reader=made_up_reader, installer=False)
    assert not (bundle / "licences" / "mu-inno").exists()
    assert "Made-up Installer" not in (bundle / lic.NOTICES_NAME).read_text(encoding="utf-8")
    lic.verify(bundle, made_up_components(lic), installer=False)
    with pytest.raises(lic.LicenceError, match="Made-up Installer"):
        lic.verify(bundle, made_up_components(lic), installer=True)  # an installer is never compiled without its text


def test_a_file_the_inventory_does_not_account_for_fails_the_build_and_names_it(lic, tmp_path):
    """The check can fail: run on the unchanged bundle it passes; with one unknown library added it stops, names the file
    and says what to do; and nothing is left half-written."""
    bundle = made_up_bundle(tmp_path)
    components = made_up_components(lic)
    assert lic.account_for(bundle, components) == {
        "mu-lib": ["_internal/mu_lib/one.dll", "_internal/mu_lib/two.dll"],
        "mu-font": ["_internal/fonts/Mu-Regular.ttf", "_internal/fonts/OFL.txt"]}
    (bundle / "_internal" / "MU-new-library.dll").write_bytes(b"MU new")
    with pytest.raises(lic.LicenceError) as caught:
        lic.collect(bundle, components, reader=made_up_reader, installer=True)
    message = str(caught.value)
    assert "_internal/MU-new-library.dll" in message and "packaging/licences.py" in message
    assert "_internal/mu_lib/one.dll" not in message  # only what is not accounted for is named
    assert not (bundle / "licences").exists() and not (bundle / lic.NOTICES_NAME).exists()


def test_every_unaccounted_file_is_named_not_only_the_first(lic, tmp_path):
    bundle = made_up_bundle(tmp_path)
    for name in ("a.dll", "sub/b.pyd", "c.txt"):
        (bundle / "_internal" / name).parent.mkdir(parents=True, exist_ok=True)
        (bundle / "_internal" / name).write_bytes(b"MU")
    with pytest.raises(lic.LicenceError) as caught:
        lic.account_for(bundle, made_up_components(lic))
    assert all(f"_internal/{name}" in str(caught.value) for name in ("a.dll", "sub/b.pyd", "c.txt"))


def test_a_component_that_matches_no_file_fails_so_a_stale_licence_never_ships(lic, tmp_path):
    bundle = made_up_bundle(tmp_path)
    for path in (bundle / "_internal" / "mu_lib").iterdir():
        path.unlink()
    with pytest.raises(lic.LicenceError, match="Made-up Library.*no file"):
        lic.account_for(bundle, made_up_components(lic))


def test_a_file_two_components_claim_fails(lic, tmp_path):
    bundle = made_up_bundle(tmp_path)
    twice = (*made_up_components(lic), lic.Component(key="mu-other", name="Made-up Other", version="", licence="MIT",
                                                       files=("_internal/mu_lib/one.dll",),
                                                       texts=(lic.Text("statement", "x", "NOTICE.txt"),)))
    with pytest.raises(lic.LicenceError, match=r"_internal/mu_lib/one\.dll.*Made-up Library.*Made-up Other"):
        lic.account_for(bundle, twice)


def test_matching_ignores_capitals_in_file_names(lic, tmp_path):
    """Windows file names have no case: the build folder's ``MSVCP140.dll`` and a registry line ``msvcp140.dll`` are one file."""
    bundle = made_up_bundle(tmp_path)
    (bundle / "_internal" / "mu_lib" / "UPPER.DLL").write_bytes(b"MU")
    assert "_internal/mu_lib/UPPER.DLL" in lic.account_for(bundle, made_up_components(lic))["mu-lib"]


def test_the_licence_files_the_collector_wrote_are_not_inventory_on_a_second_run(lic, tmp_path):
    bundle = made_up_bundle(tmp_path)
    components = made_up_components(lic)
    first = lic.collect(bundle, components, reader=made_up_reader, installer=True)
    second = lic.collect(bundle, components, reader=made_up_reader, installer=True)
    assert len(first) == 4  # two empty lists would compare equal
    assert first == second


def test_a_missing_licence_source_fails_and_names_it(lic, tmp_path):
    bundle = made_up_bundle(tmp_path)

    def reader(text):
        if text.kind == "vendored":
            raise lic.LicenceError("the licence text mu/LICENSE is not in packaging/licence_texts")
        return b"MU"

    with pytest.raises(lic.LicenceError, match="mu/LICENSE"):
        lic.collect(bundle, made_up_components(lic), reader=reader, installer=True)
    assert not (bundle / "licences").exists()


def test_an_empty_licence_text_fails(lic, tmp_path):
    bundle = made_up_bundle(tmp_path)
    with pytest.raises(lic.LicenceError, match="Made-up Library.*empty"):
        lic.collect(bundle, made_up_components(lic), reader=lambda text: b" \n", installer=True)


def test_verify_fails_on_a_missing_an_empty_or_a_changed_licence_file(lic, tmp_path):
    bundle = made_up_bundle(tmp_path)
    components = made_up_components(lic)
    lic.collect(bundle, components, reader=made_up_reader, installer=True)
    lic.verify(bundle, components, installer=True)  # unchanged: passes
    target = bundle / "licences" / "mu-lib" / "LICENSE.txt"
    target.write_bytes(b"")
    with pytest.raises(lic.LicenceError, match=r"mu-lib.LICENSE\.txt"):
        lic.verify(bundle, components, installer=True)
    target.unlink()
    with pytest.raises(lic.LicenceError, match=r"mu-lib.LICENSE\.txt"):
        lic.verify(bundle, components, installer=True)
    lic.collect(bundle, components, reader=made_up_reader, installer=True)
    (bundle / lic.NOTICES_NAME).unlink()
    with pytest.raises(lic.LicenceError, match="THIRD-PARTY-NOTICES"):
        lic.verify(bundle, components, installer=True)


def test_verify_fails_when_the_bundle_gained_a_file_after_the_texts_were_written(lic, tmp_path):
    bundle = made_up_bundle(tmp_path)
    components = made_up_components(lic)
    lic.collect(bundle, components, reader=made_up_reader, installer=True)
    (bundle / "_internal" / "MU-late.dll").write_bytes(b"MU")
    with pytest.raises(lic.LicenceError, match="MU-late.dll"):
        lic.verify(bundle, components, installer=True)


# ---- versions that move ---------------------------------------------------------------------------------------------------

def test_a_version_that_moved_stops_the_build_in_plain_words(lic):
    pinned = (lic.Component(key="mu-qt", name="Made-up Qt", version="6.12.0", licence="LGPL-3.0-only", dists=("MU-Qt", "mu-shiboken"),
                            texts=(lic.Text("statement", "x", "NOTICE.txt"),)),)
    installed = {"MU-Qt": "6.12.0", "mu-shiboken": "6.12.0"}
    lic.check_versions(pinned, installed.get)  # the pinned versions: passes
    installed["MU-Qt"] = "6.12.1"
    with pytest.raises(lic.LicenceError) as caught:
        lic.check_versions(pinned, installed.get)
    message = str(caught.value)
    assert "MU-Qt" in message and "6.12.1" in message and "6.12.0" in message and "packaging/licences.py" in message
    installed.pop("MU-Qt")
    with pytest.raises(lic.LicenceError, match="MU-Qt is not installed"):
        lic.check_versions(pinned, installed.get)


def test_the_registrys_versions_are_the_ones_the_requirements_files_pin(lic):
    """The first failing signal when PySide6 moves is the requirements file; the registry has to move with it."""
    def pins(name: str) -> dict[str, str]:
        found = {}
        for line in (ROOT / name).read_text(encoding="utf-8").splitlines():
            match = re.match(r"^([A-Za-z0-9_.-]+)==([0-9][^\s\\;]*)", line)
            if match:
                found[match.group(1).lower().replace("_", "-")] = match.group(2)
        return found

    pinned = {**pins("requirements.txt"), **pins("requirements-build.txt")}
    seen = 0
    for component in lic.COMPONENTS:
        for dist in component.dists:
            assert pinned[dist.lower().replace("_", "-")] == component.version, (component.name, dist)
            seen += 1
    assert seen >= 4  # PySide6, shiboken6, PyYAML, PyInstaller


# ---- a file that says something other than the notice does ---------------------------------------------------------------

def test_a_file_that_no_longer_says_what_the_notice_says_fails(lic, tmp_path):
    bundle = made_up_bundle(tmp_path)
    components = (lic.Component(key="mu-gl", name="Made-up GL", version="1", licence="MIT", files=("_internal/mu_lib/*.dll",),
                                markers=(("_internal/mu_lib/one.dll", b"MU _internal/mu_lib/one.dll"),),
                                texts=(lic.Text("statement", "x", "NOTICE.txt"),)),
                  *made_up_components(lic)[1:2])
    lic.account_for(bundle, components)
    lic.check_markers(bundle, components)  # the file says it: passes
    (bundle / "_internal" / "mu_lib" / "one.dll").write_bytes(b"something else")
    with pytest.raises(lic.LicenceError, match=r"one\.dll.*Made-up GL"):
        lic.check_markers(bundle, components)


# ---- the Python parts inside the executable --------------------------------------------------------------------------------

def test_the_python_modules_in_the_executable_are_accounted_for_too(lic):
    components = made_up_components(lic)
    stdlib = frozenset({"json", "os"})
    python = lic.Component(key="mu-python", name="Made-up Python", version="", licence="PSF", stdlib=True,
                           texts=(lic.Text("statement", "x", "NOTICE.txt"),))
    everything = (*components, python)
    found = lic.account_for_modules(["json", "os.path", "mu_font", "mu_font.sub"], everything, stdlib)
    assert found == {"mu-python": ["json", "os"], "mu-font": ["mu_font"]}
    with pytest.raises(lic.LicenceError) as caught:
        lic.account_for_modules(["json", "MU_unknown_package.sub", "yaml"], everything, stdlib)
    assert "MU_unknown_package" in str(caught.value) and "yaml" in str(caught.value)
    assert lic.account_for_modules([], everything, stdlib) == {}


# ---- excerpts from a longer licence file ---------------------------------------------------------------------------------

def test_an_excerpt_is_cut_between_two_markers_and_a_missing_marker_fails(lic):
    data = b"head\nSTART one\nbody\nEND two\ntail\n"
    assert lic.excerpt(data, ("START", "END"), "x") == b"START one\nbody\n"
    with pytest.raises(lic.LicenceError, match="START"):
        lic.excerpt(b"nothing here", ("START", "END"), "x")
    with pytest.raises(lic.LicenceError, match="END"):
        lic.excerpt(b"START only", ("START", "END"), "x")


# ---- the real texts: read from where they came from, and compared with what was recorded ----------------------------------

def test_every_vendored_text_is_where_the_registry_says_with_the_hash_it_records(lic):
    rows = lic.VENDORED
    assert len(rows) >= 40  # Qt's own and its third-party texts, Python's incorporated-software page, libyaml, Mesa, LLVM
    assert len({row[0] for row in rows}) == len(rows) and len({row[1] for row in rows}) == len(rows)
    for destination, url, digest in rows:
        assert url.startswith("https://") and re.fullmatch(r"[0-9a-f]{64}", digest), destination
        path = lic.TEXTS_DIR / destination
        assert path.is_file(), f"{destination} is not in packaging/licence_texts"
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest, destination
    on_disk = {path.relative_to(lic.TEXTS_DIR).as_posix() for path in lic.TEXTS_DIR.rglob("*") if path.is_file()}
    assert on_disk == {row[0] for row in rows}, "a file in licence_texts that the registry does not list (or the reverse)"


def test_the_vendored_hash_check_fires_on_a_changed_file(lic, tmp_path):
    changed = tmp_path / "texts"
    destination, url, digest = lic.VENDORED[0]
    (changed / destination).parent.mkdir(parents=True)
    (changed / destination).write_bytes((lic.TEXTS_DIR / destination).read_bytes() + b"changed")
    sources = lic.Sources(repo_root=ROOT, bundle=tmp_path, python_home=Path(sys.base_prefix), inno_dir=None, texts_dir=changed)
    with pytest.raises(lic.LicenceError, match="changed"):
        lic.default_reader(sources)(lic.Text("vendored", destination, "x", sha256=""))
    with pytest.raises(lic.LicenceError, match="changed"):
        lic.default_reader(sources)(lic.Text("vendored", destination, "x"))


def test_the_registry_is_well_formed(lic):
    keys = [component.key for component in lic.COMPONENTS]
    assert len(set(keys)) == len(keys) and len(keys) >= 15
    vendored = {row[0] for row in lic.VENDORED}
    for component in lic.COMPONENTS:
        assert re.fullmatch(r"[a-z0-9-]+", component.key), component.key
        assert component.name and component.licence and component.texts, component.key
        names = [text.name for text in component.texts]
        assert len(set(names)) == len(names), component.key
        assert component.files or component.modules or component.installer_only or component.stdlib, component.key
        for text in component.texts:
            assert text.kind in ("dist", "python", "inno", "bundle", "repo", "vendored", "statement"), text
            assert text.name and not text.name.startswith("/") and ".." not in text.name
            if text.kind == "vendored":
                assert text.ref in vendored, f"{component.key}: {text.ref} is not a recorded vendored text"
            if text.kind == "dist":
                assert re.fullmatch(r"[0-9a-f]{64}", text.sha256), f"{component.key}: an installed licence text carries its hash"
    used = {text.ref for component in lic.COMPONENTS for text in component.texts if text.kind == "vendored"}
    assert vendored - used == set(), "a vendored text no component uses"


def fake_bundle_for(lic, root: Path) -> Path:
    """One made-up file for every file pattern of the real registry (a star becomes the letter x)."""
    bundle = root / "TranscriptShelf"
    for component in lic.COMPONENTS:
        for pattern in component.files:
            target = bundle / pattern.replace("*", "x").replace("?", "x")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"MU")
    return bundle


def stub_installed_texts(lic):
    """The real reader for what sits in this repository, and made-up bytes for what only the build machine has."""
    sources = lic.Sources(repo_root=ROOT, bundle=ROOT, python_home=ROOT, inno_dir=None, texts_dir=lic.TEXTS_DIR)
    real = lic.default_reader(sources)

    def read(text):
        if text.kind in ("vendored", "repo"):
            return real(text)
        if text.kind == "python" and text.between:
            return b"".join(marker.encode() + b"\nMU\n" for marker in text.between)
        return b"MU text of " + text.ref.encode() + b"\n"
    return read


def test_the_real_registry_writes_a_text_for_every_component_it_names(lic, tmp_path):
    bundle = fake_bundle_for(lic, tmp_path)
    written = lic.collect(bundle, lic.COMPONENTS, reader=stub_installed_texts(lic), installer=True)
    assert len(written) >= 60
    for component in lic.COMPONENTS:
        assert (bundle / "licences" / component.key).is_dir(), component.key
    lic.verify(bundle, lic.COMPONENTS, installer=True)
    assert (bundle / "licences" / "transcript-shelf" / "LICENSE.txt").read_bytes() == (ROOT / "LICENSE").read_bytes()
    assert (bundle / "licences" / "qt-pyside6" / "LGPL-3.0-only.txt").stat().st_size > 5000
    assert (bundle / "licences" / "qt-pyside6" / "GPL-3.0-only.txt").stat().st_size > 30000


def test_the_licence_a_dist_info_carries_is_read_from_the_installed_package_and_pinned(lic, tmp_path):
    """The text comes from the package as installed (the wheel's own file), and its hash is checked: a package that changes
    its licence text between two pins stops the build until someone reads it."""
    import importlib.metadata

    info = tmp_path / "MU_Dist-1.0.dist-info"
    (info / "licenses").mkdir(parents=True)
    (info / "METADATA").write_text("Metadata-Version: 2.4\nName: MU-Dist\nVersion: 1.0\n", encoding="utf-8")
    (info / "licenses" / "LICENSE").write_bytes(b"MU licence text\n")
    (info / "RECORD").write_text("MU_Dist-1.0.dist-info/licenses/LICENSE,,\nMU_Dist-1.0.dist-info/METADATA,,\n", encoding="utf-8")
    sources = lic.Sources(repo_root=ROOT, bundle=tmp_path, python_home=Path(sys.base_prefix), inno_dir=None, texts_dir=lic.TEXTS_DIR,
                          distribution=lambda name: importlib.metadata.PathDistribution(info))
    reader = lic.default_reader(sources)
    good = hashlib.sha256(b"MU licence text\n").hexdigest()
    assert reader(lic.Text("dist", "MU-Dist:licenses/LICENSE", "LICENSE", sha256=good)) == b"MU licence text\n"
    with pytest.raises(lic.LicenceError, match=r"licenses/LICENSE.*changed"):
        reader(lic.Text("dist", "MU-Dist:licenses/LICENSE", "LICENSE", sha256="0" * 64))
    with pytest.raises(lic.LicenceError, match="no file"):
        reader(lic.Text("dist", "MU-Dist:licenses/NOPE", "LICENSE", sha256=good))


def test_pythons_own_licence_file_and_the_inno_setup_licence_are_read_from_their_installs(lic, tmp_path):
    python_home = tmp_path / "python"
    python_home.mkdir()
    inno = tmp_path / "inno"
    inno.mkdir()
    sources = lic.Sources(repo_root=ROOT, bundle=tmp_path, python_home=python_home, inno_dir=inno, texts_dir=lic.TEXTS_DIR)
    reader = lic.default_reader(sources)
    with pytest.raises(lic.LicenceError, match="LICENSE.txt"):
        reader(lic.Text("python", "LICENSE.txt", "LICENSE.txt"))
    (python_home / "LICENSE.txt").write_bytes(b"MU python licence\n")
    (inno / "license.txt").write_bytes(b"MU inno licence\n")
    assert reader(lic.Text("python", "LICENSE.txt", "LICENSE.txt")) == b"MU python licence\n"
    assert reader(lic.Text("inno", "license.txt", "license.txt")) == b"MU inno licence\n"
    without = lic.Sources(repo_root=ROOT, bundle=tmp_path, python_home=python_home, inno_dir=None, texts_dir=lic.TEXTS_DIR)
    with pytest.raises(lic.LicenceError, match="Inno Setup"):
        lic.default_reader(without)(lic.Text("inno", "license.txt", "license.txt"))


def test_the_real_python_licence_file_has_the_sections_the_registry_cuts_from_it(lic):
    """Run against the Python this test runs on: each excerpt's two markers are in its LICENSE.txt, in order."""
    data = (Path(sys.base_prefix) / "LICENSE.txt").read_bytes()
    seen = 0
    for component in lic.COMPONENTS:
        for text in component.texts:
            if text.kind == "python" and text.between:
                cut = lic.excerpt(data, text.between, f"{component.name}")
                assert len(cut) > 200, component.name
                seen += 1
    assert seen >= 5  # bzip2, libffi, zstd, OpenSSL (Apache-2.0), the Microsoft runtime terms


def test_the_ibm_plex_licence_is_the_one_in_the_bundles_own_fonts_folder(lic):
    texts = {text.ref for component in lic.COMPONENTS if component.key == "ibm-plex" for text in component.texts}
    assert texts == {"_internal/transcript_shelf/fonts/OFL.txt"}
    assert (ROOT / "src" / "transcript_shelf" / "fonts" / "OFL.txt").is_file()  # the file bundle_files.py puts there


# ---- the notices ---------------------------------------------------------------------------------------------------------

def real_notices(lic) -> str:
    return lic.render_notices(lic.COMPONENTS, python_version="3.14.10", installer=True)


def test_notices_say_where_the_qt_source_is(lic):
    text = real_notices(lic)
    flat = " ".join(text.split())
    assert "PySide6 6.12.0" in flat and "Qt 6.12.0" in flat and "LGPL" in flat
    # The matching source for the shipped versions, at the project's own address for that version.
    assert "https://code.qt.io/cgit/pyside/pyside-setup.git/tag/?h=v6.12.0" in text
    assert "https://download.qt.io/archive/qt/6.12/6.12.0/single/qt-everywhere-src-6.12.0.tar.xz" in text
    assert "https://github.com/qt/qtbase/tree/v6.12.0" in text
    # What the person may do with the libraries: they are separate files, and a changed copy is used.
    assert "_internal\\PySide6" in text and "replace" in flat.lower()
    # PySide6's and shiboken6's Python files are plain files in those folders too (not packed into the programs' archive).
    assert "Python files" in flat and "plain .py files" in flat and "never packed" in flat
    assert "v6.12.1" not in text and "6.12.1" not in text  # nothing about a version that is not the shipped one


def test_the_qt_source_addresses_follow_the_pinned_version(lic):
    qt = next(component for component in lic.COMPONENTS if component.key == "qt-pyside6")
    assert qt.version == "6.12.0"
    moved = lic.Component(**{**qt.__dict__, "version": "6.12.1"})
    text = lic.render_notices((moved,), python_version="3.14.10", installer=False)
    assert "tag/?h=v6.12.1" in text and "qt-everywhere-src-6.12.1.tar.xz" in text and "6.12.0" not in text


def test_notices_name_the_engine_as_downloaded_not_shipped(lic):
    text = real_notices(lic)
    section = text.partition("NOT PART OF THE INSTALLER")[2]
    assert section, "the notices have a section for what the person downloads or installs"
    flat = " ".join(section.split())
    assert "not in the installer" in flat.lower() and "downloaded" in flat.lower()
    # Each program and its licence, as read at its own source (PyPI, the winget manifests, the projects' LICENSE files).
    expected = {"faster-whisper": "MIT", "CTranslate2": "MIT", "FFmpeg": "GPL-3.0", "yt-dlp": "Unlicense", "Git": "GPL-2.0",
                "Deno": "MIT"}
    for name, licence in expected.items():
        paragraph = next((block for block in re.split(r"\n\s*\n", section) if name in block), "")
        assert licence in paragraph, f"{name} is named with {licence}"
    # The packages of the engine are the ones its requirements file names; none of them is in the bundle.
    engine_in = (ROOT / "src" / "transcript_shelf" / "engine" / "requirements-engine.in").read_text(encoding="utf-8")
    names = re.findall(r"(?m)^([A-Za-z0-9_.-]+)==", engine_in)
    assert len(names) == 2
    for name in names:
        assert name.lower() in flat.lower()
    shipped = {name for component in lic.COMPONENTS for name in (component.key, component.name.lower())}
    assert not any("whisper" in name or "ctranslate" in name or "ffmpeg" in name or "yt-dlp" in name for name in shipped)


def test_the_notices_name_every_component_with_its_licence_and_where_its_texts_are(lic):
    text = real_notices(lic)
    for component in lic.COMPONENTS:
        assert component.name in text, component.name
        assert component.licence in text, component.name
        for item in component.texts:
            folder, _, name = item.name.rpartition("/")
            where = f"licences\\{component.key}\\" + (folder.replace("/", "\\") + "\\" if folder else "")
            assert where in text and name in text, (component.name, item.name)
            if not folder:
                assert where + name in text, (component.name, item.name)  # a loose text is named with its whole path
    without = lic.render_notices(lic.COMPONENTS, python_version="3.14.10", installer=False)
    assert "Inno Setup" not in without and "Inno Setup" in text


def test_the_microsoft_runtime_and_the_software_opengl_library_are_named(lic):
    flat = " ".join(real_notices(lic).split())
    assert "VCRUNTIME140" in flat.upper() and "MSVCP140" in flat.upper()
    assert "Mesa 11.2.2" in flat and "LLVM 3.6.2" in flat and "opengl32sw.dll" in flat


# ---- the Qt libraries stay replaceable files -----------------------------------------------------------------------------

def test_qt_libraries_stay_replaceable_files_in_the_spec():
    """Both programs are built without their binaries (``exclude_binaries=True``) and the one COLLECT carries them, so the Qt
    libraries land as separate files in ``_internal``: nothing is packed into an executable."""
    spec = SPEC.read_text(encoding="utf-8")
    assert len(re.findall(r"exclude_binaries=True", spec)) == 2
    assert "onefile" not in spec.lower().replace("one onedir folder", "")
    collect = re.search(r"(?s)^collected = COLLECT\((.*?)^\)", spec, re.M).group(1)
    assert "analysis.binaries" in collect
    for call in re.findall(r"(?s)^\w+ = EXE\((.*?)^\)", spec, re.M):
        assert "analysis.binaries" not in call and "analysis.datas" not in call
    # PySide6's and shiboken6's own Python files (LGPL parts too) are collected as plain files, not packed in the archive.
    mode = re.search(r"module_collection_mode=\{([^}]*)\}", spec)
    assert mode and re.search(r"[\"']PySide6[\"']\s*:\s*[\"']py[\"']", mode.group(1))
    assert re.search(r"[\"']shiboken6[\"']\s*:\s*[\"']py[\"']", mode.group(1))


def qt_bundle(root: Path) -> Path:
    bundle = root / "TranscriptShelf"
    for name in ("TranscriptShelf.exe", "tshelf.exe", "_internal/PySide6/Qt6Core.dll", "_internal/PySide6/Qt6Gui.dll",
                 "_internal/PySide6/Qt6Widgets.dll", "_internal/PySide6/plugins/platforms/qwindows.dll",
                 "_internal/PySide6/QtCore.pyd", "_internal/PySide6/__init__.py", "_internal/shiboken6/__init__.py"):
        target = bundle / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"MU " + name.encode())
    return bundle


def test_qt_libraries_stay_replaceable_files(lic, tmp_path):
    """On a built folder: every Qt library and plugin is a file under ``_internal\\PySide6``, and the archives inside the two
    executables hold none of them. The check fires on each wrong shape."""
    bundle = qt_bundle(tmp_path)
    assert lic.qt_replaceable(bundle, embedded={"TranscriptShelf.exe": ["PYZ.pyz", "pyiboot01_bootstrap", "pyi_rth_pyside6"],
                                                "tshelf.exe": ["PYZ.pyz", "pyi_rth_pyside6"]}) == [
        "_internal/PySide6/Qt6Core.dll", "_internal/PySide6/Qt6Gui.dll", "_internal/PySide6/Qt6Widgets.dll",
        "_internal/PySide6/QtCore.pyd", "_internal/PySide6/plugins/platforms/qwindows.dll"]
    with pytest.raises(lic.LicenceError, match=r"TranscriptShelf\.exe.*Qt6Core\.dll"):  # packed into an executable
        lic.qt_replaceable(bundle, embedded={"TranscriptShelf.exe": ["PYZ.pyz", "PySide6/Qt6Core.dll"], "tshelf.exe": []})
    # PySide6's Python code packed into the executables' archive is as wrong as a packed library.
    with pytest.raises(lic.LicenceError, match=r"PySide6\.QtCore.*archive"):
        lic.qt_replaceable(bundle, embedded={"TranscriptShelf.exe": [], "tshelf.exe": []}, modules=["json", "PySide6.QtCore"])
    assert lic.qt_replaceable(bundle, embedded={"TranscriptShelf.exe": [], "tshelf.exe": []}, modules=["json", "yaml"])
    init = bundle / "_internal" / "PySide6" / "__init__.py"  # the Python file that is not a file any more
    init.unlink()
    with pytest.raises(lic.LicenceError, match=r"PySide6/__init__\.py"):
        lic.qt_replaceable(bundle, embedded={"TranscriptShelf.exe": [], "tshelf.exe": []})
    init.write_bytes(b"MU")
    (bundle / "_internal" / "PySide6" / "Qt6Gui.dll").unlink()  # a library that is not a file any more
    with pytest.raises(lic.LicenceError, match="Qt6Gui.dll"):
        lic.qt_replaceable(bundle, embedded={"TranscriptShelf.exe": [], "tshelf.exe": []})
    empty = tmp_path / "empty"
    (empty / "_internal").mkdir(parents=True)
    with pytest.raises(lic.LicenceError, match="no Qt"):  # a check that found nothing proves nothing
        lic.qt_replaceable(empty, embedded={})


# ---- a_replaced_qt_library_is_loaded -------------------------------------------------------------------------------------

def pyside_folder() -> Path | None:
    spec = importlib.util.find_spec("PySide6")
    return Path(next(iter(spec.submodule_search_locations))) if spec and spec.submodule_search_locations else None


@pytest.fixture(scope="module")
def made_up_internal(tmp_path_factory) -> Path:
    """A ``_internal`` folder with the same layout PyInstaller gives the Qt files, made from the PySide6 this environment has
    (with the wheels' own Python files too: the spec collects them as plain files)."""
    import shutil

    wheel = pyside_folder()
    if wheel is None:
        pytest.skip("PySide6 is not installed here")
    shiboken = wheel.parent / "shiboken6"
    internal = tmp_path_factory.mktemp("internal") / "_internal"
    (internal / "PySide6" / "plugins" / "platforms").mkdir(parents=True)
    (internal / "shiboken6").mkdir()
    for name in (*QT_DLLS_THE_PROBE_NEEDS, "QtCore.pyd", "QtGui.pyd", "QtWidgets.pyd", "pyside6.abi3.dll"):
        shutil.copy2(wheel / name, internal / "PySide6" / name)
    for path in wheel.glob("[Mm][Ss][Vv][Cc][Pp]140*.dll"):
        shutil.copy2(path, internal / "PySide6" / path.name)
    for path in wheel.glob("[Vv][Cc][Rr][Uu][Nn][Tt][Ii][Mm][Ee]140*.dll"):
        shutil.copy2(path, internal / "PySide6" / path.name)
    shutil.copy2(wheel / "plugins" / "platforms" / "qoffscreen.dll", internal / "PySide6" / "plugins" / "platforms")
    for name in ("Shiboken.pyd", "shiboken6.abi3.dll"):
        shutil.copy2(shiboken / name, internal / "shiboken6" / name)
    for path in shiboken.glob("[Mm][Ss][Vv][Cc][Pp]140*.dll"):
        shutil.copy2(path, internal / "shiboken6" / path.name)
    for path in shiboken.glob("[Vv][Cc][Rr][Uu][Nn][Tt][Ii][Mm][Ee]140*.dll"):
        shutil.copy2(path, internal / "shiboken6" / path.name)
    for package, source in (("PySide6", wheel), ("shiboken6", shiboken)):  # what the spec collects: each package's __init__.py
        shutil.copy2(source / "__init__.py", internal / package / "__init__.py")
    return internal


def test_a_replaced_qt_library_is_loaded(lic, made_up_internal, tmp_path):
    """The Qt library in the bundle's folder is the one the program loads: a copy of the folder first starts (Qt reports its
    version and draws a widget), then with ``Qt6Core.dll`` overwritten by something that is not a library it stops, and then with
    the same version's copy from the PySide6 wheel in its place it starts again, loading that very file."""
    report = lic.qt_swap_check(made_up_internal, tmp_path / "swap", python=sys.executable)
    flat = " ".join(report)
    assert "Qt 6.12.0" in flat and "stopped" in flat and "loaded" in flat
    assert any(line.startswith("starts with its own Qt6Core.dll") for line in report)
    assert any(line.startswith("a Qt6Core.dll that is not a library stops it") for line in report)
    assert any(line.startswith("the wheel's Qt6Core.dll is loaded") for line in report)


def test_the_bundles_qt_files_are_the_wheels_own_and_the_check_fires_on_a_changed_or_a_foreign_file(lic, made_up_internal,
                                                                                                   tmp_path):
    """The notices call the libraries unmodified, as the Qt Company publishes them: every file under PySide6 and shiboken6 is
    compared with the hash in the wheels' RECORD."""
    import shutil

    bundle = tmp_path / "TranscriptShelf"
    shutil.copytree(made_up_internal, bundle / "_internal")
    assert lic.qt_matches_wheels(bundle) >= 12  # the unchanged copy passes, and the check counted what it compared
    core = bundle / "_internal" / "PySide6" / "Qt6Core.dll"
    original = core.read_bytes()
    core.write_bytes(original + b"MU changed")
    with pytest.raises(lic.LicenceError, match=r"PySide6/Qt6Core\.dll is not the file the wheel installed"):
        lic.qt_matches_wheels(bundle)
    core.write_bytes(original)
    init = bundle / "_internal" / "PySide6" / "__init__.py"  # the Python files are compared too
    init_original = init.read_bytes()
    init.write_bytes(init_original + b"# MU changed\n")
    with pytest.raises(lic.LicenceError, match=r"PySide6/__init__\.py is not the file the wheel installed"):
        lic.qt_matches_wheels(bundle)
    init.write_bytes(init_original)
    (bundle / "_internal" / "PySide6" / "MU-foreign.dll").write_bytes(b"MU")
    with pytest.raises(lic.LicenceError, match=r"MU-foreign\.dll is in no wheel"):
        lic.qt_matches_wheels(bundle)
    empty = tmp_path / "empty"
    (empty / "_internal").mkdir(parents=True)
    with pytest.raises(lic.LicenceError, match="nothing can be compared"):
        lic.qt_matches_wheels(empty)


def test_the_swap_check_fires_when_the_wheels_copy_is_not_a_library(lic, made_up_internal, tmp_path, monkeypatch):
    """Mutation: the 'same version's copy' is bad bytes, so the program cannot start and the check must say so."""
    monkeypatch.setattr(lic, "wheel_copy", lambda *args, **kwargs: b"MU not a library")
    with pytest.raises(lic.LicenceError, match="did not start"):
        lic.qt_swap_check(made_up_internal, tmp_path / "swap", python=sys.executable)


def test_the_swap_check_fires_when_the_program_loads_a_copy_from_somewhere_else(lic, made_up_internal, tmp_path, monkeypatch):
    """Mutation: the probe reports a library path outside the folder under test: the check stops."""
    real = lic.run_probe

    def elsewhere(python, internal, work):
        result = real(python, internal, work)
        result["loaded"] = {name: str(Path(sys.base_prefix) / name) for name in result["loaded"]}
        return result

    monkeypatch.setattr(lic, "run_probe", elsewhere)
    with pytest.raises(lic.LicenceError, match="outside"):
        lic.qt_swap_check(made_up_internal, tmp_path / "swap", python=sys.executable)


def test_the_swap_check_needs_a_wheel_file_that_is_the_wheels_own(lic):
    """The 'wheel's copy' is read from the installed package and its hash is compared with the RECORD the wheel carries."""
    wheel = pyside_folder()
    if wheel is None:
        pytest.skip("PySide6 is not installed here")
    data = lic.wheel_copy("PySide6-Essentials", "PySide6/Qt6Core.dll")
    assert data == (wheel / "Qt6Core.dll").read_bytes() and len(data) > 5_000_000
    with pytest.raises(lic.LicenceError, match="no file"):
        lic.wheel_copy("PySide6-Essentials", "PySide6/Qt6Nope.dll")
    with pytest.raises(lic.LicenceError, match="not installed"):
        lic.wheel_copy("MU-not-installed", "PySide6/Qt6Core.dll")


# ---- what the spec, the installer script and the build do ---------------------------------------------------------------

def test_the_spec_leaves_out_openssl_copies_found_on_the_build_machine():
    """PyInstaller's Qt hook takes ``libssl-3-x64.dll`` and ``libcrypto-3-x64.dll`` from any folder on the build machine's PATH
    (a Git for Windows copy was in the first real build). The program uses Qt for local sockets only, and a bundle whose
    files depend on the machine that built it cannot have a fixed licence list."""
    spec = SPEC.read_text(encoding="utf-8")
    assert re.search(r"analysis\.binaries\s*=\s*bundle_files\.without_build_machine_copies\(analysis\.binaries\)", spec)
    assert spec.index("without_build_machine_copies(analysis.binaries)") < spec.index("collected = COLLECT(")
    # The filter itself, on entries shaped like PyInstaller's (name inside the bundle, source file, type).
    bundle_files = load_bundle_files()
    openssl = [("libssl-3-x64.dll", r"C:\Program Files\Git\ucrt64\bin\libssl-3-x64.dll", "BINARY"),
               ("libcrypto-3-x64.dll", r"C:\Program Files\Git\ucrt64\bin\libcrypto-3-x64.dll", "BINARY")]
    assert [entry[0] for entry in bundle_files.without_build_machine_copies(openssl)] == []


def test_the_spec_leaves_out_the_universal_c_runtime_copies_found_on_the_build_machine():
    """CI's runner took ``ucrtbase.dll`` and 42 ``api-ms-win-*.dll`` files from its Windows SDK (run 47468816026), and the
    licence inventory rightly stopped on them. Windows 10 and 11 provide their own, and the program supports Windows 11 only, so
    they are left out and the bundle is the same whichever machine builds it. What Python and the wheels ship stays."""
    bundle_files = load_bundle_files()
    sdk = r"C:\Program Files (x86)\Windows Kits\10\Redist\ucrt\DLLs\x64"
    dropped = [("ucrtbase.dll", sdk + r"\ucrtbase.dll", "BINARY"),
               ("UCRTBASE.DLL", sdk + r"\ucrtbase.dll", "BINARY"),
               ("api-ms-win-crt-stdio-l1-1-0.dll", sdk + r"\api-ms-win-crt-stdio-l1-1-0.dll", "BINARY"),
               ("api-ms-win-core-synch-l1-2-0.dll", sdk + r"\api-ms-win-core-synch-l1-2-0.dll", "BINARY"),
               ("API-MS-WIN-CORE-FILE-L1-1-0.DLL", sdk + r"\x.dll", "BINARY")]
    kept = [("python314.dll", r"C:\Python314\python314.dll", "BINARY"), ("VCRUNTIME140.dll", r"C:\Python314\vcruntime140.dll", "BINARY"),
            ("libcrypto-3.dll", r"C:\Python314\DLLs\libcrypto-3.dll", "BINARY"), ("PySide6/Qt6Core.dll", r"C:\v\Qt6Core.dll", "BINARY"),
            ("_bz2.pyd", r"C:\Python314\DLLs\_bz2.pyd", "EXTENSION"), ("PySide6/QtCore.pyd", r"C:\v\QtCore.pyd", "EXTENSION"),
            ("libffi-8.dll", r"C:\Python314\DLLs\libffi-8.dll", "BINARY")]
    assert bundle_files.without_build_machine_copies(dropped) == []  # a filter that drops nothing proves nothing
    assert bundle_files.without_build_machine_copies(kept) == kept  # and one that drops everything proves nothing either
    assert bundle_files.without_build_machine_copies([*dropped, *kept]) == kept
    assert bundle_files.without_build_machine_copies([]) == []
    # The reason is written where the filter is, and no licence component is added for the runtime.
    assert "Windows provides its own" in (PACKAGING / "bundle_files.py").read_text(encoding="utf-8")
    spec = SPEC.read_text(encoding="utf-8")
    assert "bundle_files.without_build_machine_copies(analysis.binaries)" in spec
    lic = load_licences()
    assert not any("ucrt" in component.key or "universal" in component.name.lower() for component in lic.COMPONENTS)


def test_the_installer_script_refuses_a_bundle_without_the_notices_and_replaces_the_old_licence_folder():
    iss = ISS.read_text(encoding="utf-8")
    assert re.search(r"(?m)^#if !FileExists\(BundleDir \+ \"\\THIRD-PARTY-NOTICES\.txt\"\)\s*\n\s*#error", iss)
    assert re.search(r"(?m)^#if !FileExists\(BundleDir \+ \"\\licences\\inno-setup\\license\.txt\"\)\s*\n\s*#error", iss)
    # The bundle folder is copied whole, so the notices and the folder land in the program folder; an upgrade clears the
    # old folder first, so a text of something that is gone never stays behind.
    assert 'Source: "{#BundleDir}\\*"' in iss and "recursesubdirs" in iss
    lines = [line.strip() for line in iss.partition("[InstallDelete]")[2].partition("[Files]")[0].splitlines()
             if line.strip() and not line.strip().startswith(";")]
    assert lines == ['Type: filesandordirs; Name: "{app}\\_internal"', 'Type: filesandordirs; Name: "{app}\\licences"']


def test_the_build_collects_the_texts_after_pyinstaller_and_before_the_installer_is_compiled():
    build = BUILD_PS1.read_text(encoding="utf-8")
    pyinstaller = build.index("'-m', 'PyInstaller'")
    smoke = build.index("smoke_note.py")
    collect = build.index("'collect'")
    bundle_only = build.index("if ($BundleOnly)")
    compile_step = build.index("Step 'Compile the installer'")
    assert pyinstaller < smoke < collect < bundle_only < compile_step
    assert "licences.py" in build and "'qt-check'" in build and "'verify'" in build
    assert build.index("'qt-check'") < bundle_only  # a bundle-only build runs the Qt checks too
    # Inno Setup's licence text comes from the Inno Setup that compiles the installer, found before the texts are written.
    assert build.index("$Iscc = Find-Iscc") < collect and "'--inno'" in build
    assert re.search(r"qtswap'\)\) \{\s*if \(Test-Path", build)  # the swap check's copy is cleaned with the other build folders


def test_the_installer_smoke_check_finds_the_notices_in_the_installed_folder():
    script = SMOKE_PS1.read_text(encoding="utf-8")
    body = script.partition("function Test-Installed")[2].partition("function New-MadeUpState")[0]
    assert "THIRD-PARTY-NOTICES.txt" in body and "licences" in body
    assert re.search(r"Report 'the third-party notices are installed", body)


def test_the_text_folder_is_kept_byte_for_byte():
    attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert re.search(r"(?m)^packaging/licence_texts/\*\* -text$", attributes)


# ---- the command line the build runs ------------------------------------------------------------------------------------

def run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(PACKAGING / "licences.py"), *args], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=120)


def test_the_command_stops_with_a_plain_message_and_a_failing_exit_code(tmp_path):
    bundle = tmp_path / "TranscriptShelf"
    (bundle / "_internal").mkdir(parents=True)
    (bundle / "_internal" / "MU-unknown.dll").write_bytes(b"MU")
    ran = run_cli("collect", str(bundle))
    assert ran.returncode == 1
    assert "MU-unknown.dll" in ran.stderr and "Traceback" not in ran.stderr
    assert not (bundle / "licences").exists()
    assert run_cli("collect").returncode == 2  # a missing argument is a usage error, never a pass
    assert run_cli("verify", str(tmp_path / "nowhere")).returncode == 1


# ---- fetching and checking the sources -------------------------------------------------------------------------------------

def test_the_source_check_reads_every_address_and_compares_the_bytes(lic, tmp_path):
    served = {url: (lic.TEXTS_DIR / destination).read_bytes() for destination, url, digest in lic.VENDORED}

    def opener(url):
        if url not in served:
            raise OSError(f"HTTP Error 404 for {url}")
        return served[url]

    assert lic.check_sources(lic.VENDORED, opener) == len(lic.VENDORED)
    first = lic.VENDORED[0][1]
    served[first] = served[first] + b"changed upstream"
    with pytest.raises(lic.LicenceError, match="changed") as changed:
        lic.check_sources(lic.VENDORED, opener)
    assert first in str(changed.value)
    del served[first]
    with pytest.raises(lic.LicenceError, match="404") as gone:
        lic.check_sources(lic.VENDORED, opener)
    assert first in str(gone.value)
    with pytest.raises(lic.LicenceError, match="nothing to check"):
        lic.check_sources((), opener)


def test_the_qt_source_addresses_are_requested_and_each_must_answer_200(lic):
    """Review finding 4: the source offer in the notices is checked at its addresses, rendered from the pinned version."""
    qt = next(component for component in lic.COMPONENTS if component.key == "qt-pyside6")
    urls = lic.source_addresses(qt.version)
    assert urls == ("https://code.qt.io/cgit/pyside/pyside-setup.git/tag/?h=v6.12.0",
                    "https://download.qt.io/archive/qt/6.12/6.12.0/single/qt-everywhere-src-6.12.0.tar.xz",
                    "https://github.com/qt/qtbase/tree/v6.12.0")
    assert all(url in real_notices(lic) for url in urls)  # the notice prints the very addresses that are checked
    answers = dict.fromkeys(urls, 200)
    assert lic.check_addresses(urls, answers.__getitem__) == 3
    answers[urls[1]] = 404
    with pytest.raises(lic.LicenceError, match="404") as bad:
        lic.check_addresses(urls, answers.__getitem__)
    assert urls[1] in str(bad.value) and urls[0] not in str(bad.value)

    def unreachable(url):
        raise OSError("no route")

    with pytest.raises(lic.LicenceError, match="no route"):
        lic.check_addresses(urls, unreachable)
    with pytest.raises(lic.LicenceError, match="nothing to check"):
        lic.check_addresses((), answers.__getitem__)


def test_a_python_patch_version_that_moved_stops_the_build(lic, tmp_path):
    """Review finding 3: the vendored Python page is the one for the Python the row names; any other build Python stops."""
    rows = lic.VENDORED
    assert lic.vendored_python_version(rows) == "3.14.10"
    lic.check_python_version("3.14.10", rows)  # the pinned version passes
    with pytest.raises(lic.LicenceError) as caught:
        lic.check_python_version("3.14.11", rows)
    message = str(caught.value)
    assert "3.14.11" in message and "3.14.10" in message and "packaging/licences.py" in message
    bundle = made_up_bundle(tmp_path)
    with pytest.raises(lic.LicenceError, match="3.14.11"):  # collect itself refuses, before it writes anything
        lic.collect(bundle, made_up_components(lic), reader=made_up_reader, installer=True, python_version="3.14.11")
    assert not (bundle / "licences").exists()
    with pytest.raises(lic.LicenceError, match="no Python page"):
        lic.vendored_python_version(())


def test_the_vendored_addresses_name_the_pinned_versions(lic):
    qt = [url for _, url, _ in lic.VENDORED if "qt/qtbase" in url or "qt/qtimageformats" in url]
    assert len(qt) >= 40 and all("/v6.12.0/" in url for url in qt)
    assert any("cpython/v3.14.10/Doc/license.rst" in url for _, url, _ in lic.VENDORED)
    assert any("mesa-11.2.2" in url for _, url, _ in lic.VENDORED)
    assert any("llvmorg-3.6.2" in url for _, url, _ in lic.VENDORED)
    assert any("libyaml/0.2.5" in url for _, url, _ in lic.VENDORED)


def test_the_probe_prints_one_json_line_the_check_can_read(lic, made_up_internal, tmp_path):
    """``run_probe`` is what the swap check calls: one child process, isolated, started from the folder under test."""
    work = tmp_path / "probe"
    lic.copy_internal(made_up_internal, work)
    result = lic.run_probe(sys.executable, work / "_internal", work)
    assert result["qt"] == "6.12.0" and result["grab"] == [120, 40] and result["platform"] == "offscreen"
    assert set(result["loaded"]) == set(QT_DLLS_THE_PROBE_NEEDS)
    assert all(Path(path).is_relative_to(work) for path in result["loaded"].values())
    json.dumps(result)
