"""resources.path: package files found the same way from the source tree and from the PyInstaller bundle."""

import sys
from pathlib import Path

import pytest

from study_transcriber import resources

PACKAGE = Path(resources.__file__).parent


def test_path_in_the_source_tree_is_inside_the_package_folder():
    assert resources.path("engine/requirements-engine.txt") == PACKAGE / "engine" / "requirements-engine.txt"


def test_path_does_not_check_the_file_exists():
    assert resources.path("no/such/file.bin") == PACKAGE / "no" / "such" / "file.bin"


def test_path_in_a_frozen_bundle_is_under_meipass(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert resources.path("engine_helper.py") == tmp_path / "study_transcriber" / "engine_helper.py"


@pytest.mark.parametrize("name", [
    "C:/Windows/system32/x.dll", "C:\\Windows\\x.dll", "/etc/passwd", "\\\\server\\share\\x", "\\rooted", "C:x",
    "../outside.txt", "engine/../../outside.txt", "engine\\..\\outside.txt", "..", "engine/..", "",
])
def test_absolute_or_parent_names_are_refused(name):
    with pytest.raises(ValueError):
        resources.path(name)


def test_requirements_found_through_resources():
    txt = resources.path("engine/requirements-engine.txt")
    source = resources.path("engine/requirements-engine.in")
    assert txt.is_file() and source.is_file()
    assert "--hash=sha256:" in txt.read_text(encoding="utf-8")
    assert "faster-whisper==1.2.1" in source.read_text(encoding="utf-8")
    assert "ctranslate2==4.8.4" in source.read_text(encoding="utf-8")
