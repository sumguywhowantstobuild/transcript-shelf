"""The working folder and the settings file."""

from pathlib import Path

import pytest

from study_transcriber.app import main
from study_transcriber.settings import DEFAULT_WORD_LIST, Settings, SettingsError, home_dir, load_settings

LAPTOP = {"USERPROFILE": r"C:\Users\Ariel", "LOCALAPPDATA": r"C:\Users\Ariel\AppData\Local"}


def write_settings(home: Path, text: str, encoding: str = "utf-8") -> None:
    (home / "settings.env").write_text(text, encoding=encoding)


def test_home_dir_uses_the_override():
    assert home_dir({**LAPTOP, "STUDY_TRANSCRIBER_HOME": r"D:\elsewhere"}) == Path(r"D:\elsewhere")


def test_home_dir_defaults_to_local_app_data():
    assert home_dir(LAPTOP) == Path(r"C:\Users\Ariel\AppData\Local\study-transcriber")


def test_defaults_match_laptop(tmp_path):
    assert load_settings(tmp_path, LAPTOP) == Settings(
        hub=Path(r"C:\Users\Ariel\projects\notes"),
        hub_python=Path(r"C:\Users\Ariel\projects\notes\.venv\Scripts\python.exe"),
        transcripts=Path(r"C:\Users\Ariel\projects\transcripts"),
        transcripts_remote="",
        buzz=Path(r"C:\Users\Ariel\AppData\Local\Programs\Buzz\Buzz.exe"),
        ytdlp=tmp_path / "yt-dlp.exe",
        model_size="small",
        word_list="Claude Code, Claude, Anthropic, n8n, Make, Zapier, GitHub, Python.",
        home=tmp_path,
    )
    assert DEFAULT_WORD_LIST == "Claude Code, Claude, Anthropic, n8n, Make, Zapier, GitHub, Python."


def test_file_overrides_default(tmp_path):
    write_settings(tmp_path, "# my laptop\n\nHUB_PATH = D:\\hub\nBUZZ_MODEL_SIZE=medium\n")
    s = load_settings(tmp_path, LAPTOP)
    assert (s.hub, s.model_size) == (Path(r"D:\hub"), "medium")
    assert s.hub_python == Path(r"D:\hub\.venv\Scripts\python.exe")  # follows the hub unless set
    assert s.buzz == Path(r"C:\Users\Ariel\AppData\Local\Programs\Buzz\Buzz.exe")


def test_hub_python_can_point_elsewhere(tmp_path):
    write_settings(tmp_path, "HUB_PATH=D:\\clone\nHUB_PYTHON=C:\\Users\\Ariel\\projects\\notes\\.venv\\Scripts\\python.exe\n")
    s = load_settings(tmp_path, LAPTOP)
    assert s.hub_python == Path(r"C:\Users\Ariel\projects\notes\.venv\Scripts\python.exe")


def test_transcripts_names_override_the_defaults(tmp_path):
    write_settings(tmp_path, "TRANSCRIPTS_PATH=D:\\scratch\\transcripts\nTRANSCRIPTS_REMOTE=https://example.invalid/t.git\n")
    s = load_settings(tmp_path, LAPTOP)
    assert s.transcripts == Path(r"D:\scratch\transcripts")
    assert s.transcripts_remote == "https://example.invalid/t.git"
    assert s.hub == Path(r"C:\Users\Ariel\projects\notes")  # the hub does not follow the transcripts repo


def test_empty_transcripts_values_keep_the_defaults(tmp_path):
    write_settings(tmp_path, "TRANSCRIPTS_PATH=\nTRANSCRIPTS_REMOTE=\n")
    s = load_settings(tmp_path, LAPTOP)
    assert (s.transcripts, s.transcripts_remote) == (Path(r"C:\Users\Ariel\projects\transcripts"), "")


def test_unknown_name_refused(tmp_path):
    write_settings(tmp_path, "HUB_PATH=D:\\hub\nHUB_PATHS=D:\\typo\n")
    with pytest.raises(SettingsError, match=r"line 2.*HUB_PATHS"):
        load_settings(tmp_path, LAPTOP)


def test_line_without_equals_refused(tmp_path):
    write_settings(tmp_path, "HUB_PATH D:\\hub\n")
    with pytest.raises(SettingsError, match="line 1"):
        load_settings(tmp_path, LAPTOP)


def test_value_with_equals_sign_kept(tmp_path):
    write_settings(tmp_path, "WORD_LIST=Claude, a=b, n8n\n")
    assert load_settings(tmp_path, LAPTOP).word_list == "Claude, a=b, n8n"


def test_empty_value_keeps_the_default(tmp_path):
    write_settings(tmp_path, "HUB_PATH=\nBUZZ_MODEL_SIZE=\n")
    s = load_settings(tmp_path, LAPTOP)
    assert (s.hub, s.model_size) == (Path(r"C:\Users\Ariel\projects\notes"), "small")


def test_file_saved_by_notepad_with_a_bom_is_read(tmp_path):
    write_settings(tmp_path, "HUB_PATH=D:\\hub\n", encoding="utf-8-sig")
    assert load_settings(tmp_path, LAPTOP).hub == Path(r"D:\hub")


def test_file_saved_by_powershell_redirect_gives_a_message(tmp_path):
    write_settings(tmp_path, "HUB_PATH=D:\\hub\n", encoding="utf-16")  # what PowerShell 5.1's > writes
    with pytest.raises(SettingsError, match="could not be read"):
        load_settings(tmp_path, LAPTOP)


def test_a_folder_named_settings_env_gives_a_message(tmp_path):
    (tmp_path / "settings.env").mkdir()
    with pytest.raises(SettingsError, match="could not be read"):
        load_settings(tmp_path, LAPTOP)


@pytest.mark.parametrize("quoted", ['"D:\\my hub"', "'D:\\my hub'"])
def test_value_copied_as_path_loses_its_quotes(tmp_path, quoted):
    write_settings(tmp_path, f"HUB_PATH={quoted}\nWORD_LIST=say \"hi\", n8n\n")
    s = load_settings(tmp_path, LAPTOP)
    assert s.hub == Path(r"D:\my hub")
    assert s.word_list == 'say "hi", n8n'  # only a pair around the whole value is removed


def test_main_stops_on_a_bad_settings_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("STUDY_TRANSCRIBER_HOME", str(tmp_path))
    write_settings(tmp_path, "HUB_PATHS=D:\\typo\n")
    assert main([]) == 1
    assert "HUB_PATHS" in capsys.readouterr().out


def test_main_creates_the_home_folder_before_taking_the_lock(tmp_path, monkeypatch, capsys):
    home = tmp_path / "new" / "home"
    monkeypatch.setenv("STUDY_TRANSCRIBER_HOME", str(home))
    seen = []
    monkeypatch.setattr("study_transcriber.app.acquire", lambda h: seen.append(h.is_dir()))  # returns None
    assert main([]) == 1
    assert seen == [True]
