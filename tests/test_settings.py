"""The working folder and the settings file."""

from pathlib import Path

import pytest

from study_transcriber.app import main
from study_transcriber.settings import NAMES, DEFAULT_WORD_LIST, Settings, SettingsError, home_dir, load_settings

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


def test_main_stops_on_a_bad_settings_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("STUDY_TRANSCRIBER_HOME", str(tmp_path))
    write_settings(tmp_path, "ENGINE_PATHS=D:\\typo\n")
    assert main([]) == 1
    assert "ENGINE_PATHS" in capsys.readouterr().out


def test_main_creates_the_home_folder_before_taking_the_lock(tmp_path, monkeypatch, capsys):
    home = tmp_path / "new" / "home"
    monkeypatch.setenv("STUDY_TRANSCRIBER_HOME", str(home))
    seen = []
    monkeypatch.setattr("study_transcriber.app.acquire", lambda h: seen.append(h.is_dir()))  # returns None
    assert main([]) == 1
    assert seen == [True]
