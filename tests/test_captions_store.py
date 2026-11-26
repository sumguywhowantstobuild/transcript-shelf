"""The captions store: the engine's ``captions.srt`` kept under ``<working folder>\\captions\\<filing id>.srt``, written through a
temporary file and a move that refuses an existing name, never through a link or junction, and read back only through
``caption_file``. Nothing here reaches outside ``tmp_path``."""

import os
import subprocess
from pathlib import Path

import pytest

from study_transcriber import captions_store, engine_setup
from study_transcriber.captions_store import CAPTIONS_DIR, OWNED_MARKER, caption_file, keep_captions

SRT = "1\n00:00:00,000 --> 00:00:04,000\nHello and welcome.\n\n2\n00:00:04,000 --> 00:00:09,500\nToday we build.\n"
OTHER = "1\n00:00:00,000 --> 00:00:02,000\nA different video.\n"


@pytest.fixture
def home(tmp_path):
    path = tmp_path / "home"
    path.mkdir()
    return path


@pytest.fixture
def srt(tmp_path):
    folder = tmp_path / "runs" / "1-run" / "engine-1"
    folder.mkdir(parents=True)
    path = folder / "captions.srt"
    path.write_bytes(SRT.encode("utf-8"))
    return path


def make_junction(link: Path, target: Path) -> bool:
    """A junction (needs no rights on Windows), else a directory symbolic link; False when neither can be made."""
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
    if made.returncode == 0:
        return True
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        return False
    return True


def make_file_link(link: Path, target: Path, monkeypatch) -> str:
    """A symbolic link to a file ("real"), which needs a right this machine may not give; failing that, a plain copy of the
    target that ``os.path.islink`` is made to report as a link ("stand-in"), which exercises the same refusal."""
    try:
        os.symlink(target, link)
    except OSError:
        link.write_bytes(target.read_bytes() if target.exists() else b"")
        real = os.path.islink
        monkeypatch.setattr(captions_store.os.path, "islink", lambda path: Path(path) == link or real(path))
        return "stand-in"
    return "real"


def names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


# -- the names both halves use ---------------------------------------------------------------------------------------


def test_the_names_are_the_frozen_ones():
    assert CAPTIONS_DIR == "captions"
    assert OWNED_MARKER == engine_setup.OWNED_MARKER == ".study-transcriber-owned"
    assert captions_store.OWNED_MARKER is engine_setup.OWNED_MARKER


# -- keeping --------------------------------------------------------------------------------------------------------


def test_a_kept_file_is_the_engines_bytes_under_the_filing_id_in_a_marked_folder(home, srt):
    assert keep_captions(home, 7, srt) == "kept"
    folder = home / CAPTIONS_DIR
    assert names(folder) == [OWNED_MARKER, "7.srt"]  # the marker and the file: no temporary file left
    assert (folder / "7.srt").read_bytes() == srt.read_bytes() == SRT.encode("utf-8")
    assert (folder / OWNED_MARKER).is_file() and not (folder / OWNED_MARKER).is_symlink()
    assert caption_file(home, 7) == folder / "7.srt"
    assert srt.read_bytes() == SRT.encode("utf-8")  # the run's file is only read


def test_each_filing_id_has_its_own_file_and_one_marker(home, srt, tmp_path):
    other = tmp_path / "other.srt"
    other.write_bytes(OTHER.encode("utf-8"))
    assert keep_captions(home, 1, srt) == "kept"
    assert keep_captions(home, 2, other) == "kept"
    folder = home / CAPTIONS_DIR
    assert names(folder) == [OWNED_MARKER, "1.srt", "2.srt"]
    assert (folder / "1.srt").read_bytes() == SRT.encode("utf-8")
    assert (folder / "2.srt").read_bytes() == OTHER.encode("utf-8")
    assert caption_file(home, 1) != caption_file(home, 2)


def test_a_name_that_is_taken_is_refused_and_keeps_its_bytes(home, srt, tmp_path):
    assert keep_captions(home, 3, srt) == "kept"
    other = tmp_path / "other.srt"
    other.write_bytes(OTHER.encode("utf-8"))
    assert keep_captions(home, 3, other) == "failed"
    folder = home / CAPTIONS_DIR
    assert (folder / "3.srt").read_bytes() == SRT.encode("utf-8")  # never replaced
    assert names(folder) == [OWNED_MARKER, "3.srt"]  # and the temporary file this call made is gone


def test_a_file_that_appears_between_the_temporary_file_and_the_move_is_never_replaced(home, srt, monkeypatch):
    folder = home / CAPTIONS_DIR
    real = os.rename
    seen = []

    def rename_after_a_file_appears(source, target, *args, **kwargs):
        seen.append(Path(target).name)
        Path(target).write_bytes(b"somebody else's file")  # made after the name was looked at, before the move
        return real(source, target, *args, **kwargs)

    monkeypatch.setattr(captions_store.os, "rename", rename_after_a_file_appears)
    assert keep_captions(home, 5, srt) == "failed"
    assert seen == ["5.srt"]  # the move was tried under the final name
    assert (folder / "5.srt").read_bytes() == b"somebody else's file"
    assert names(folder) == [OWNED_MARKER, "5.srt"]


def test_an_existing_marked_folder_is_used_and_its_marker_kept(home, srt):
    folder = home / CAPTIONS_DIR
    folder.mkdir()
    (folder / OWNED_MARKER).write_text("made earlier\n", encoding="utf-8")
    assert keep_captions(home, 4, srt) == "kept"
    assert (folder / OWNED_MARKER).read_text(encoding="utf-8") == "made earlier\n"  # never rewritten


def test_an_empty_folder_that_was_there_is_never_claimed(home, srt):
    """The marker is written only by the call that made the folder: an empty folder already there may be the person's own, and
    the marker would make it eligible for uninstall's clean-up."""
    (home / CAPTIONS_DIR).mkdir()
    assert keep_captions(home, 4, srt) == "failed"
    assert names(home / CAPTIONS_DIR) == []  # no marker, no file, no temporary file
    assert caption_file(home, 4) is None


def test_a_folder_with_other_files_and_no_marker_is_not_claimed(home, srt):
    folder = home / CAPTIONS_DIR
    folder.mkdir()
    (folder / "mine.txt").write_text("not the tool's", encoding="utf-8")
    assert keep_captions(home, 4, srt) == "failed"
    assert names(folder) == ["mine.txt"]  # no marker added, nothing written
    assert caption_file(home, 4) is None


# -- failing: always "failed", never an exception ----------------------------------------------------------------------


def test_a_missing_or_wrong_source_fails_and_leaves_nothing(home, tmp_path):
    folder_source = tmp_path / "a-folder.srt"
    folder_source.mkdir()
    for source in (tmp_path / "missing.srt", folder_source):
        assert keep_captions(home, 9, source) == "failed"
    assert caption_file(home, 9) is None
    assert not (home / CAPTIONS_DIR).exists() or names(home / CAPTIONS_DIR) == [OWNED_MARKER]


@pytest.mark.parametrize("filing_id", [0, -1, True, False, "7", 7.0, None, b"7", [7]])
def test_only_a_positive_whole_number_is_a_filing_id(home, srt, filing_id):
    assert keep_captions(home, filing_id, srt) == "failed"
    assert caption_file(home, filing_id) is None
    assert not (home / CAPTIONS_DIR).exists()  # nothing made for an id that cannot name a file


def test_a_source_that_cannot_be_read_fails_and_leaves_no_temporary_file(home, srt, monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(captions_store.shutil, "copyfileobj", refuse)
    assert keep_captions(home, 6, srt) == "failed"
    assert names(home / CAPTIONS_DIR) == [OWNED_MARKER]
    assert caption_file(home, 6) is None


def test_any_error_inside_is_a_failed_never_a_raise(home, srt, monkeypatch):
    def explode(*args, **kwargs):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(captions_store, "_publish", explode)
    assert keep_captions(home, 6, srt) == "failed"


def test_a_home_that_is_not_a_folder_fails(tmp_path, srt):
    not_a_folder = tmp_path / "file"
    not_a_folder.write_text("x", encoding="utf-8")
    assert keep_captions(not_a_folder, 1, srt) == "failed"
    assert keep_captions(tmp_path / "missing", 1, srt) == "failed"


# -- links and junctions: no part of the source, temporary or destination path -----------------------------------------


def test_a_captions_folder_that_is_a_junction_is_never_written_to(home, srt, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / OWNED_MARKER).write_text("a marker there too\n", encoding="utf-8")
    if not make_junction(home / CAPTIONS_DIR, outside):
        pytest.skip("neither a junction nor a symbolic link could be made here")
    assert keep_captions(home, 2, srt) == "failed"
    assert names(outside) == [OWNED_MARKER]  # not even a temporary file
    assert caption_file(home, 2) is None


def test_a_marker_that_is_a_link_is_refused(home, srt, tmp_path, monkeypatch):
    folder = home / CAPTIONS_DIR
    folder.mkdir()
    real = tmp_path / "real-marker"
    real.write_text("x", encoding="utf-8")
    make_file_link(folder / OWNED_MARKER, real, monkeypatch)
    assert keep_captions(home, 2, srt) == "failed"
    assert names(folder) == [OWNED_MARKER]
    assert real.read_text(encoding="utf-8") == "x"
    assert caption_file(home, 2) is None


def test_a_destination_that_is_a_link_is_never_followed(home, srt, tmp_path, monkeypatch):
    assert keep_captions(home, 1, srt) == "kept"  # the folder and its marker are made
    folder = home / CAPTIONS_DIR
    target = tmp_path / "somebody-elses-file.srt"
    target.write_bytes(b"theirs")
    make_file_link(folder / "2.srt", target, monkeypatch)
    assert keep_captions(home, 2, srt) == "failed"
    assert target.read_bytes() == b"theirs"
    assert caption_file(home, 2) is None  # a link is never offered, even though it opens


def test_a_source_that_is_a_link_is_refused(home, srt, tmp_path, monkeypatch):
    link = tmp_path / "linked.srt"
    make_file_link(link, srt, monkeypatch)
    assert keep_captions(home, 1, link) == "failed"
    assert caption_file(home, 1) is None
    assert not (home / CAPTIONS_DIR).exists()  # refused before anything was made


def test_the_stand_in_link_would_have_been_kept_without_the_refusal(home, srt, tmp_path):
    """The check on the three tests above: the same plain copy, not reported as a link, is kept, so it is the link test
    that refused it and not something else about the file."""
    copy = tmp_path / "copy.srt"
    copy.write_bytes(srt.read_bytes())
    assert keep_captions(home, 1, copy) == "kept"


def test_a_source_inside_a_junction_is_refused(home, tmp_path):
    real = tmp_path / "real-run"
    real.mkdir()
    (real / "captions.srt").write_bytes(SRT.encode("utf-8"))
    runs = home / "runs"
    runs.mkdir()
    if not make_junction(runs / "1-run", real):
        pytest.skip("neither a junction nor a symbolic link could be made here")
    assert keep_captions(home, 1, runs / "1-run" / "captions.srt") == "failed"
    assert caption_file(home, 1) is None


# -- reading it back: caption_file ----------------------------------------------------------------------------------------


def test_caption_file_is_none_until_something_is_kept(home):
    assert caption_file(home, 1) is None
    (home / CAPTIONS_DIR).mkdir()
    assert caption_file(home, 1) is None


def test_caption_file_needs_the_marker(home, srt):
    assert keep_captions(home, 1, srt) == "kept"
    (home / CAPTIONS_DIR / OWNED_MARKER).unlink()
    assert caption_file(home, 1) is None  # a folder this tool did not mark is not its store


def test_caption_file_needs_a_plain_file(home, srt):
    assert keep_captions(home, 1, srt) == "kept"
    folder = home / CAPTIONS_DIR
    (folder / "2.srt").mkdir()  # a folder of that name is not a caption file
    assert caption_file(home, 2) is None
    assert caption_file(home, 1) == folder / "1.srt"
    (folder / "1.srt").unlink()
    assert caption_file(home, 1) is None  # gone: not offered


def test_caption_file_never_follows_a_junction_for_the_folder(home, srt, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / OWNED_MARKER).write_text("m\n", encoding="utf-8")
    (outside / "1.srt").write_bytes(b"theirs")
    if not make_junction(home / CAPTIONS_DIR, outside):
        pytest.skip("neither a junction nor a symbolic link could be made here")
    assert caption_file(home, 1) is None


@pytest.mark.parametrize("filing_id", [0, -3, True, "1", 1.0, None])
def test_caption_file_takes_only_a_positive_whole_number(home, srt, filing_id):
    assert keep_captions(home, 1, srt) == "kept"
    assert caption_file(home, filing_id) is None


# -- a refile and a failed refile ------------------------------------------------------------------------------------------


def test_a_failed_keep_for_a_new_id_offers_nothing_and_leaves_the_older_one_alone(home, srt, tmp_path):
    assert keep_captions(home, 1, srt) == "kept"
    older = caption_file(home, 1)
    assert keep_captions(home, 2, tmp_path / "gone.srt") == "failed"  # the new filing's copy fails
    assert caption_file(home, 2) is None  # never the older one's file in its place
    assert caption_file(home, 1) == older and older.read_bytes() == SRT.encode("utf-8")
    assert names(home / CAPTIONS_DIR) == [OWNED_MARKER, "1.srt"]
