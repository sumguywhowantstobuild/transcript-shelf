"""The working folder and the settings file."""

from datetime import date
from pathlib import Path

import pytest

from transcript_shelf.settings import (
    NAMES, FileChanged, Settings, SettingsError, file_stamp, home_dir, load_settings, write_values,
)

LAPTOP = {"USERPROFILE": r"C:\Users\MU-user", "LOCALAPPDATA": r"C:\Users\MU-user\AppData\Local"}


def write_settings(home: Path, text: str, encoding: str = "utf-8") -> None:
    (home / "settings.env").write_text(text, encoding=encoding)


def test_home_dir_uses_the_override():
    assert home_dir({**LAPTOP, "TRANSCRIPT_SHELF_HOME": r"D:\elsewhere"}) == Path(r"D:\elsewhere")


def test_home_dir_defaults_to_local_app_data():
    assert home_dir(LAPTOP) == Path(r"C:\Users\MU-user\AppData\Local\transcript-shelf")


def test_defaults_match_laptop(tmp_path):
    assert load_settings(tmp_path, LAPTOP) == Settings(
        transcripts=Path(r"C:\Users\MU-user\projects\transcripts"),
        transcripts_remote="",
        engine=tmp_path / "engine",
        ytdlp=tmp_path / "yt-dlp.exe",
        word_list="",
        home=tmp_path,
    )


def test_there_is_no_built_in_word_list(tmp_path):
    """A new install sends no words to the engine until the person adds some, and an empty line stays empty."""
    import transcript_shelf.settings as settings_module

    assert not hasattr(settings_module, "DEFAULT_WORD_LIST")
    write_settings(tmp_path, "WORD_LIST=\n")
    assert load_settings(tmp_path, LAPTOP).word_list == ""


def test_file_overrides_default(tmp_path):
    write_settings(tmp_path, "# my laptop\n\nTRANSCRIPTS_PATH = D:\\notes\nENGINE_PATH=D:\\speech\\engine\n")
    s = load_settings(tmp_path, LAPTOP)
    assert (s.transcripts, s.engine) == (Path(r"D:\notes"), Path(r"D:\speech\engine"))


def test_folder_in_force_is_the_transcripts_folder_the_settings_name_or_none_when_they_cannot_be_read(tmp_path):
    """The line's upgrade stamps the notes it holds with it; the window's start and the command (which loads no Qt) share it."""
    from transcript_shelf.settings import folder_in_force

    made_up = {"USERPROFILE": str(tmp_path / "made-up-profile")}  # the default folder is made from the profile it is given
    assert folder_in_force(tmp_path, made_up) == tmp_path / "made-up-profile" / "projects" / "transcripts"
    write_settings(tmp_path, "TRANSCRIPTS_PATH = D:\\notes\n")
    assert folder_in_force(tmp_path, made_up) == Path(r"D:\notes")
    write_settings(tmp_path, "NOT_A_SETTING = 1\n")
    assert folder_in_force(tmp_path, made_up) is None


def test_the_engine_folder_defaults_to_engine_in_the_working_folder(tmp_path):
    assert load_settings(tmp_path, LAPTOP).engine == tmp_path / "engine"
    assert load_settings(tmp_path, {}).engine == tmp_path / "engine"  # it does not depend on the environment


def test_the_names_hold_the_engine_and_not_buzz():
    assert "ENGINE_PATH" in NAMES
    assert not [name for name in NAMES if "BUZZ" in name or "HUB" in name]
    assert not {"hub", "hub_python"} & set(Settings.__dataclass_fields__)


def test_env_example_lists_exactly_the_names_the_tool_reads_and_names_the_engine_setup():
    text = (Path(__file__).parent.parent / ".env.example").read_text(encoding="utf-8")
    listed = [line.partition("=")[0] for line in text.splitlines() if line and not line.startswith("#")]
    assert sorted(listed) == sorted(NAMES)
    assert ("# The speech engine folder the engine setup builds (default engine in the working folder). "
            "Set up with: python -m transcript_shelf.engine_setup\nENGINE_PATH=\n") in text
    assert "Buzz" not in text and "HUB_" not in text and "notes hub" not in text.lower()


@pytest.mark.parametrize("name", ["BUZZ_PATH", "BUZZ_MODEL_SIZE"])
def test_old_buzz_settings_name_the_line(tmp_path, name):
    write_settings(tmp_path, f"# first\nWORD_LIST=Python.\n{name}=whatever\nENGINE_PATH=D:\\e\n")
    with pytest.raises(SettingsError) as raised:
        load_settings(tmp_path, LAPTOP)
    assert str(raised.value) == (f"settings.env line 3 has {name}, which is no longer used: "
                                 "the tool no longer uses Buzz. Remove that line.")


@pytest.mark.parametrize("name", ["HUB_PATH", "HUB_PYTHON"])
def test_hub_settings_names_refused(tmp_path, name):
    write_settings(tmp_path, f"# first\nWORD_LIST=Python.\n{name}=D:\\notes\nENGINE_PATH=D:\\e\n")
    with pytest.raises(SettingsError) as raised:
        load_settings(tmp_path, LAPTOP)
    assert str(raised.value) == (f"settings.env line 3 has {name}, which is no longer used: "
                                 "the tool checks notes itself now. Remove that line.")


@pytest.mark.parametrize("name", ["HUB_PATH", "HUB_PYTHON"])
def test_a_hub_name_stops_the_tool_even_with_an_empty_value(tmp_path, name):
    write_settings(tmp_path, f"{name}=\n")
    with pytest.raises(SettingsError, match=f"line 1 has {name}, which is no longer used"):
        load_settings(tmp_path, LAPTOP)


def test_an_old_buzz_name_stops_the_tool_even_with_an_empty_value(tmp_path):
    write_settings(tmp_path, "BUZZ_MODEL_SIZE=\n")
    with pytest.raises(SettingsError, match="line 1 has BUZZ_MODEL_SIZE, which is no longer used"):
        load_settings(tmp_path, LAPTOP)


def test_a_near_miss_of_an_old_name_is_still_just_unknown(tmp_path):
    write_settings(tmp_path, "BUZZ_PATHS=x\n")
    with pytest.raises(SettingsError, match=r"line 1 has an unknown name BUZZ_PATHS"):
        load_settings(tmp_path, LAPTOP)


def test_transcripts_names_override_the_defaults(tmp_path):
    write_settings(tmp_path, "TRANSCRIPTS_PATH=D:\\scratch\\transcripts\nTRANSCRIPTS_REMOTE=https://example.invalid/t.git\n")
    s = load_settings(tmp_path, LAPTOP)
    assert s.transcripts == Path(r"D:\scratch\transcripts")
    assert s.transcripts_remote == "https://example.invalid/t.git"


def test_empty_transcripts_values_keep_the_defaults(tmp_path):
    write_settings(tmp_path, "TRANSCRIPTS_PATH=\nTRANSCRIPTS_REMOTE=\n")
    s = load_settings(tmp_path, LAPTOP)
    assert (s.transcripts, s.transcripts_remote) == (Path(r"C:\Users\MU-user\projects\transcripts"), "")


def test_unknown_name_refused(tmp_path):
    write_settings(tmp_path, "ENGINE_PATH=D:\\e\nENGINE_PATHS=D:\\typo\n")
    with pytest.raises(SettingsError, match=r"line 2.*ENGINE_PATHS"):
        load_settings(tmp_path, LAPTOP)


def test_a_near_miss_of_a_hub_name_is_still_just_unknown(tmp_path):
    write_settings(tmp_path, "HUB_PATHS=x\n")
    with pytest.raises(SettingsError, match=r"line 1 has an unknown name HUB_PATHS"):
        load_settings(tmp_path, LAPTOP)


def test_line_without_equals_refused(tmp_path):
    write_settings(tmp_path, "ENGINE_PATH D:\\e\n")
    with pytest.raises(SettingsError, match="line 1"):
        load_settings(tmp_path, LAPTOP)


def test_value_with_equals_sign_kept(tmp_path):
    write_settings(tmp_path, "WORD_LIST=Claude, a=b, n8n\n")
    assert load_settings(tmp_path, LAPTOP).word_list == "Claude, a=b, n8n"


def test_empty_value_keeps_the_default(tmp_path):
    write_settings(tmp_path, "YTDLP_PATH=\nENGINE_PATH=\n")
    s = load_settings(tmp_path, LAPTOP)
    assert (s.ytdlp, s.engine) == (tmp_path / "yt-dlp.exe", tmp_path / "engine")


def test_file_saved_by_notepad_with_a_bom_is_read(tmp_path):
    write_settings(tmp_path, "ENGINE_PATH=D:\\e\n", encoding="utf-8-sig")
    assert load_settings(tmp_path, LAPTOP).engine == Path(r"D:\e")


def test_file_saved_by_powershell_redirect_gives_a_message(tmp_path):
    write_settings(tmp_path, "ENGINE_PATH=D:\\e\n", encoding="utf-16")  # what PowerShell 5.1's > writes
    with pytest.raises(SettingsError, match="could not be read"):
        load_settings(tmp_path, LAPTOP)


def test_a_folder_named_settings_env_gives_a_message(tmp_path):
    (tmp_path / "settings.env").mkdir()
    with pytest.raises(SettingsError, match="could not be read"):
        load_settings(tmp_path, LAPTOP)


@pytest.mark.parametrize("quoted", ['"D:\\my notes"', "'D:\\my notes'"])
def test_value_copied_as_path_loses_its_quotes(tmp_path, quoted):
    write_settings(tmp_path, f"TRANSCRIPTS_PATH={quoted}\nWORD_LIST=say \"hi\", n8n\n")
    s = load_settings(tmp_path, LAPTOP)
    assert s.transcripts == Path(r"D:\my notes")
    assert s.word_list == 'say "hi", n8n'  # only a pair around the whole value is removed


# ---- THEME, INBOX_REPO and KEYS_EXPIRE_ON (Task 13) --------------------------------------------------------------

def test_the_new_names_default_to_dark_no_inbox_and_no_expiry(tmp_path):
    s = load_settings(tmp_path, LAPTOP)
    assert (s.theme, s.inbox_repo, s.keys_expire_on) == ("Dark", "", None)
    assert {"THEME", "INBOX_REPO", "KEYS_EXPIRE_ON"} <= set(NAMES)


def test_the_new_names_are_read(tmp_path):
    write_settings(tmp_path, "THEME=Light\nINBOX_REPO=someone/study-inbox\nKEYS_EXPIRE_ON=2027-02-28\n")
    s = load_settings(tmp_path, LAPTOP)
    assert (s.theme, s.inbox_repo, s.keys_expire_on) == ("Light", "someone/study-inbox", date(2027, 2, 28))


@pytest.mark.parametrize("written, read", [("dark", "Dark"), ("LIGHT", "Light"), ("sYsTeM", "System"), ("", "Dark")])
def test_theme_is_read_in_any_case_and_empty_keeps_the_default(tmp_path, written, read):
    write_settings(tmp_path, f"THEME={written}\n")
    assert load_settings(tmp_path, LAPTOP).theme == read


@pytest.mark.parametrize("line, why", [
    ("THEME=Blue", "THEME"), ("THEME=Dark Light", "THEME"),
    ("INBOX_REPO=justaname", "INBOX_REPO"), ("INBOX_REPO=a/b/c", "INBOX_REPO"), ("INBOX_REPO=https://github.com/a/b", "INBOX_REPO"),
    ("INBOX_REPO=a b/c", "INBOX_REPO"), ("INBOX_REPO=-a/b", "INBOX_REPO"), ("INBOX_REPO=a/..", "INBOX_REPO"),
    ("KEYS_EXPIRE_ON=2027-13-01", "KEYS_EXPIRE_ON"), ("KEYS_EXPIRE_ON=20270101", "KEYS_EXPIRE_ON"),
    ("KEYS_EXPIRE_ON=1 Jan 2027", "KEYS_EXPIRE_ON"), ("KEYS_EXPIRE_ON=2027-02-30", "KEYS_EXPIRE_ON"),
])
def test_a_bad_value_for_a_new_name_names_its_line(tmp_path, line, why):
    write_settings(tmp_path, f"# a comment\nWORD_LIST=Python.\n{line}\n")
    with pytest.raises(SettingsError) as raised:
        load_settings(tmp_path, LAPTOP)
    assert str(raised.value).startswith("settings.env line 3 ") and why in str(raised.value)


# ---- writing the file back -----------------------------------------------------------------------------------------

def test_settings_save_round_trip_keeps_comments(tmp_path):
    original = ("# my laptop\r\n\r\nTRANSCRIPTS_PATH = D:\\notes\r\n# the speech engine\r\nENGINE_PATH=D:\\speech\\engine\r\n"
                "WORD_LIST=Claude, n8n.\r\n\r\n# end\r\n")
    (tmp_path / "settings.env").write_bytes(original.encode("utf-8"))
    stamp = file_stamp(tmp_path)
    write_values(tmp_path, {"TRANSCRIPTS_PATH": r"E:\other", "THEME": "Light", "INBOX_REPO": "a/b"}, stamp)
    written = (tmp_path / "settings.env").read_bytes().decode("utf-8")
    assert written == ("# my laptop\r\n\r\nTRANSCRIPTS_PATH=E:\\other\r\n# the speech engine\r\nENGINE_PATH=D:\\speech\\engine\r\n"
                       "WORD_LIST=Claude, n8n.\r\n\r\n# end\r\nTHEME=Light\r\nINBOX_REPO=a/b\r\n")
    s = load_settings(tmp_path, LAPTOP)
    assert (s.transcripts, s.engine, s.theme, s.inbox_repo) == (Path(r"E:\other"), Path(r"D:\speech\engine"), "Light", "a/b")
    assert [p.name for p in tmp_path.iterdir()] == ["settings.env"]  # no temporary file left behind


def test_lines_not_asked_to_change_are_left_byte_for_byte(tmp_path):
    original = b"\xef\xbb\xbf# notepad\nWORD_LIST = 'Claude', n8n\nYTDLP_PATH=\"D:\\y t\\yt-dlp.exe\"\n"
    (tmp_path / "settings.env").write_bytes(original)
    write_values(tmp_path, {"THEME": "System"}, file_stamp(tmp_path))
    assert (tmp_path / "settings.env").read_bytes() == original + b"THEME=System\n"  # BOM and the odd lines kept


def test_a_new_file_is_made_when_there_was_none(tmp_path):
    assert file_stamp(tmp_path) is None
    write_values(tmp_path, {"THEME": "Light"}, None)
    assert (tmp_path / "settings.env").read_text(encoding="utf-8") == "THEME=Light\n"


def test_an_emptied_value_is_written_empty_so_the_default_returns(tmp_path):
    write_settings(tmp_path, "TRANSCRIPTS_REMOTE=https://github.com/a/b.git\n")
    write_values(tmp_path, {"TRANSCRIPTS_REMOTE": ""}, file_stamp(tmp_path))
    assert (tmp_path / "settings.env").read_text(encoding="utf-8") == "TRANSCRIPTS_REMOTE=\n"
    assert load_settings(tmp_path, LAPTOP).transcripts_remote == ""


def test_a_name_that_appears_twice_is_rewritten_both_times(tmp_path):
    write_settings(tmp_path, "THEME=Light\nWORD_LIST=a.\nTHEME=System\n")
    write_values(tmp_path, {"THEME": "Dark"}, file_stamp(tmp_path))
    assert (tmp_path / "settings.env").read_text(encoding="utf-8") == "THEME=Dark\nWORD_LIST=a.\nTHEME=Dark\n"


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\x85", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e"])
def test_a_pasted_unicode_line_separator_is_one_line_in_the_file_and_one_on_reading(tmp_path, separator):
    """``str.splitlines`` splits on these as well as on CR and LF. The writer used to accept them inside a value and the
    reader then saw two lines, so a Save that worked made the next start refuse the file. Both now end a line only at
    CR or LF, so the value is written, and read, as the one line it is."""
    write_settings(tmp_path, "# mine\nTHEME=Dark\n")
    value = f"Claude{separator}Code, n8n."
    write_values(tmp_path, {"WORD_LIST": value, "TRANSCRIPTS_PATH": f"D:\\notes{separator}x"}, file_stamp(tmp_path))
    text = (tmp_path / "settings.env").read_bytes().decode("utf-8")
    assert text.count("\n") == 4 and separator in text  # four lines, the separator inside two of them
    loaded = load_settings(tmp_path, LAPTOP)  # no SettingsError
    assert loaded.word_list == value and loaded.transcripts == Path(f"D:\\notes{separator}x")
    write_values(tmp_path, {"THEME": "Light"}, file_stamp(tmp_path))  # and the writer reads its own output the same way
    assert load_settings(tmp_path, LAPTOP).word_list == value


def test_a_file_with_a_separator_in_a_value_is_one_line_per_line_number(tmp_path):
    write_settings(tmp_path, "WORD_LIST=a\u2028b\nBAD LINE\n")
    with pytest.raises(SettingsError, match="line 2 "):  # not line 3: the separator did not start a line
        load_settings(tmp_path, LAPTOP)


def test_a_value_that_would_lose_its_quotes_on_reading_keeps_them(tmp_path):
    write_values(tmp_path, {"WORD_LIST": '"Claude", "n8n"'}, None)
    assert load_settings(tmp_path, LAPTOP).word_list == '"Claude", "n8n"'


@pytest.mark.parametrize("name, value", [("THEME", "a\nTRANSCRIPTS_PATH=C:\\evil"), ("THEME", "a\rb"), ("THEME", "a\x00b"),
                                         ("NOT_A_NAME", "x"), ("HUB_PATH", "x"), ("", "x")])
def test_nothing_that_could_add_a_line_or_a_name_is_written(tmp_path, name, value):
    write_settings(tmp_path, "WORD_LIST=a.\n")
    with pytest.raises(ValueError):
        write_values(tmp_path, {name: value}, file_stamp(tmp_path))
    assert (tmp_path / "settings.env").read_text(encoding="utf-8") == "WORD_LIST=a.\n"


def test_a_file_changed_since_it_was_read_is_not_replaced(tmp_path):
    write_settings(tmp_path, "WORD_LIST=a.\n")
    stamp = file_stamp(tmp_path)
    write_settings(tmp_path, "WORD_LIST=a.\n# a hand edit\n")
    with pytest.raises(FileChanged):
        write_values(tmp_path, {"THEME": "Light"}, stamp)
    assert (tmp_path / "settings.env").read_text(encoding="utf-8") == "WORD_LIST=a.\n# a hand edit\n"
    write_values(tmp_path, {"THEME": "Light"}, stamp, replace_changed=True)  # the person said yes
    assert (tmp_path / "settings.env").read_text(encoding="utf-8") == "WORD_LIST=a.\n# a hand edit\nTHEME=Light\n"


def test_a_file_made_by_hand_after_the_screen_opened_is_not_replaced_either(tmp_path):
    stamp = file_stamp(tmp_path)  # there was no file
    write_settings(tmp_path, "WORD_LIST=mine.\n")
    with pytest.raises(FileChanged):
        write_values(tmp_path, {"THEME": "Light"}, stamp)


def test_a_failed_write_leaves_the_old_file_and_no_temporary_one(tmp_path, monkeypatch):
    write_settings(tmp_path, "WORD_LIST=a.\n")
    stamp = file_stamp(tmp_path)

    def broken(source, target):
        raise PermissionError(13, "denied")

    monkeypatch.setattr("transcript_shelf.settings.os.replace", broken)
    with pytest.raises(SettingsError, match="could not be saved"):
        write_values(tmp_path, {"THEME": "Light"}, stamp)
    assert (tmp_path / "settings.env").read_text(encoding="utf-8") == "WORD_LIST=a.\n"
    assert [p.name for p in tmp_path.iterdir()] == ["settings.env"]


def test_a_file_that_cannot_be_read_is_not_written_over(tmp_path):
    write_settings(tmp_path, "WORD_LIST=a.\n", encoding="utf-16")
    with pytest.raises(SettingsError, match="could not be read"):
        write_values(tmp_path, {"THEME": "Light"}, file_stamp(tmp_path))


def test_the_stamp_changes_with_the_bytes_and_not_with_a_touch(tmp_path):
    write_settings(tmp_path, "WORD_LIST=a.\n")
    first = file_stamp(tmp_path)
    write_settings(tmp_path, "WORD_LIST=a.\n")  # the same bytes written again
    assert file_stamp(tmp_path) == first
    write_settings(tmp_path, "WORD_LIST=b.\n")
    assert file_stamp(tmp_path) != first


# ---- KEEP_AS and ENGINE_DEVICE (Task 22, half 1: folder mode) ---------------------------------------------------------

def test_missing_or_empty_mode_and_device_read_as_library_gpu(tmp_path):
    from transcript_shelf.settings import DEVICES, KEEP_AS_VALUES

    assert KEEP_AS_VALUES == ("folder", "library") and DEVICES == ("gpu", "cpu")
    assert {"KEEP_AS", "ENGINE_DEVICE"} <= set(NAMES)
    s = load_settings(tmp_path, LAPTOP)  # no file at all: the legacy install
    assert (s.keep_as, s.engine_device) == ("library", "gpu")
    for text in ("", "KEEP_AS=\nENGINE_DEVICE=\n", "# only a comment\nWORD_LIST=Python.\n"):
        write_settings(tmp_path, text)
        s = load_settings(tmp_path, LAPTOP)
        assert (s.keep_as, s.engine_device) == ("library", "gpu")
    write_settings(tmp_path, "KEEP_AS=folder\nENGINE_DEVICE=cpu\n")
    s = load_settings(tmp_path, LAPTOP)
    assert (s.keep_as, s.engine_device) == ("folder", "cpu")


@pytest.mark.parametrize("line, why", [
    ("KEEP_AS=Folder", "KEEP_AS"), ("KEEP_AS=LIBRARY", "KEEP_AS"), ("KEEP_AS=cloud", "KEEP_AS"),
    ("KEEP_AS=folder library", "KEEP_AS"), ("ENGINE_DEVICE=GPU", "ENGINE_DEVICE"), ("ENGINE_DEVICE=Cpu", "ENGINE_DEVICE"),
    ("ENGINE_DEVICE=npu", "ENGINE_DEVICE"),
])
def test_bad_mode_or_device_value_names_its_line(tmp_path, line, why):
    write_settings(tmp_path, f"# a comment\nWORD_LIST=Python.\n{line}\n")
    with pytest.raises(SettingsError) as raised:
        load_settings(tmp_path, LAPTOP)
    message = str(raised.value)
    assert message.startswith("settings.env line 3 ") and why in message
    assert "unknown name" not in message and "that is not" in message  # the name is known; it is the value that is wrong
    assert line.partition("=")[2] not in message  # the value is not repeated


@pytest.mark.parametrize("line, words", [
    ("KEEP_AS=cloud", "settings.env line 1 has a KEEP_AS that is not folder or library"),
    ("ENGINE_DEVICE=npu", "settings.env line 1 has an ENGINE_DEVICE that is not gpu or cpu"),
])
def test_the_words_for_a_bad_mode_or_device(tmp_path, line, words):
    write_settings(tmp_path, line + "\n")
    with pytest.raises(SettingsError) as raised:
        load_settings(tmp_path, LAPTOP)
    assert str(raised.value) == words


def test_partial_settings_reopened(tmp_path):
    """Setup closed halfway: a file with one of the two lines, or only the folder, reads with the other defaults."""
    write_settings(tmp_path, "KEEP_AS=folder\n")
    s = load_settings(tmp_path, LAPTOP)
    assert (s.keep_as, s.engine_device) == ("folder", "gpu")
    assert s.transcripts == Path(r"C:\Users\MU-user\projects\transcripts")  # no TRANSCRIPTS_PATH line: the built-in default
    write_settings(tmp_path, "ENGINE_DEVICE=cpu\nTRANSCRIPTS_PATH=D:\\Documents\\Transcripts\n")
    s = load_settings(tmp_path, LAPTOP)
    assert (s.keep_as, s.engine_device, s.transcripts) == ("library", "cpu", Path(r"D:\Documents\Transcripts"))


def test_relative_paths_resolve_against_the_working_folder(tmp_path):
    write_settings(tmp_path, "TRANSCRIPTS_PATH=notes\nENGINE_PATH=eng\\here\nYTDLP_PATH=bin\\yt-dlp.exe\n")
    s = load_settings(tmp_path, LAPTOP)
    assert (s.transcripts, s.engine, s.ytdlp) == (tmp_path / "notes", tmp_path / "eng" / "here",
                                                  tmp_path / "bin" / "yt-dlp.exe")
    assert s.transcripts.is_absolute() and s.engine.is_absolute() and s.ytdlp.is_absolute()
    absolute = tmp_path.parent / "elsewhere"
    write_settings(tmp_path, f"TRANSCRIPTS_PATH={absolute}\n")
    assert load_settings(tmp_path, LAPTOP).transcripts == absolute  # an absolute path is left as it is


def test_write_values_can_write_the_two_new_names(tmp_path):
    write_settings(tmp_path, "WORD_LIST=a.\n")
    write_values(tmp_path, {"KEEP_AS": "folder", "ENGINE_DEVICE": "cpu"}, file_stamp(tmp_path))
    assert (tmp_path / "settings.env").read_text(encoding="utf-8") == "WORD_LIST=a.\nKEEP_AS=folder\nENGINE_DEVICE=cpu\n"


# ---- fix round: ENGINE_PATH with no name; one write at a time ---------------------------------------------------------------

@pytest.mark.parametrize("value", ["C:\\", "C:/", "C:", "\\", "/", ".", "..", "eng\\.."])
def test_an_engine_path_with_no_folder_name_is_a_settings_problem_naming_its_line(tmp_path, value):
    """Finding 21: a drive root has no name, so the folders ``.new`` and ``.old`` have no place beside it."""
    write_settings(tmp_path, f"# first\nENGINE_PATH={value}\n")
    with pytest.raises(SettingsError) as raised:
        load_settings(tmp_path, LAPTOP)
    assert str(raised.value) == "settings.env line 2 has an ENGINE_PATH that is not a folder with a name of its own"
    assert len(value) < 2 or value not in str(raised.value)  # (the value is not repeated; a one-character one is in any text)


@pytest.mark.parametrize("value", ["engine", "eng\\here", "D:\\engines\\speech", "D:/engines/speech", "..\\sibling"])
def test_an_engine_path_with_a_name_is_still_read(tmp_path, value):
    write_settings(tmp_path, f"ENGINE_PATH={value}\n")
    assert load_settings(tmp_path, LAPTOP).engine == tmp_path / value.replace("/", "\\")


def test_overlapping_writes_never_lose_an_edit_when_each_reads_the_file_as_it_is_now(tmp_path, monkeypatch):
    """Finding 5: a Save and the device switch write from different threads. The whole read, stamp check, merge and replace is
    one step: the second writer reads what the first wrote, so both edits are in the file."""
    import threading

    from transcript_shelf import settings as settings_module

    write_settings(tmp_path, "THEME=Dark\nWORD_LIST=a.\n")
    inside, release = threading.Event(), threading.Event()
    real = settings_module._replace_file
    calls = []

    def slow(home, path, data):
        calls.append(1)
        if len(calls) == 1:  # the first writer stops after its merge, before it replaces the file
            inside.set()
            assert release.wait(10)
        return real(home, path, data)

    monkeypatch.setattr(settings_module, "_replace_file", slow)
    first = threading.Thread(target=write_values, args=(tmp_path, {"THEME": "Light"}, file_stamp(tmp_path)))
    first.start()
    assert inside.wait(10)
    second = threading.Thread(target=write_values, args=(tmp_path, {"ENGINE_DEVICE": "cpu"}, None, True))
    second.start()
    second.join(0.3)  # it must wait for the first, not read the old file beside it
    assert second.is_alive()
    release.set()
    first.join(10)
    second.join(10)
    assert not first.is_alive() and not second.is_alive()
    text = (tmp_path / "settings.env").read_text(encoding="utf-8")
    assert "THEME=Light" in text and "ENGINE_DEVICE=cpu" in text and "WORD_LIST=a." in text


def test_two_writers_with_the_same_stamp_cannot_both_win(tmp_path, monkeypatch):
    import threading

    from transcript_shelf import settings as settings_module

    write_settings(tmp_path, "THEME=Dark\n")
    stamp = file_stamp(tmp_path)
    inside, release = threading.Event(), threading.Event()
    real = settings_module._replace_file
    calls = []

    def slow(home, path, data):
        calls.append(1)
        if len(calls) == 1:
            inside.set()
            assert release.wait(10)
        return real(home, path, data)

    monkeypatch.setattr(settings_module, "_replace_file", slow)
    outcome = {}

    def writer(name, changes):
        try:
            write_values(tmp_path, changes, stamp)
            outcome[name] = "written"
        except FileChanged:
            outcome[name] = "file changed"

    first = threading.Thread(target=writer, args=("first", {"THEME": "Light"}))
    first.start()
    assert inside.wait(10)
    second = threading.Thread(target=writer, args=("second", {"WORD_LIST": "b."}))
    second.start()
    release.set()
    first.join(10)
    second.join(10)
    assert outcome == {"first": "written", "second": "file changed"}  # the second one saw the first one's file
    assert (tmp_path / "settings.env").read_text(encoding="utf-8") == "THEME=Light\n"


def test_every_write_has_a_temporary_name_of_its_own(tmp_path, monkeypatch):
    """Not one per process: two writes in one process must never share a temporary file."""
    from transcript_shelf import settings as settings_module

    write_settings(tmp_path, "THEME=Dark\n")
    names = []
    real = settings_module.os.replace
    monkeypatch.setattr(settings_module.os, "replace", lambda source, target: names.append(Path(source).name) or real(source, target))
    for number in range(6):
        write_values(tmp_path, {"WORD_LIST": f"w{number}."}, file_stamp(tmp_path))
    assert len(names) == 6 and len(set(names)) == 6
    assert all(name.startswith(".settings.env.") and name.endswith(".tmp") for name in names)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["settings.env"]  # none left behind


# ---- the device a running worker follows (Task 22, half 2) -----------------------------------------------------------

def test_live_settings_hold_the_device_and_keep_the_two_value_get():
    from transcript_shelf.settings import LiveSettings

    live = LiveSettings("Claude Code.", "https://github.com/o/n.git")
    assert live.device() == "gpu"  # the first install's, and the default of the two-argument form
    assert live.get() == ("Claude Code.", "https://github.com/o/n.git")  # its two-value shape is kept
    live.set(engine_device="cpu")
    assert live.device() == "cpu" and live.get() == ("Claude Code.", "https://github.com/o/n.git")
    live.set(word_list="A.")
    assert live.device() == "cpu" and live.get()[0] == "A."  # setting the words leaves the device alone
    live.set(engine_device="gpu")
    assert live.device() == "gpu"
    assert LiveSettings("x.", "", "cpu").device() == "cpu"


def test_live_settings_keep_an_emptied_word_list_empty():
    from transcript_shelf.settings import LiveSettings

    live = LiveSettings("Claude Code.", "")
    live.set(word_list="")
    assert live.get()[0] == ""  # no words: the next link is transcribed with no prompt
    live.set(transcripts_remote="x")
    assert live.get()[0] == ""  # another setting leaves the words alone


@pytest.mark.parametrize("device", ["tpu", "GPU", "", "cuda"])
def test_live_settings_refuse_an_unknown_device(device):
    from transcript_shelf.settings import LiveSettings

    live = LiveSettings("x.", "", "cpu")
    with pytest.raises(ValueError):
        live.set(engine_device=device)
    with pytest.raises(ValueError):
        LiveSettings("x.", "", device)
    assert live.device() == "cpu"  # a refused value changes nothing


def test_live_settings_device_is_safe_to_read_while_it_changes():
    import threading

    from transcript_shelf.settings import LiveSettings

    live = LiveSettings("x.", "")
    seen, stop = set(), threading.Event()

    def reader():
        while not stop.is_set():
            seen.add(live.device())

    thread = threading.Thread(target=reader)
    thread.start()
    try:
        for index in range(2000):
            live.set(engine_device="cpu" if index % 2 else "gpu")
    finally:
        stop.set()
        thread.join(10)
    assert seen <= {"gpu", "cpu"}


def test_the_backup_address_has_a_change_counter_that_counts_every_transition():
    """Task 22 fix round (findings 9 and 10): a worker can tell that the address changed, and changed back, since it looked."""
    from transcript_shelf.settings import LiveSettings

    live = LiveSettings("A.", "https://github.com/o/n.git")
    start = live.address_changes()
    live.set(word_list="B.")  # not the address
    live.set(transcripts_remote="https://github.com/o/n.git")  # the same address saved again: no transition
    assert live.address_changes() == start
    live.set(transcripts_remote="")  # disabled
    live.set(transcripts_remote="https://github.com/o/n.git")  # and back to the same address: two transitions
    assert live.address_changes() == start + 2
    live.set(engine_device="cpu")
    assert live.address_changes() == start + 2


# ---- CLOSE_TO: what closing the window does (2026-12-11, closing keeps it running) ------------------------------------

def test_close_to_reads_tray_unless_the_file_says_quit(tmp_path):
    from transcript_shelf.settings import CLOSE_TO_VALUES

    assert CLOSE_TO_VALUES == ("tray", "quit") and "CLOSE_TO" in NAMES
    assert load_settings(tmp_path, LAPTOP).close_to == "tray"  # no file: the default keeps the phone inbox going
    for text in ("CLOSE_TO=\n", "# nothing\n"):
        write_settings(tmp_path, text)
        assert load_settings(tmp_path, LAPTOP).close_to == "tray"
    write_settings(tmp_path, "CLOSE_TO=quit\n")
    assert load_settings(tmp_path, LAPTOP).close_to == "quit"
    write_settings(tmp_path, "CLOSE_TO=tray\n")
    assert load_settings(tmp_path, LAPTOP).close_to == "tray"


@pytest.mark.parametrize("value", ["Quit", "TRAY", "exit", "tray quit"])
def test_a_bad_close_to_value_names_its_line(tmp_path, value):
    write_settings(tmp_path, f"WORD_LIST=Python.\nCLOSE_TO={value}\n")
    with pytest.raises(SettingsError) as raised:
        load_settings(tmp_path, LAPTOP)
    assert str(raised.value) == "settings.env line 2 has a CLOSE_TO that is not tray or quit"
