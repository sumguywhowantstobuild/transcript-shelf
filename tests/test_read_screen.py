"""The Read panel (design B, the side rail): the note's words on the left, what it is and what can be done with it on the
right, a footer line. Everything it shows from a note is plain text, and no link in it can be followed.

The dialog, the clipboard, the app that opens a file and the caption lookup are all passed in, so no box opens and
nothing outside the test is touched. ``captions_store`` (the other half of this task) is not used here: the caption
lookup is a fake."""

import re
from datetime import date
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QBoxLayout, QLabel, QPushButton, QScrollArea, QTextBrowser, QTextEdit

from study_transcriber import savefile, theme
from study_transcriber.download import VideoInfo
from study_transcriber.note import render_note, render_post_note
from study_transcriber.notetext import body_text, export_text, note_text
from study_transcriber.paragraphs import Paragraph
from study_transcriber.read_screen import NOT_SHOWN, ReadScreen, subtitles_state
from study_transcriber.xpost import XPost

TODAY = date(2026, 11, 20)
HOSTILE = '<b>x</b><img src="\\\\host\\share\\p.png"> [l](https://e.invalid/x) ![i](https://e.invalid/i.png) # h'
OLD_ROW = "Subtitles are kept for transcripts made from version 0.2 on"
FAILED_COPY = "No subtitles were kept for this transcript"
SRT = b"1\r\n00:00:00,000 --> 00:00:02,000\r\nhello \xc3\xa9\r\n\r\n"


def info(**changes) -> VideoInfo:
    fields = dict(platform="tiktok", video_id="7301234567890123456", title="Three n8n tricks I use on every client build",
                  creator="Flow Builder", duration_seconds=58,
                  page_url="https://www.tiktok.com/@flowbuilder/video/7301234567890123456", is_live=False)
    fields.update(changes)
    return VideoInfo(**fields)


PARAGRAPHS = [Paragraph(0.0, "Three things I set up on every n8n build."), Paragraph(21.0, "Second, I keep the credentials out."),
              Paragraph(40.0, "And third, a test row.")]


class Outside:
    """What the screen is given: an app opener, a clipboard, a save, and the captions lookup, each recording its use."""

    def __init__(self, captions: Path | None = None):
        self.opened: list = []
        self.copied: list[str] = []
        self.saves: list[tuple] = []
        self.save_dirs: list[set] = []
        self.save_answer: Path | None = None
        self.save_error: Exception | None = None
        self.caption = captions
        self.caption_asked: list[tuple] = []

    def open_outside(self, target):
        self.opened.append(target)

    def copy(self, text):
        self.copied.append(text)

    def save(self, parent, stem, extension, data, forbidden, *, title="", forbidden_dirs=frozenset()):
        self.saves.append((stem, extension, data, set(forbidden), title))
        self.save_dirs.append(set(forbidden_dirs))
        if self.save_error is not None:
            raise self.save_error
        return self.save_answer

    def caption_file(self, home, filing_id):
        self.caption_asked.append((home, filing_id))
        return self.caption


@pytest.fixture(autouse=True)
def look(qapp):
    theme.apply(qapp, "dark")


@pytest.fixture
def repo(tmp_path):
    return tmp_path / "transcripts"


@pytest.fixture
def outside():
    return Outside()


def put(repo: Path, text: str, platform="tiktok", name="2026-11-20-three-n8n-tricks-7301.md") -> str:
    folder = repo / platform
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text, encoding="utf-8", newline="")
    return f"{platform}/{name}"


@pytest.fixture
def make(qtbot, tmp_path, repo, outside):
    def build(rel=None, text=None, filing_id=None, captions=None, narrow=False, **fakes):
        if rel is None:
            rel = put(repo, text if text is not None else render_note(info(), ["ai"], PARAGRAPHS, TODAY, ""))
        screen = ReadScreen(repo, rel, home=tmp_path / "home", filing_id=filing_id, captions=captions,
                            open_outside=fakes.get("open_outside", outside.open_outside),
                            caption_file=fakes.get("caption_file", outside.caption_file),
                            save=fakes.get("save", outside.save), copy=fakes.get("copy", outside.copy), narrow=narrow)
        qtbot.addWidget(screen)
        screen.resize(1040, 700)
        screen.show()
        return screen
    return build


def screen_path(screen) -> Path:
    return screen._repo / screen._rel


def child(screen, kind, name):
    found = screen.findChild(kind, name)
    assert found is not None, name
    return found


def shown(screen, kind, name) -> bool:
    return child(screen, kind, name).isVisibleTo(screen)


# ---- the panel, as designed -------------------------------------------------------------------------------------------

def test_the_panel_has_the_bar_the_text_the_rail_and_the_footer(make):
    screen = make()
    assert child(screen, QPushButton, "readBack").text() == "‹ Board"
    assert child(screen, QLabel, "readTag").text() == "READ"
    assert child(screen, QLabel, "readTitle").text() == "Three n8n tricks I use on every client build"
    text = child(screen, QTextEdit, "readText")
    assert text.isReadOnly()
    # the blocks of the one text (a blank line between them, as in Copy all), the title and link being in the bar and the rail
    assert text.toPlainText() == ("[0:00] Three things I set up on every n8n build.\n\n"
                                  "[0:21] Second, I keep the credentials out.\n\n[0:40] And third, a test row.")
    assert text.toPlainText() == body_text(note_text(screen_path(screen)))
    labels = [label.text() for label in screen.findChildren(QLabel, "readSection")]
    assert labels == ["ABOUT", "COPY AND SAVE", "THE FILE"]
    facts = {key: child(screen, QTextEdit, f"fact{key}").toPlainText() for key in ("Platform", "Length", "Filed", "Source")}
    assert facts == {"Platform": "TikTok", "Length": "0:58", "Filed": "20 Nov 2026",
                     "Source": "https://www.tiktok.com/@flowbuilder/video/7301234567890123456"}
    buttons = {name: child(screen, QPushButton, name).text() for name in
               ("copyAll", "saveText", "saveSubs", "openFile", "showFolder")}
    assert buttons == {"copyAll": "Copy all", "saveText": "Save as text…", "saveSubs": "Save subtitles…",
                       "openFile": "Open file", "showFolder": "Show in folder"}
    assert child(screen, QLabel, "readFooterText").text() == "20 words · the line keeps running while you are here."


def test_the_back_button_leaves(make, qtbot):
    screen = make()
    with qtbot.waitSignal(screen.leave, timeout=1000):
        qtbot.mouseClick(child(screen, QPushButton, "readBack"), Qt.MouseButton.LeftButton)


def test_a_written_x_post_shows_its_own_facts_and_no_subtitles_button(make, repo):
    post = XPost("Hot take: agents are 5% of it.\nStart with the workflow.", "Some One", "", "21 Nov 2026")
    text = render_post_note(post, "1855000000000000000", [], TODAY, "https://x.com/someone/status/1855000000000000000")
    screen = make(rel=put(repo, text, "x", "2026-11-20-hot-take-1855000000000000000.md"), filing_id=3, captions="kept")
    facts = {key: child(screen, QTextEdit, f"fact{key}").toPlainText() for key in ("Platform", "Length")}
    assert facts == {"Platform": "X, written post", "Length": "no audio"}
    assert not shown(screen, QPushButton, "saveSubs") and not shown(screen, QLabel, "readSubsNote")
    assert child(screen, QTextEdit, "readText").toPlainText().startswith("Posted: 21 Nov 2026\n\nHot take")


def test_a_note_with_no_link_has_no_source_to_show(make, repo):
    dropped = info(platform="other", video_id="file-0123456789ab", title="Course week 3", creator="unknown", page_url="")
    text = render_note(dropped, [], PARAGRAPHS, TODAY, "", source_file="Course week 3.mp4")
    screen = make(rel=put(repo, text, "other", "2026-11-20-course-week-3-file-0123456789ab.md"))
    assert child(screen, QTextEdit, "factSource").toPlainText() == "No link"


# ---- plain text, links that do nothing --------------------------------------------------------------------------------

def test_read_panel_text_is_plain_and_links_inert(make, repo, outside):
    hostile = info(title=HOSTILE)
    text = render_note(hostile, [], [Paragraph(0.0, HOSTILE), Paragraph(9.0, "see https://e.invalid/a and [x](https://e.invalid/b)")],
                       TODAY, "")
    screen = make(rel=put(repo, text, "tiktok", "2026-11-20-hostile-7301.md"))
    note = note_text(repo / "tiktok" / "2026-11-20-hostile-7301.md")
    assert note is not None and note.title == HOSTILE
    view = child(screen, QTextEdit, "readText")
    assert view.toPlainText() == "[0:00] " + HOSTILE + "\n\n[0:09] see https://e.invalid/a and [x](https://e.invalid/b)"
    # the document holds characters only: no link, no image, no table, nothing Qt could fetch or draw
    document = view.document()
    html = document.toHtml()
    assert "<a " not in html and "<img" not in html and "href" not in html
    assert not any(fragment.charFormat().isAnchor() or fragment.charFormat().isImageFormat()
                   for block in _blocks(document) for fragment in _fragments(block))
    viewport = view.viewport()
    points = [QPoint(x, y) for y in range(0, viewport.height(), 10) for x in range(0, viewport.width(), 40)]
    assert len(points) > 20 and all(view.anchorAt(point) == "" for point in points)  # nothing under the pointer is a link
    flags = view.textInteractionFlags()
    assert not flags & Qt.TextInteractionFlag.LinksAccessibleByMouse and not flags & Qt.TextInteractionFlag.LinksAccessibleByKeyboard
    assert not screen.findChildren(QTextBrowser)
    # every label shows exactly the characters, as plain text
    for label in screen.findChildren(QLabel):
        assert label.textFormat() == Qt.TextFormat.PlainText, label.objectName()
        assert not label.openExternalLinks(), label.objectName()
    title = child(screen, QLabel, "readTitle")
    assert title.text() == HOSTILE and "&lt;b&gt;x&lt;/b&gt;" in title.toolTip() and "<b>" not in title.toolTip()
    assert child(screen, QTextEdit, "factSource").toPlainText().startswith("https://www.tiktok.com/")
    for name in ("Platform", "Length", "Filed", "Source"):
        edit = child(screen, QTextEdit, f"fact{name}")
        assert "<a " not in edit.document().toHtml() and not edit.acceptRichText()


def test_the_panel_never_asks_qt_to_read_markup():
    source = (Path(__file__).parent.parent / "src" / "study_transcriber" / "read_screen.py").read_text(encoding="utf-8")
    found = re.findall(r"setHtml|insertHtml|appendHtml|setMarkdown|TextFormat\.RichText|TextFormat\.AutoText|AutoText|"
                       r"setAcceptRichText\(True|setOpenExternalLinks|setOpenLinks|QTextBrowser|QDesktopServices|webbrowser|"
                       r"os\.startfile", source)
    assert found == [], found
    assert source.count("ui.plain(") >= 8  # the labels and values are set through the one helper


def _blocks(document):
    block = document.begin()
    while block.isValid():
        yield block
        block = block.next()


def _fragments(block):
    iterator = block.begin()
    while not iterator.atEnd():
        yield iterator.fragment()
        iterator += 1


def test_the_time_leads_each_paragraph_in_the_accent_colour(make, qapp):
    for mode in ("dark", "light"):
        theme.apply(qapp, mode)
        screen = make()
        document = child(screen, QTextEdit, "readText").document()
        accent = theme.TOKENS[mode]["accentText"].lower()
        times = [fragment.text() for block in _blocks(document) for fragment in _fragments(block)
                 if fragment.charFormat().foreground().color().name() == accent]
        assert [t.strip() for t in times] == ["[0:00]", "[0:21]", "[0:40]"], mode


# ---- a note that cannot be shown --------------------------------------------------------------------------------------

def test_failing_note_shows_message_with_open_file(make, repo, outside):
    bad = render_note(info(), [], PARAGRAPHS, TODAY, "").replace("type: transcript", "type: note")
    rel = put(repo, bad)
    screen = make(rel=rel, filing_id=4, captions="kept")
    assert NOT_SHOWN == "This note doesn't match the transcript rules, so it can't be shown here."
    box = child(screen, QLabel, "readWarnText")
    assert box.text() == NOT_SHOWN and box.isVisibleTo(screen)
    assert child(screen, QLabel, "readWarnTag").text() == "WARN"
    assert child(screen, QLabel, "readWarnNote").text() == "It may have been changed by hand. Open file shows it as it is."
    assert not child(screen, QTextEdit, "readText").isVisibleTo(screen)
    # only THE FILE is on the rail
    assert [label.text() for label in screen.findChildren(QLabel, "readSection") if label.isVisibleTo(screen)] == ["THE FILE"]
    for name in ("copyAll", "saveText", "saveSubs"):
        assert not shown(screen, QPushButton, name), name
    assert shown(screen, QPushButton, "openFile") and shown(screen, QPushButton, "showFolder")
    assert child(screen, QLabel, "readFooterText").text() == "Nothing to copy or save from this note."
    assert child(screen, QLabel, "readTitle").text() == "2026-11-20-three-n8n-tricks-7301.md"  # the title cannot be trusted
    child(screen, QPushButton, "openFile").click()
    assert outside.opened == [repo / rel]
    child(screen, QPushButton, "showFolder").click()
    assert outside.opened == [repo / rel, (repo / rel).parent]
    assert outside.caption_asked == []  # no captions are looked up for a note that is not shown


def test_a_note_that_vanished_is_not_shown(make, repo):
    rel = put(repo, render_note(info(), [], PARAGRAPHS, TODAY, ""))
    (repo / rel).unlink()
    screen = make(rel=rel)
    assert child(screen, QLabel, "readWarnText").text() == NOT_SHOWN


# ---- Copy all and Save as text ----------------------------------------------------------------------------------------

def test_copy_all_matches_saved_text(make, repo, outside, tmp_path):
    rel = put(repo, render_note(info(), [], [Paragraph(0.0, "50% of *people* say a_b & c<d é"), Paragraph(9.0, "two")], TODAY, ""))
    screen = make(rel=rel)
    note = note_text(repo / rel)
    wanted = export_text(note)  # the one string: the title, the source, the times, Windows line ends
    assert wanted.startswith("Three n8n tricks I use on every client build\r\nSource: https://www.tiktok.com/")
    assert wanted.endswith("\r\n\r\n[0:00] 50% of *people* say a_b & c<d é\r\n\r\n[0:09] two")
    child(screen, QPushButton, "copyAll").click()
    assert outside.copied == [wanted]  # exactly, line ends included
    assert child(screen, QLabel, "readFooterText").text() == "Copied 9 words, with the title, source and times."
    saved = tmp_path / "out.txt"
    outside.save_answer = saved
    child(screen, QPushButton, "saveText").click()
    stem, extension, data, forbidden, title = outside.saves[0]
    assert (stem, extension, title) == ("2026-11-20-three-n8n-tricks-7301", ".txt", "Save as text")
    assert forbidden == {repo / rel}  # the note can never be where it is saved
    assert outside.save_dirs == [{tmp_path / "home" / "captions"}]  # nor anywhere in the captions folder
    assert data == outside.copied[0].encode("utf-8")  # exactly the copied string: UTF-8, no byte order mark
    assert not data.startswith(b"\xef\xbb\xbf")
    # and what the panel shows is the same text with its title and source above it
    view = child(screen, QTextEdit, "readText").toPlainText()
    assert wanted.replace("\r\n", "\n").endswith("\n\n" + view)
    assert child(screen, QLabel, "readFooterText").text() == "Saved out.txt."


def test_save_cancel_changes_nothing_and_a_refusal_is_told_in_plain_words(make, outside):
    screen = make()
    footer = child(screen, QLabel, "readFooterText")
    before = footer.text()
    outside.save_answer = None
    child(screen, QPushButton, "saveText").click()
    assert len(outside.saves) == 1 and footer.text() == before  # cancel: nothing said, nothing written
    outside.save_error = savefile.SaveError(savefile.NAME_REFUSED)
    child(screen, QPushButton, "saveText").click()
    assert footer.text() == savefile.NAME_REFUSED and footer.property("kind") == "bad"
    outside.save_error = None
    outside.save_answer = Path("C:/x/ünï.txt")
    child(screen, QPushButton, "saveText").click()
    assert footer.text() == "Saved ünï.txt." and footer.property("kind") == "done"


def test_the_real_save_writes_the_text_beside_nothing_else(make, repo, tmp_path):
    folder = tmp_path / "chosen"
    folder.mkdir()
    rel = put(repo, render_note(info(), [], PARAGRAPHS, TODAY, ""))
    screen = make(rel=rel, save=lambda parent, stem, ext, data, forbidden, *, title="", forbidden_dirs=frozenset():
                  savefile.save_as(parent, stem, ext, data, forbidden, title=title, forbidden_dirs=forbidden_dirs,
                                   ask=lambda *a: str(folder / "mine"), confirm=lambda *a: False))
    child(screen, QPushButton, "saveText").click()
    written = folder / "mine.txt"
    assert written.read_bytes() == export_text(note_text(repo / rel)).encode("utf-8")
    assert [entry.name for entry in folder.iterdir()] == ["mine.txt"]


# ---- Save subtitles ---------------------------------------------------------------------------------------------------

def caption(tmp_path) -> Path:
    path = tmp_path / "home" / "captions" / "12.srt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(SRT)
    return path


def test_two_filings_cannot_overwrite_each_others_original_captions(make, tmp_path, repo):
    """Filing 12's panel is asked to save over filing 13's kept file, over a future filing's number, and over its own: each is
    refused and both originals keep their bytes."""
    captions = tmp_path / "home" / "captions"
    captions.mkdir(parents=True)
    (captions / "12.srt").write_bytes(b"TWELVE")
    (captions / "13.srt").write_bytes(b"THIRTEEN")
    rel = put(repo, render_note(info(), [], PARAGRAPHS, TODAY, ""))
    answers = []

    def real_save(parent, stem, ext, data, forbidden, *, title="", forbidden_dirs=frozenset()):
        return savefile.save_as(parent, stem, ext, data, forbidden, title=title, forbidden_dirs=forbidden_dirs,
                                ask=lambda *a: str(answers[-1]), confirm=lambda *a: True)

    screen = make(rel=rel, filing_id=12, captions="kept", save=real_save,
                  caption_file=lambda home, filing_id: captions / f"{filing_id}.srt")
    footer = child(screen, QLabel, "readFooterText")
    for target in (captions / "13.srt", captions / "14.srt", captions / "12.srt"):
        answers.append(target)
        child(screen, QPushButton, "saveSubs").click()
        assert footer.text() == savefile.OWN_FILE and footer.property("kind") == "bad", target
    assert (captions / "12.srt").read_bytes() == b"TWELVE" and (captions / "13.srt").read_bytes() == b"THIRTEEN"
    assert sorted(entry.name for entry in captions.iterdir()) == ["12.srt", "13.srt"]  # no 14.srt: it can still keep its own
    answers.append(tmp_path / "mine.srt")  # anywhere else saves the exact bytes
    child(screen, QPushButton, "saveSubs").click()
    assert (tmp_path / "mine.srt").read_bytes() == b"TWELVE" and footer.text() == "Saved mine.srt."


SHORT_NOTE = "Short lines timed to the speech, for a video player."
LONG_NOTE = "Long captions, about 30 seconds each, timed by the engine."
SHORT_TITLE = "Save subtitles"
LONG_TITLE = "Save long captions (about 30 seconds each)"


@pytest.mark.parametrize("captions, note, title", [("short", SHORT_NOTE, SHORT_TITLE), ("kept", LONG_NOTE, LONG_TITLE)])
def test_save_subtitles_on_when_the_copy_was_kept_and_is_there(make, tmp_path, outside, repo, captions, note, title):
    outside.caption = caption(tmp_path)
    rel = put(repo, render_note(info(), [], PARAGRAPHS, TODAY, ""))
    screen = make(rel=rel, filing_id=12, captions=captions)
    button = child(screen, QPushButton, "saveSubs")
    assert button.isEnabled() and shown(screen, QPushButton, "saveSubs")
    assert child(screen, QLabel, "readSubsNote").text() == note
    assert note in button.toolTip()  # an enabled button's tooltip is the note's words, never cleared
    assert child(screen, QLabel, "readSubsNote").property("tone") == "muted"
    assert outside.caption_asked == [(tmp_path / "home", 12)]
    outside.save_answer = tmp_path / "out.srt"
    button.click()
    stem, extension, data, forbidden, saved_title = outside.saves[-1]
    assert (stem, extension, data, saved_title) == ("2026-11-20-three-n8n-tricks-7301", ".srt", SRT, title)  # exact bytes
    assert forbidden == {repo / rel, outside.caption}  # neither the note nor the kept captions can be overwritten
    assert child(screen, QLabel, "readFooterText").text() == "Saved out.srt."


def test_the_two_kinds_of_captions_have_their_own_words_and_the_old_title_is_gone(make, tmp_path, outside):
    outside.caption = caption(tmp_path)
    words = {}
    for captions in ("short", "kept"):
        screen = make(filing_id=12, captions=captions)
        words[captions] = (child(screen, QLabel, "readSubsNote").text(), child(screen, QPushButton, "saveSubs").toolTip())
    assert words["short"][0] != words["kept"][0] and words["short"][1] != words["kept"][1]
    from study_transcriber import read_screen

    assert not hasattr(read_screen, "SUBS_ON")  # Task 24's one wording for both is replaced
    assert read_screen.SAVE_SUBS_TITLE != "Save the engine's original captions"


@pytest.mark.parametrize("captions", ["short", "kept"])
def test_short_and_kept_are_saveable_only_while_that_filings_own_file_is_there(make, tmp_path, outside, captions):
    outside.caption = None
    screen = make(filing_id=12, captions=captions)
    button = child(screen, QPushButton, "saveSubs")
    assert shown(screen, QPushButton, "saveSubs") and not button.isEnabled()
    assert child(screen, QLabel, "readSubsNote").text() == FAILED_COPY  # a missing file keeps Task 24's words
    assert FAILED_COPY in button.toolTip()
    outside.caption = caption(tmp_path)
    assert make(filing_id=12, captions=captions).findChild(QPushButton, "saveSubs").isEnabled()
    assert outside.caption_asked[-1] == (tmp_path / "home", 12)  # asked for the filing's own id, nobody else's


def test_a_short_row_with_no_filing_id_has_nothing_to_save(make, tmp_path, outside):
    outside.caption = caption(tmp_path)
    screen = make(filing_id=None, captions="short")
    assert not child(screen, QPushButton, "saveSubs").isEnabled()
    assert outside.caption_asked == []


def test_the_footer_goes_back_to_the_word_count_after_cancel_and_after_a_no(make, repo, tmp_path, outside):
    outside.caption = caption(tmp_path)
    rel = put(repo, render_note(info(), [], PARAGRAPHS, TODAY, ""))
    screen = make(rel=rel, filing_id=12, captions="short")
    footer = child(screen, QLabel, "readFooterText")
    count_line = "20 words · the line keeps running while you are here."
    assert footer.text() == count_line
    for button in ("saveText", "saveSubs"):
        outside.save_answer = tmp_path / "out"
        child(screen, QPushButton, button).click()
        assert footer.text() == "Saved out." and footer.property("kind") == "done"
        outside.save_answer = None  # Cancel
        child(screen, QPushButton, button).click()
        assert footer.text() == count_line and footer.property("kind") == "plain", button
        assert count_line in footer.toolTip()
    # A No to "Replace it?", through the real save: the file named is already there.
    existing = tmp_path / "mine.srt"
    existing.write_bytes(b"theirs")
    asked = []

    def real_save(parent, stem, ext, data, forbidden, *, title="", forbidden_dirs=frozenset()):
        return savefile.save_as(parent, stem, ext, data, forbidden, title=title, forbidden_dirs=forbidden_dirs,
                                ask=lambda *a: str(existing), confirm=lambda *a: asked.append(a) or False)

    screen = make(rel=rel, filing_id=12, captions="short", save=real_save)
    footer = child(screen, QLabel, "readFooterText")
    child(screen, QPushButton, "copyAll").click()
    assert footer.text().startswith("Copied")  # something other than the count line is showing
    child(screen, QPushButton, "saveSubs").click()
    assert len(asked) == 1 and existing.read_bytes() == b"theirs"  # asked, answered No, nothing replaced
    assert footer.text() == count_line and footer.property("kind") == "plain"


def test_a_refusal_still_shows_its_own_words_not_the_count_line(make, outside, tmp_path):
    outside.caption = caption(tmp_path)
    screen = make(filing_id=12, captions="short")
    outside.save_error = savefile.SaveError(savefile.NAME_REFUSED)
    child(screen, QPushButton, "saveSubs").click()
    footer = child(screen, QLabel, "readFooterText")
    assert footer.text() == savefile.NAME_REFUSED and footer.property("kind") == "bad"


@pytest.mark.parametrize("captions, file_there, reason", [
    ("failed", False, FAILED_COPY),
    ("kept", False, FAILED_COPY),       # the copy was kept but its file is not there now
    ("short", False, FAILED_COPY),
    (None, False, OLD_ROW),             # a note filed before this version
])
def test_save_subtitles_disabled_with_reason(make, tmp_path, outside, captions, file_there, reason):
    outside.caption = caption(tmp_path) if file_there else None
    screen = make(filing_id=12, captions=captions)
    button = child(screen, QPushButton, "saveSubs")
    assert shown(screen, QPushButton, "saveSubs") and not button.isEnabled()
    note = child(screen, QLabel, "readSubsNote")
    assert note.isVisibleTo(screen) and note.text() == reason  # written under the button, not only in a hover
    assert reason in button.toolTip()
    assert note.property("tone") == "warn"
    button.click()
    assert outside.saves == []  # a disabled button saves nothing
    assert screen.findChild(QPushButton, "saveText").isEnabled()  # the text is still saved


def test_save_subtitles_hidden_for_a_written_x_post_and_for_no_audio_copy(make, repo, tmp_path, outside):
    post = render_post_note(XPost("words", "a", "", "today"), "55", [], TODAY, "https://x.com/a/status/55")
    screen = make(rel=put(repo, post, "x", "2026-11-20-words-55.md"), filing_id=5, captions="kept")
    assert not shown(screen, QPushButton, "saveSubs") and not shown(screen, QLabel, "readSubsNote")
    screen = make(filing_id=6, captions="none")  # a duplicate keeps no copy of its own
    assert not shown(screen, QPushButton, "saveSubs") and not shown(screen, QLabel, "readSubsNote")


def test_a_captions_file_that_goes_missing_after_the_panel_opened_is_not_saved(make, tmp_path, outside):
    outside.caption = caption(tmp_path)
    screen = make(filing_id=12, captions="kept")
    outside.caption = None  # taken away while the panel was open
    child(screen, QPushButton, "saveSubs").click()
    assert outside.saves == []
    assert child(screen, QLabel, "readFooterText").text() == FAILED_COPY
    assert not child(screen, QPushButton, "saveSubs").isEnabled()


def test_a_captions_file_that_cannot_be_read_is_told(make, tmp_path, outside):
    outside.caption = tmp_path / "home" / "captions" / "never-made.srt"  # the lookup says there is one; it is not there
    screen = make(filing_id=12, captions="kept")
    child(screen, QPushButton, "saveSubs").click()
    assert outside.saves == []
    assert child(screen, QLabel, "readFooterText").text() == "The subtitles could not be read."


def test_the_subtitles_decision_by_itself():
    video = note_text_for("tiktok", True)
    post = note_text_for("x", False)
    assert subtitles_state(video, "kept", True) == ("on", LONG_NOTE)
    assert subtitles_state(video, "short", True) == ("on", SHORT_NOTE)
    assert subtitles_state(video, "kept", False) == ("off", FAILED_COPY)
    assert subtitles_state(video, "short", False) == ("off", FAILED_COPY)
    assert subtitles_state(post, "short", True) == ("hidden", "")
    assert subtitles_state(video, "failed", True) == ("off", FAILED_COPY)
    assert subtitles_state(video, None, False) == ("off", OLD_ROW)
    assert subtitles_state(video, "none", False) == ("hidden", "")
    assert subtitles_state(post, "kept", True) == ("hidden", "")
    assert subtitles_state(post, None, False) == ("hidden", "")
    assert subtitles_state(video, "something new", True) == ("off", FAILED_COPY)  # an unknown answer is never "on"


def note_text_for(platform: str, timed: bool):
    from study_transcriber.notetext import Block, NoteText

    return NoteText("t", "https://e.invalid/", platform, (Block("[0:00]" if timed else "", "x"),), 5, TODAY)


# ---- the file ---------------------------------------------------------------------------------------------------------

def test_open_file_and_show_in_folder_go_through_note_path(make, repo, outside):
    from test_repo import make_dir_link

    rel = put(repo, render_note(info(), [], PARAGRAPHS, TODAY, ""))
    screen = make(rel=rel)
    child(screen, QPushButton, "openFile").click()
    child(screen, QPushButton, "showFolder").click()
    assert outside.opened == [repo / rel, repo / "tiktok"]
    outside.opened.clear()
    # the platform folder became a link to somewhere else while the panel was open: nothing is opened
    other = repo.parent / "elsewhere"
    other.mkdir()
    (other / "2026-11-20-three-n8n-tricks-7301.md").write_text("secret", encoding="utf-8")
    (repo / rel).unlink()
    (repo / "tiktok").rmdir()
    make_dir_link(repo / "tiktok", other)
    child(screen, QPushButton, "openFile").click()
    child(screen, QPushButton, "showFolder").click()
    child(screen, QPushButton, "saveText").click()
    assert outside.opened == [] and outside.saves == []
    footer = child(screen, QLabel, "readFooterText")
    assert footer.text() == "That note is not inside the transcripts folder, so it was not opened."
    assert footer.property("kind") == "bad"


def test_an_app_that_cannot_open_is_told(make, outside):
    def refuses(target):
        raise OSError("nope")

    screen = make(open_outside=refuses)
    child(screen, QPushButton, "openFile").click()
    footer = child(screen, QLabel, "readFooterText")
    assert footer.text() == "The file could not be opened." and footer.property("kind") == "bad"


# ---- the layouts ------------------------------------------------------------------------------------------------------

def where(screen, widget) -> QPoint:
    return widget.mapTo(screen, QPoint(0, 0))


def test_the_rail_sits_beside_the_text_and_drops_below_it_when_narrow(make, qtbot):
    screen = make()
    rail = child(screen, QScrollArea, "readRail")
    view = child(screen, QTextEdit, "readText")
    qtbot.waitUntil(lambda: rail.width() > 0 and view.width() > 0, timeout=2000)
    assert rail.width() == 280
    assert where(screen, rail).x() >= where(screen, view).x() + view.width() - 1
    assert where(screen, rail).y() == where(screen, view).y()
    assert screen.body_direction() == QBoxLayout.Direction.LeftToRight
    screen.resize(480, 700)
    screen.set_narrow(True)
    qtbot.waitUntil(lambda: where(screen, rail).y() >= where(screen, view).y() + view.height() - 1, timeout=2000)
    assert screen.body_direction() == QBoxLayout.Direction.TopToBottom
    assert rail.width() >= 470 and where(screen, rail).x() == where(screen, view).x()
    assert view.height() > 100  # the text keeps room
    screen.set_narrow(False)
    qtbot.waitUntil(lambda: rail.width() == 280, timeout=2000)


def test_a_long_unbroken_link_does_not_widen_the_rail_and_every_button_fits_both_ways(make, repo, qtbot):
    long_url = "https://www.tiktok.com/@someone/video/" + "7" * 150
    text = render_note(info(page_url=long_url), [], PARAGRAPHS, TODAY, "")
    for narrow, width in ((False, 1040), (True, 400)):
        screen = make(rel=put(repo, text, "tiktok", f"2026-11-20-long-7301{int(narrow)}.md"), narrow=narrow)
        screen.resize(width, 700)
        rail = child(screen, QScrollArea, "readRail")
        qtbot.waitUntil(lambda: rail.width() > 0, timeout=2000)
        source = child(screen, QTextEdit, "factSource")
        assert source.toPlainText() == long_url and source.width() <= rail.width()
        assert source.height() > 40  # wrapped onto more than one line
        assert not rail.horizontalScrollBar().isVisible()  # nothing is wider than the rail
        for button in rail.findChildren(QPushButton):
            if button.isVisibleTo(screen):
                corner = button.mapTo(rail, button.rect().bottomRight())
                assert corner.x() <= rail.width(), (narrow, button.objectName())


def test_both_themes_build_and_every_part_that_shows_a_state_is_readable(make, qapp):
    pairs = [("accentText", "win"), ("muted", "panel"), ("warn", "panel"), ("text", "panel"), ("onAccent", "accent"),
             ("danger", "bar"), ("accentText", "bar"), ("muted", "bar"), ("text", "win")]
    for mode in ("dark", "light"):
        theme.apply(qapp, mode)
        screen = make(filing_id=1, captions="failed")
        assert screen.grab().width() > 0
        t = theme.TOKENS[mode]
        failures = {pair: round(_contrast(t[pair[0]], t[pair[1]]), 2) for pair in pairs if _contrast(t[pair[0]], t[pair[1]]) < 4.5}
        assert not failures, (mode, failures)


def _luminance(hex_colour: str) -> float:
    channels = [int(hex_colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(a: str, b: str) -> float:
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)
