"""The working folder and the settings file."""

from datetime import date
from pathlib import Path

import pytest

from study_transcriber.settings import (
    NAMES, DEFAULT_WORD_LIST, FileChanged, Settings, SettingsError, file_stamp, home_dir, load_settings, write_values,
)

LAPTOP = {"USERPROFILE": r"C:\Users\Ariel", "LOCALAPPDATA": r"C:\Users\Ariel\AppData\Local"}


def write_settings(home: Path, text: str, encoding: str = "utf-8") -> None:
    (home / "settings.env").write_text(text, encoding=encoding)


def test_home_dir_uses_the_override():
    assert home_dir({**LAPTOP, "STUDY_TRANSCRIBER_HOME": r"D:\elsewhere"}) == Path(r"D:\elsewhere")


def test_home_dir_defaults_to_local_app_data():
    assert home_dir(LAPTOP) == Path(r"C:\Users\Ariel\AppData\Local\study-transcriber")


def test_defaults_match_laptop(tmp_path):
    assert load_settings(tmp_path, LAPTOP) == Settings(
        transcripts=Path(r"C:\Users\Ariel\projects\transcripts"),
        transcripts_remote="",
        engine=tmp_path / "engine",
        ytdlp=tmp_path / "yt-dlp.exe",
        word_list="Claude Code, Claude, Anthropic, n8n, Make, Zapier, GitHub, Python.",
        home=tmp_path,
    )
    assert DEFAULT_WORD_LIST == "Claude Code, Claude, Anthropic, n8n, Make, Zapier, GitHub, Python."


def test_file_overrides_default(tmp_path):
    write_settings(tmp_path, "# my laptop\n\nTRANSCRIPTS_PATH = D:\\notes\nENGINE_PATH=D:\\speech\\engine\n")
    s = load_settings(tmp_path, LAPTOP)
    assert (s.transcripts, s.engine) == (Path(r"D:\notes"), Path(r"D:\speech\engine"))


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
            "Set up with: python -m study_transcriber.engine_setup\nENGINE_PATH=\n") in text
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
    assert (s.transcripts, s.transcripts_remote) == (Path(r"C:\Users\Ariel\projects\transcripts"), "")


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

    monkeypatch.setattr("study_transcriber.settings.os.replace", broken)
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
