"""Task 21f, live check L7: does Obsidian know the transcripts folder as a vault? Read from Obsidian's own vault list
(``%APPDATA%\\obsidian\\obsidian.json``), read only. True and False are answers; anything the file does not let us read
safely is None ("don't know", and the button opens as it always did). Every APPDATA here is a temporary folder."""

import json
from pathlib import Path, PureWindowsPath

import pytest

from transcript_shelf.progress import obsidian_knows, obsidian_unknown_reply

FOLDER = Path(r"C:\Users\MU-person\Transcripts")


@pytest.fixture
def appdata(tmp_path, monkeypatch):
    folder = tmp_path / "appdata"
    (folder / "obsidian").mkdir(parents=True)
    monkeypatch.setenv("APPDATA", str(folder))
    return folder


def write_list(appdata: Path, value) -> None:
    (appdata / "obsidian" / "obsidian.json").write_text(json.dumps(value), encoding="utf-8")


def vault(path, **extra) -> dict:
    return {"path": path, "ts": 1764700000000, **extra}


def test_a_folder_in_the_vault_list_is_known(appdata):
    write_list(appdata, {"vaults": {"a1b2": vault(r"C:\Users\MU-other\Notes"), "c3d4": vault(str(FOLDER), open=True)}})
    assert obsidian_knows(FOLDER) is True


def test_a_folder_not_in_a_readable_list_is_not_known(appdata):
    write_list(appdata, {"vaults": {"a1b2": vault(r"C:\Users\MU-other\Notes")}})
    assert obsidian_knows(FOLDER) is False


def test_an_empty_vault_list_is_readable_and_does_not_hold_the_folder(appdata):
    write_list(appdata, {"vaults": {}})
    assert obsidian_knows(FOLDER) is False


@pytest.mark.parametrize("written", [
    r"c:\users\mu-person\transcripts",        # letter case does not matter on Windows
    "C:\\Users\\MU-person\\Transcripts\\",    # a trailing separator
    "C:/Users/MU-person/Transcripts",         # slashes the other way
    "C:\\Users\\MU-person\\.\\Transcripts",   # a dot part
    "C:\\Users\\MU-person\\x\\..\\Transcripts",
])
def test_paths_are_compared_by_windows_rules(appdata, written):
    write_list(appdata, {"vaults": {"a": vault(written)}})
    assert obsidian_knows(FOLDER) is True
    assert obsidian_knows(PureWindowsPath(FOLDER)) is True  # a path of the other kind is compared the same way


@pytest.mark.parametrize("written", [
    r"C:\Users\MU-person\Transcripts2", r"C:\Users\MU-person\Transcripts\inner", r"C:\Users\MU-person\Trans",
    r"D:\Users\MU-person\Transcripts", r"\\MU-server\share\Transcripts",
])
def test_only_the_folder_or_a_vault_holding_it_counts(appdata, written):
    write_list(appdata, {"vaults": {"a": vault(written)}})
    assert obsidian_knows(FOLDER) is False


@pytest.mark.parametrize("written", [r"C:\Users\MU-person", "c:/users/mu-person/", r"C:\Users"])
def test_a_vault_that_contains_the_folder_counts_as_knowing_it(appdata, written):
    """Plan 4 design D2: the transcripts folder inside a larger vault opens there (Obsidian matches ``path`` against the vault
    that holds it and opens the rest as the file)."""
    write_list(appdata, {"vaults": {"a": vault(written)}})
    assert obsidian_knows(FOLDER) is True


def test_no_vault_entry_is_looked_up_on_the_file_system(appdata, monkeypatch):
    """Review finding 8: the paths are compared as text. A listed share that is gone (or a server that would be asked to
    sign in) is never touched because the button was pressed for a local folder."""
    import os

    write_list(appdata, {"vaults": {"a": vault(r"\\MU-server.invalid\share\Notes"), "b": vault(r"X:\MU-gone-drive\Notes"),
                                    "c": vault(str(FOLDER))}})

    def refused(*args, **kwargs):
        raise AssertionError("the file system was asked about a vault path")

    with monkeypatch.context() as patched:  # undone before pytest's own file work
        for owner, name in ((os.path, "realpath"), (os.path, "exists"), (os.path, "isdir"), (os.path, "samefile"),
                            (os, "lstat"), (os, "scandir"), (os, "listdir")):
            patched.setattr(owner, name, refused)
        assert obsidian_knows(FOLDER) is True  # a hit found after the share entry, with no lookup of it
        write_list(appdata, {"vaults": {"a": vault(r"\\MU-server.invalid\share\Notes"),
                                        "b": vault(r"X:\MU-gone-drive\Notes")}})
        assert obsidian_knows(FOLDER) is False


def test_a_missing_file_is_not_known_either_way(appdata):
    assert obsidian_knows(FOLDER) is None


def test_no_appdata_is_not_known_either_way(monkeypatch):
    monkeypatch.delenv("APPDATA", raising=False)
    assert obsidian_knows(FOLDER) is None


def test_a_file_that_cannot_be_read_is_not_known_either_way(appdata):
    (appdata / "obsidian" / "obsidian.json").mkdir()  # a folder where the file should be
    assert obsidian_knows(FOLDER) is None


@pytest.mark.parametrize("content", [
    b"", b"{", b"not json", b"\xff\xfe\x00bad", b"null", b"[]", b'"vaults"', b"5",
    b"{}", b'{"vaults": null}', b'{"vaults": []}', b'{"vaults": "x"}', b'{"vaults": 5}',
    b'{"other": {"a": {"path": "C:\\\\x"}}}',
])
def test_an_unknown_shape_is_not_known_either_way(appdata, content):
    (appdata / "obsidian" / "obsidian.json").write_bytes(content)
    assert obsidian_knows(FOLDER) is None


@pytest.mark.parametrize("entry", [None, 5, "C:\\x", ["C:\\x"], {}, {"ts": 1}, {"path": None}, {"path": 5}, {"path": ["C:\\x"]},
                                   {"path": "bad\x00path"}, {"path": ""}, {"path": "   "}, {"path": "Transcripts"},
                                   {"path": "Transcripts\\inner"}, {"path": "..\\Transcripts"}, {"path": "C:Transcripts"}])
def test_an_entry_of_an_unknown_shape_makes_a_miss_unknown_but_not_a_hit(appdata, entry):
    write_list(appdata, {"vaults": {"a": entry, "b": vault(r"C:\Users\MU-other\Notes")}})
    assert obsidian_knows(FOLDER) is None  # the list cannot be trusted to be complete
    write_list(appdata, {"vaults": {"a": entry, "b": vault(str(FOLDER))}})
    assert obsidian_knows(FOLDER) is True  # but a folder that is listed is listed


def test_a_list_too_big_to_be_obsidians_is_not_read(appdata):
    (appdata / "obsidian" / "obsidian.json").write_text(
        json.dumps({"vaults": {"a": vault(str(FOLDER))}, "pad": "x" * 2_000_000}), encoding="utf-8")
    assert obsidian_knows(FOLDER) is None


def test_the_list_is_only_read(appdata):
    write_list(appdata, {"vaults": {"a": vault(r"C:\Users\MU-other\Notes")}})
    path = appdata / "obsidian" / "obsidian.json"
    before = (path.read_bytes(), path.stat().st_mtime_ns, sorted(p.name for p in path.parent.iterdir()))
    obsidian_knows(FOLDER)
    assert (path.read_bytes(), path.stat().st_mtime_ns, sorted(p.name for p in path.parent.iterdir())) == before


def test_the_reply_says_what_to_do_in_the_tools_words_and_offers_the_folder_to_copy():
    reply = obsidian_unknown_reply(FOLDER)
    assert reply.text == ("Obsidian doesn't know this folder yet. In Obsidian, use Open folder as vault on "
                          f"{FOLDER}, then press Open in Obsidian again.")
    assert reply.copy == str(FOLDER) and reply.kind == "plain" and reply.note is None and reply.again is None


def test_the_list_is_looked_up_by_the_folder_given(appdata):
    write_list(appdata, {"vaults": {"a": vault(str(FOLDER))}})
    assert obsidian_knows(FOLDER) is True and obsidian_knows(Path(r"C:\Users\MU-person\Other")) is False
