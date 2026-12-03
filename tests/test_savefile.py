"""Saving a file the person chooses: the name is the note's own stem, the extension is forced, names Windows reserves
and streams are refused, the file goes to a temporary name first, and nothing is replaced without a yes. The dialog and
the Replace question are replaced by fakes, so no box ever opens."""

import os
import random
from pathlib import Path

import pytest

from study_transcriber import savefile
from study_transcriber.savefile import SaveError, save_as

STEM = "2026-11-20-three-n8n-tricks-7301"
DATA = "héllo\r\nwörld 🎬".encode("utf-8")


class Dialog:
    """A stand-in for the save dialog: it records what it was asked and answers with the path it is given."""

    def __init__(self, answer: str | Path = "") -> None:
        self.answer = str(answer)
        self.asked: list[tuple[str, str, str]] = []

    def __call__(self, parent, title, suggested_name, extension) -> str:
        self.asked.append((title, suggested_name, extension))
        return self.answer


class Replace:
    """A stand-in for "<name> now exists. Replace it?"."""

    def __init__(self, yes: bool = False) -> None:
        self.yes = yes
        self.asked: list[str] = []

    def __call__(self, parent, name) -> bool:
        self.asked.append(name)
        return self.yes


def files(folder: Path) -> list[str]:
    return sorted(entry.name for entry in folder.iterdir())


def save(tmp_path, answer, extension=".txt", forbidden=(), confirm=None, title="Save as text", data=DATA,
         forbidden_dirs=(), stem=STEM):
    dialog = Dialog(answer)
    confirm = confirm or Replace()
    result = save_as(None, stem, extension, data, set(forbidden), title=title, ask=dialog, confirm=confirm,
                     forbidden_dirs=set(forbidden_dirs))
    return result, dialog, confirm


# ---- the name and the extension ---------------------------------------------------------------------------------------

def test_save_suggests_stem_forces_extension(tmp_path):
    result, dialog, _ = save(tmp_path, tmp_path / "mine.txt", title="Save the engine's original captions")
    assert dialog.asked == [("Save the engine's original captions", STEM + ".txt", ".txt")]  # the stem, never a title
    assert result == tmp_path / "mine.txt" and result.read_bytes() == DATA

    forced = {"plain": "plain.txt", "other.md": "other.md.txt", "doc.srt": "doc.srt.txt", "UPPER.TXT": "UPPER.TXT",
              "two words": "two words.txt", "v1.5": "v1.5.txt", "ünï🎬": "ünï🎬.txt"}
    for typed, wanted in forced.items():
        result, _, _ = save(tmp_path, tmp_path / typed)
        assert result == tmp_path / wanted and result.read_bytes() == DATA, typed
    result, dialog, _ = save(tmp_path, tmp_path / "subs", ".srt")
    assert result == tmp_path / "subs.srt" and dialog.asked[0][1:] == (STEM + ".srt", ".srt")
    assert (tmp_path / "subs.srt").read_bytes() == DATA  # the bytes as they are: no line end or encoding change
    assert not [name for name in files(tmp_path) if name.endswith(".tmp")]  # nothing left of the temporary file


def test_the_suggestion_is_the_notes_own_stem_unchanged(tmp_path):
    """A long stem whose distinguishing id is at the end, and one with characters a file name may hold, are not cut or
    rewritten: two notes never suggest the same name."""
    long_a = "2026-11-20-" + "very-long-title-" * 12 + "k8tuh7lucMA"
    long_b = long_a[:-1] + "B"
    odd = "2026-11-20-café (draft) v1.5 - 7301"
    suggestions = {}
    for stem in (long_a, long_b, odd):
        _, dialog, _ = save(tmp_path, "", stem=stem)
        suggestions[stem] = dialog.asked[0][1]
    assert suggestions == {long_a: long_a + ".txt", long_b: long_b + ".txt", odd: odd + ".txt"}
    assert len(suggestions[long_a]) > 150 and suggestions[long_a] != suggestions[long_b]


def test_only_txt_and_srt_are_saved(tmp_path):
    for extension in (".md", "txt", ".exe", "", ".txt.exe"):
        with pytest.raises(ValueError):
            save(tmp_path, tmp_path / "a", extension)
    assert files(tmp_path) == []


def test_save_cancel_writes_nothing(tmp_path):
    result, dialog, confirm = save(tmp_path, "")
    assert result is None and len(dialog.asked) == 1 and confirm.asked == []
    assert files(tmp_path) == []


# ---- what is refused --------------------------------------------------------------------------------------------------

REFUSED = ["CON", "con.txt", "NUL", "aux", "Prn", "COM1", "com9.txt", "LPT1", "lpt9", "COM1.foo", "nul.tar.gz", "CON .txt",
           "COM¹", "LPT²", "name:stream", "name.txt:stream", "name::$DATA", "a<b", "a>b", 'a"b',
           "a|b", "a?b", "a*b", "tab\there", "nul\x00x", "bell\x07", "CONIN$", "conout$", "CONOUT$.log", "ConIn$ .txt"]


@pytest.mark.parametrize("name", REFUSED)
def test_save_refuses_reserved_names_and_streams(tmp_path, name):
    result = None
    with pytest.raises(SaveError):
        result, _, _ = save(tmp_path, str(tmp_path) + "\\" + name)
    assert result is None and files(tmp_path) == []  # refused before anything is written, no temporary file either


@pytest.mark.parametrize("path", ["relative.txt", "sub/relative.txt", "C:drive-relative.txt", "\\\\?\\C:\\x\\a.txt",
                                  "\\\\.\\pipe\\a", "\\\\?\\UNC\\host\\share\\a.txt", "C:\\a\\b:stream\\c.txt",
                                  "C:\\con\\a.txt", "C:\\a\\..\\nul", "/rooted.txt", "\\\\host\\a.txt",
                                  # a namespace written with mixed or forward separators is still a namespace
                                  "//?/C:/x/a.txt", "\\/?\\C:\\a.txt", "/\\.\\pipe\\a", "//./pipe/a", "//?/UNC/host/share/a",
                                  "C:/dir/CONIN$", "C:/dir/conout$/a.txt", "\\\\.\\COM1", "//./PhysicalDrive0"])
def test_save_refuses_a_path_that_is_not_a_plain_local_or_share_file(tmp_path, path):
    with pytest.raises(SaveError):
        save(tmp_path, path)
    assert files(tmp_path) == []


@pytest.mark.parametrize("path", ["\\\\.\\pipe\\a.txt", "//./pipe/a.txt", "\\/.\\pipe\\a.txt", "/\\.\\pipe/a.txt",
                                  "\\\\?\\C:\\a.txt", "//?/C:/a.txt", "\\/?\\C:\\a.txt", "//?/UNC/host/share/a.txt",
                                  "\\\\?\\GLOBALROOT\\Device\\x.txt", "\\\\.\\COM1", "//./PhysicalDrive0",
                                  "\\\\.\\pipe\\..\\..\\C:\\a.txt"])
def test_the_path_check_itself_refuses_every_spelling_of_a_namespace(path):
    """Asked of ``check_path`` directly, so a later failure to write (which also raises) cannot hide a path let through."""
    with pytest.raises(SaveError):
        savefile.check_path(path)


@pytest.mark.parametrize("path, wanted", [("C:/Users/me/a.txt", "C:\\Users\\me\\a.txt"),
                                          ("C:\\Users\\me/sub\\a.txt", "C:\\Users\\me\\sub\\a.txt"),
                                          ("\\\\server\\share\\dir/a.txt", "\\\\server\\share\\dir\\a.txt"),
                                          ("//server/share/a.txt", "\\\\server\\share\\a.txt")])
def test_the_path_check_accepts_ordinary_drive_and_share_files(path, wanted):
    assert str(savefile.check_path(path)) == wanted


def test_the_platforms_own_reserved_name_check_is_used_for_every_part(tmp_path, monkeypatch):
    if not hasattr(os.path, "isreserved"):
        pytest.skip("this Python has no os.path.isreserved")
    asked = []

    def reserved(name):
        asked.append(name)
        return name.startswith("weird")

    with monkeypatch.context() as patched:
        patched.setattr(os.path, "isreserved", reserved)
        with pytest.raises(SaveError):
            save(tmp_path, tmp_path / "weirdfolder" / "a.txt")
        with pytest.raises(SaveError):
            save(tmp_path, tmp_path / "weird-file")
    assert "weirdfolder" in asked and "weird-file.txt" in asked  # the parts were asked about, folders as well as the file
    assert files(tmp_path) == []


@pytest.mark.parametrize("name", ["console.txt", "CONTRACT", "com10", "Aux2", "lpt", "nullable.txt", "my.con", "a b.txt",
                                  "-dash", "(paren)", "ünïcode", "x" * 100])
def test_names_that_only_look_like_reserved_ones_are_saved(tmp_path, name):
    result, _, _ = save(tmp_path, tmp_path / name)
    assert result is not None and result.read_bytes() == DATA


def test_save_never_overwrites_note_or_caption(tmp_path):
    note = tmp_path / "tiktok" / "2026-11-20-a-7301.md"
    caption = tmp_path / "home" / "captions" / "12.srt"
    for path, content in ((note, "NOTE"), (caption, "CAPTIONS")):
        path.parent.mkdir(parents=True)
        path.write_text(content, encoding="utf-8")
    forbidden = {note, caption}
    # the caption itself, by its own name and by other spellings of it
    spellings = [caption, str(caption).replace("\\", "/"), str(caption).upper(), caption.parent / ".." / "captions" / "12.srt",
                 str(caption.parent / "." / "12.srt")]
    for spelling in spellings:
        confirm = Replace(yes=True)
        with pytest.raises(SaveError):
            save(tmp_path, spelling, ".srt", forbidden, confirm)
        assert confirm.asked == []
    assert caption.read_text(encoding="utf-8") == "CAPTIONS"
    # a file the caller names as forbidden is refused whatever its extension is
    plain = tmp_path / "tiktok" / "kept.txt"
    plain.write_text("NOTE", encoding="utf-8")
    confirm = Replace(yes=True)
    with pytest.raises(SaveError):
        save(tmp_path, plain, ".txt", {plain}, confirm)
    assert plain.read_text(encoding="utf-8") == "NOTE" and confirm.asked == []
    assert note.read_text(encoding="utf-8") == "NOTE"


def test_save_never_overwrites_a_link_to_the_note(tmp_path):
    note = tmp_path / "note.txt"
    note.write_text("NOTE", encoding="utf-8")
    hard = tmp_path / "hard.txt"
    os.link(note, hard)  # another name for the very same file
    with pytest.raises(SaveError):
        save(tmp_path, hard, ".txt", {note}, Replace(yes=True))
    assert note.read_text(encoding="utf-8") == "NOTE" and hard.read_text(encoding="utf-8") == "NOTE"


def test_save_never_follows_a_directory_link_onto_the_note(tmp_path):
    from test_repo import make_dir_link

    inside = tmp_path / "real"
    inside.mkdir()
    note = inside / "note.txt"
    note.write_text("NOTE", encoding="utf-8")
    make_dir_link(tmp_path / "alias", inside)
    with pytest.raises(SaveError):
        save(tmp_path, tmp_path / "alias" / "note.txt", ".txt", {note}, Replace(yes=True))
    assert note.read_text(encoding="utf-8") == "NOTE"


# ---- replacing --------------------------------------------------------------------------------------------------------

def test_the_native_overwrite_prompt_is_off_so_this_tool_is_the_one_that_asks(monkeypatch):
    """Windows' own "replace?" question is not used: the tool asks, once, with its own words, after trying a move that
    refuses an existing name."""
    from PySide6.QtWidgets import QFileDialog

    seen = {}

    def get_save_file_name(parent, title, name, filter, selected="", options=QFileDialog.Option(0)):
        seen["options"] = options
        return "", ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", get_save_file_name)
    assert savefile.ask_for_path(None, "t", "n.txt", ".txt") == ""
    assert seen["options"] & QFileDialog.Option.DontConfirmOverwrite


@pytest.mark.parametrize("typed", ["mine.txt", "mine"])  # the exact name, and one the extension is added to
def test_an_existing_file_is_asked_about_here_and_only_a_yes_replaces_it(tmp_path, typed):
    target = tmp_path / "mine.txt"
    target.write_text("old", encoding="utf-8")
    declined = Replace(yes=False)
    result, _, _ = save(tmp_path, tmp_path / typed, confirm=declined)
    assert result is None and declined.asked == ["mine.txt"] and target.read_text(encoding="utf-8") == "old"
    assert files(tmp_path) == ["mine.txt"]  # a No writes nothing and leaves no temporary file
    accepted = Replace(yes=True)
    result, _, _ = save(tmp_path, tmp_path / typed, confirm=accepted)
    assert result == target and accepted.asked == ["mine.txt"] and target.read_bytes() == DATA
    assert files(tmp_path) == ["mine.txt"]


def test_a_file_made_as_the_dialog_returns_is_never_replaced_without_a_yes(tmp_path):
    """The file appears after the person chose a new name, in the instant before the tool looks: it is still asked about."""
    target = tmp_path / "fresh.txt"

    class Appears(Dialog):
        def __call__(self, parent, title, suggested_name, extension) -> str:
            target.write_text("someone else's", encoding="utf-8")  # made just before the dialog returns
            return super().__call__(parent, title, suggested_name, extension)

    no = Replace(yes=False)
    result = save_as(None, STEM, ".txt", DATA, set(), ask=Appears(target), confirm=no)
    assert result is None and no.asked == ["fresh.txt"]
    assert target.read_text(encoding="utf-8") == "someone else's" and files(tmp_path) == ["fresh.txt"]
    yes = Replace(yes=True)
    assert save_as(None, STEM, ".txt", DATA, set(), ask=Appears(target), confirm=yes) == target
    assert yes.asked == ["fresh.txt"] and target.read_bytes() == DATA and files(tmp_path) == ["fresh.txt"]


def test_a_temporary_file_this_save_did_not_create_is_never_removed(tmp_path, monkeypatch):
    """A forced collision of the temporary name: the file already there keeps its bytes, and the save fails."""
    other = tmp_path / ".transcript-shelf-fixed.tmp"
    other.write_bytes(b"OTHER")
    monkeypatch.setattr(savefile, "_random_name", lambda: "fixed")
    with pytest.raises(SaveError):
        save(tmp_path, tmp_path / "mine")
    assert other.read_bytes() == b"OTHER" and files(tmp_path) == [".transcript-shelf-fixed.tmp"]


def test_the_temporary_name_is_left_alone_once_the_file_is_in_place(tmp_path, monkeypatch):
    """After the move the temporary name is no longer this save's: if something else takes it, it is not deleted."""
    real_rename = savefile._rename

    def move_then_reuse(source, destination):
        real_rename(source, destination)
        Path(source).write_bytes(b"REUSED")  # another process now has that name

    monkeypatch.setattr(savefile, "_rename", move_then_reuse)
    result, _, _ = save(tmp_path, tmp_path / "mine")
    assert result == tmp_path / "mine.txt" and result.read_bytes() == DATA
    reused = [name for name in files(tmp_path) if name.endswith(".tmp")]
    assert len(reused) == 1 and (tmp_path / reused[0]).read_bytes() == b"REUSED"


def test_no_destination_inside_the_captions_folder(tmp_path):
    from test_repo import make_dir_link

    captions = tmp_path / "home" / "captions"
    captions.mkdir(parents=True)
    (captions / "1.srt").write_bytes(b"ONE")
    (captions / "2.srt").write_bytes(b"TWO")
    make_dir_link(tmp_path / "alias", captions)
    destinations = [captions / "1.srt", captions / "2.srt", captions / "3.srt",  # another filing's, and a future one's
                    captions / "other.srt", captions / "sub" / "x.srt", captions / ".." / "captions" / "2.srt",
                    str(captions).replace("\\", "/") + "/1.srt", str(captions).upper() + "\\2.srt",
                    tmp_path / "alias" / "1.srt", tmp_path / "alias" / "9.srt"]
    for destination in destinations:
        confirm = Replace(yes=True)
        with pytest.raises(SaveError):
            save(tmp_path, destination, ".srt", forbidden={captions / "1.srt"}, confirm=confirm,
                 forbidden_dirs={captions})
        assert confirm.asked == [], destination
    assert (captions / "1.srt").read_bytes() == b"ONE" and (captions / "2.srt").read_bytes() == b"TWO"
    assert files(captions) == ["1.srt", "2.srt"]  # nothing new either: a future filing can still keep its own
    outside = tmp_path / "elsewhere.srt"
    assert save(tmp_path, outside, ".srt", forbidden_dirs={captions})[0] == outside  # anywhere else is fine


def test_save_new_name_never_overwrites_a_file_that_appeared(tmp_path, monkeypatch):
    target = tmp_path / "fresh.txt"
    real_rename = savefile._rename

    def appears_then_rename(source, destination):
        Path(destination).write_text("someone else's", encoding="utf-8")  # made after the dialog closed
        real_rename(source, destination)  # which refuses an existing name

    monkeypatch.setattr(savefile, "_rename", appears_then_rename)
    no = Replace(yes=False)
    result, _, _ = save(tmp_path, target, confirm=no)
    assert result is None and no.asked == ["fresh.txt"]
    assert target.read_text(encoding="utf-8") == "someone else's" and files(tmp_path) == ["fresh.txt"]

    target.unlink()
    yes = Replace(yes=True)
    result, _, _ = save(tmp_path, target, confirm=yes)  # only a yes replaces it
    assert result == target and yes.asked == ["fresh.txt"] and target.read_bytes() == DATA
    assert files(tmp_path) == ["fresh.txt"]


def test_failed_save_keeps_existing_file(tmp_path, monkeypatch):
    target = tmp_path / "mine.txt"
    target.write_text("old", encoding="utf-8")

    def refuses(source, destination):
        raise PermissionError(5, "Access is denied")

    with monkeypatch.context() as patched:
        patched.setattr(savefile, "_replace", refuses)
        with pytest.raises(SaveError) as error:
            save(tmp_path, target, confirm=Replace(yes=True))  # a yes, and then the replace itself fails
    assert target.read_text(encoding="utf-8") == "old" and files(tmp_path) == ["mine.txt"]  # temporary file removed
    assert "Access" not in str(error.value) and str(error.value)  # plain words, never the system's own text

    def disk_full(fd):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patched:
        patched.setattr(savefile, "_fsync", disk_full)
        with pytest.raises(SaveError):
            save(tmp_path, target, confirm=Replace(yes=True))
    assert target.read_text(encoding="utf-8") == "old" and files(tmp_path) == ["mine.txt"]


def test_a_folder_that_is_gone_is_a_failed_save(tmp_path):
    with pytest.raises(SaveError):
        save(tmp_path, tmp_path / "gone" / "mine.txt")
    assert files(tmp_path) == []


def test_a_name_that_is_a_folder_is_a_failed_save(tmp_path):
    (tmp_path / "dir.txt").mkdir()
    with pytest.raises(SaveError):
        save(tmp_path, tmp_path / "dir.txt")
    assert files(tmp_path) == ["dir.txt"] and list((tmp_path / "dir.txt").iterdir()) == []


# ---- any name gets a clear answer -------------------------------------------------------------------------------------

def test_every_generated_name_is_accepted_or_refused_by_the_allowed_shape(tmp_path):
    """4000 generated names, each answered by an accept or a ``SaveError`` and nothing else; what is accepted holds no
    character, device name or stream marker the allow-list refuses (no wall-clock assertion: a loaded runner is not a bug)."""
    rng = random.Random(24)
    alphabet = list("abcXYZ019 .:_-()éü🎬\\/<>|?*\"\t$") + ["CON", "NUL", "COM1", "..", "::$DATA", "CONIN$"]
    accepted = refused = 0
    for _ in range(4000):
        name = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 300)))
        try:
            path = savefile.check_path(str(tmp_path) + "\\" + name + ".txt")
        except SaveError:
            refused += 1
            continue
        accepted += 1
        for part in path.parts[1:]:
            assert not any(char in part for char in '<>:"|?*\t') and not part.endswith((".", " ")), part
            assert part.split(".")[0].rstrip(" ").upper() not in {"CON", "NUL", "COM1", "CONIN$"}, part
    assert accepted > 0 and refused > 0  # both answers were met
