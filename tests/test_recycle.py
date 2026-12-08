"""Deleting a note from a plain folder: to the Windows Recycle Bin and only there (design D3, Rules "Deleting in a plain
folder"). Nothing here reaches this laptop's real Recycle Bin: ``conftest.py`` replaces the one real shell call
(``recycle._shell_call``) with one that fails the test, and the single test of the real call runs only on CI's hosted Windows
runner, where the machine is thrown away.

The words are the approved design's own, written out in full so a change to them is a failing test."""

import contextlib
import ctypes
import os
import subprocess
import sys
import threading
import uuid
from pathlib import Path

import pytest
from ci_runner import on_ci_runner
from test_captions_store import make_file_link
from test_delete import file_it
from test_repo import make_dir_link

from transcript_shelf import recycle
from transcript_shelf.commit import DeleteFacts, DeleteResult
from transcript_shelf.recycle import ShellOutcome

BIN_WORDS = ("Not deleted: the Recycle Bin on this drive is off or too small, and Transcript Shelf never deletes a note for "
             "good. Delete it yourself in File Explorer if you're sure.")
FAILED_WORDS = ("Not deleted: Windows could not move the note to the Recycle Bin, so nothing was changed. Try again in a "
                "moment.")
CHANGED_WORDS = "Not deleted: the note changed while the question was open. Open it again from the board."
FOLDER_WORDS = "It goes to the Recycle Bin. You can restore it from there."
# What the shell is asked for, as the flags are written in Microsoft's headers (shellapi.h and ShObjIdl_core.h), not as
# recycle.py names them: FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI, FOF_NO_CONNECTED_ELEMENTS,
# FOF_WANTNUKEWARNING, FOFX_RECYCLEONDELETE, FOFX_EARLYFAILURE.
EXPECTED_FLAGS = 0x0004 | 0x0010 | 0x0040 | 0x0400 | 0x2000 | 0x4000 | 0x00080000 | 0x00100000
TSF_RECYCLE = 0x80
GUID = "{11111111-2222-3333-4444-555555555555}"  # a made-up volume name
VOLUME_KEY = rf"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume\{GUID}"
POLICY_KEY = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"
E_ABORT = 0x80004004
E_NOINTERFACE = 0x80004002
IID_UNKNOWN = "00000000-0000-0000-C000-000000000046"
IID_SINK = "04b0f1a7-9490-44bc-96e1-4296a31252e2"
RECYCLED = ShellOutcome(0, False, False, True)


class Shell:
    """The one real shell call, replaced: records what it was asked, and (like the real one) takes the file away unless told
    not to."""

    def __init__(self, outcome: ShellOutcome = RECYCLED, *, remove: bool = True, error: Exception | None = None):
        self.outcome = outcome
        self.remove = remove
        self.error = error
        self.calls: list[tuple[str, int]] = []

    def __call__(self, path: str, flags: int) -> ShellOutcome:
        self.calls.append((path, flags))
        if self.error is not None:
            raise self.error
        if self.remove:
            os.unlink(path)
        return self.outcome


@pytest.fixture
def shell(monkeypatch):
    fake = Shell()
    monkeypatch.setattr(recycle, "_shell_call", fake)
    return fake


@pytest.fixture
def bin_on(monkeypatch):
    """The drive's own settings say the Recycle Bin takes it (those are tested on their own, below)."""
    monkeypatch.setattr(recycle, "_bin_will_take", lambda path: True)


@pytest.fixture
def folder(tmp_path):
    return tmp_path / "folder"


@pytest.fixture
def note(folder):
    """A note in a plain folder, as the tool writes it; its name in the folder."""
    return file_it(folder, committed=False)


# ---- the call ---------------------------------------------------------------------------------------------------------

def test_the_call_gets_the_checked_absolute_path_and_the_recycle_only_settings(shell, bin_on, folder, note):
    path = folder / note
    result = recycle.to_recycle_bin(path)
    assert result == recycle.RecycleResult(True, "It's in the Recycle Bin.")
    assert len(shell.calls) == 1 and not path.exists()
    sent, flags = shell.calls[0]
    assert sent == str(path) and Path(sent).is_absolute()  # fully qualified: Windows ignores the undo flag for a short path
    assert flags == EXPECTED_FLAGS == recycle.RECYCLE_FLAGS
    assert flags & 0x0040 and flags & 0x00080000  # allow undo, and recycle on delete
    assert flags & 0x4000 and flags & 0x0400  # a warning if it would be destroyed, and no error box of Windows' own


def test_a_relative_path_is_refused_before_the_call(shell, bin_on, folder, note, monkeypatch):
    monkeypatch.chdir(folder)
    result = recycle.to_recycle_bin(Path(note))
    assert result == recycle.RecycleResult(False, CHANGED_WORDS)
    assert shell.calls == [] and (folder / note).is_file()


def test_the_recycle_request_is_the_one_the_shell_headers_define():
    assert recycle.TSF_DELETE_RECYCLE_IF_POSSIBLE == TSF_RECYCLE  # ShObjIdl_core.h: TSF_DELETE_RECYCLE_IF_POSSIBLE = 0x80


# ---- the drive's own settings: refuse rather than delete for good ---------------------------------------------------

class Settings:
    """What Windows says of the drive: its kind, its volume name and the DWORD values of the registry, each lookup recorded."""

    def __init__(self, monkeypatch, *, kind=3, guid=GUID, values=None):
        self.values = values or {}
        self.lookups: list[tuple[str, str, str]] = []
        monkeypatch.setattr(recycle, "_drive_type", lambda root: kind)
        monkeypatch.setattr(recycle, "_volume_guid", lambda root: guid)
        monkeypatch.setattr(recycle, "_read_dword", self.read)

    def read(self, hive, subkey, name):
        self.lookups.append((hive, subkey, name))
        found = self.values.get((hive, subkey, name))
        if isinstance(found, Exception):
            raise found
        return found


@pytest.fixture
def small(tmp_path):
    path = tmp_path / "small.md"
    path.write_bytes(b"x" * 1000)
    return path


def test_the_settings_let_a_note_through_when_the_bin_is_on(monkeypatch, small):
    settings = Settings(monkeypatch)  # a fixed drive, nothing set: Windows' own defaults, the Recycle Bin is on
    assert recycle._bin_will_take(small) is True
    assert sorted(settings.lookups) == sorted([  # (a check that stopped reading would pass the refusals below by luck)
        ("HKCU", POLICY_KEY, "NoRecycleFiles"), ("HKLM", POLICY_KEY, "NoRecycleFiles"),
        ("HKCU", VOLUME_KEY, "NukeOnDelete"), ("HKCU", VOLUME_KEY, "MaxCapacity")])
    Settings(monkeypatch, values={("HKCU", VOLUME_KEY, "NukeOnDelete"): 0, ("HKCU", VOLUME_KEY, "MaxCapacity"): 1,
                                  ("HKCU", POLICY_KEY, "NoRecycleFiles"): 0})  # set, and fine: 1000 bytes fit in 1 MB
    assert recycle._bin_will_take(small) is True


@pytest.mark.parametrize("name, settings", [
    ("a removable drive", dict(kind=2)),
    ("a network drive", dict(kind=4)),
    ("a drive of a kind Windows cannot tell", dict(kind=0)),
    ("a volume with no name", dict(guid=None)),
    ("the drive's Recycle Bin turned off", dict(values={("HKCU", VOLUME_KEY, "NukeOnDelete"): 1})),
    ("the drive's Recycle Bin too small", dict(values={("HKCU", VOLUME_KEY, "MaxCapacity"): 0})),
    ("the policy for this user", dict(values={("HKCU", POLICY_KEY, "NoRecycleFiles"): 1})),
    ("the policy for this machine", dict(values={("HKLM", POLICY_KEY, "NoRecycleFiles"): 1})),
    ("a setting that cannot be read", dict(values={("HKCU", VOLUME_KEY, "NukeOnDelete"): PermissionError("no")})),
])
def test_when_the_recycle_bin_would_not_take_it_nothing_is_deleted_and_the_reply_says_why(
        name, settings, monkeypatch, shell, folder, note):
    Settings(monkeypatch, **settings)
    path = folder / note
    before = path.read_bytes()
    result = recycle.to_recycle_bin(path)
    assert result == recycle.RecycleResult(False, BIN_WORDS), name
    assert shell.calls == [] and path.read_bytes() == before  # the shell was never asked: the file is as it was


def test_a_note_bigger_than_the_drives_recycle_bin_is_not_deleted(monkeypatch, shell, tmp_path):
    big = tmp_path / "big.md"
    big.write_bytes(b"x" * (1024 * 1024 + 1))
    Settings(monkeypatch, values={("HKCU", VOLUME_KEY, "MaxCapacity"): 1})  # the Recycle Bin holds 1 MB
    assert recycle.to_recycle_bin(big) == recycle.RecycleResult(False, BIN_WORDS)
    assert shell.calls == [] and big.is_file()
    big.write_bytes(b"x" * 1024 * 1024)  # exactly as big as it holds
    assert recycle._bin_will_take(big) is True


def test_a_path_with_no_drive_letter_is_never_recycled(monkeypatch, shell, folder, note):
    Settings(monkeypatch)
    assert recycle._bin_will_take(Path(r"\\server\share\x.md")) is False  # a share has no Recycle Bin of its own
    assert shell.calls == []


def test_the_sink_refuses_a_delete_that_is_not_a_recycle(shell, bin_on, folder, note):
    path = folder / note
    shell.remove = False
    shell.outcome = ShellOutcome(recycle.E_ABORT_SIGNED, True, True, False)  # the sink said no, as the shell reports it
    assert recycle.to_recycle_bin(path) == recycle.RecycleResult(False, BIN_WORDS)
    assert path.is_file()


# ---- when the call goes wrong ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name, outcome, error", [
    ("a failed result", ShellOutcome(-2147467259, False, False, False), None),
    ("an aborted operation that still said yes", ShellOutcome(0, True, False, False), None),
    ("an exception from the call", None, OSError("the shell could not be reached")),
    ("a call that said yes and left the file", RECYCLED, None),
])
def test_a_failed_or_aborted_call_reports_and_leaves_the_file(name, outcome, error, shell, bin_on, folder, note):
    path = folder / note
    before = path.read_bytes()
    shell.remove = False
    shell.error = error
    if outcome is not None:
        shell.outcome = outcome
    result = recycle.to_recycle_bin(path)
    assert result == recycle.RecycleResult(False, FAILED_WORDS), name
    assert len(shell.calls) == 1 and path.read_bytes() == before


FOR_GOOD = "Deleted for good: Windows deleted How to tie a bowline knot instead of moving it to the Recycle Bin."


def test_a_file_that_went_with_no_item_in_the_recycle_bin_is_said_to_be_gone_for_good(shell, bin_on, folder, note):
    path = folder / note
    shell.outcome = ShellOutcome(0, False, False, False)  # gone, and psiNewlyCreated was NULL: nothing is in the Recycle Bin
    result = recycle.to_recycle_bin(path, "How to tie a bowline knot")
    assert result.ok and result.for_good and not path.exists()  # the note has left the folder: the board must hear of it
    assert result.message == FOR_GOOD  # and is not told to look in the Recycle Bin



def test_a_call_that_errored_after_the_file_left_is_never_called_gone_for_good(shell, bin_on, folder, note):
    """Re-check N2: an erroring call may still have put the note in the Recycle Bin, so the cautious words, not "for good"."""
    shell.outcome = ShellOutcome(-2147467259, True, False, False)  # gone with the call failing: nothing reported recycled
    result = recycle.to_recycle_bin(folder / note, "How to tie a bowline knot")
    assert result == recycle.RecycleResult(True, recycle.UNCONFIRMED_WORDS)
    assert not (folder / note).exists()


def test_a_folder_delete_that_went_for_good_says_so_in_its_own_words(shell, bin_on, folder, note):
    shell.outcome = ShellOutcome(0, False, False, False)
    done = recycle.delete_folder_note(folder, note)
    assert done == DeleteResult(True, FOR_GOOD)  # the title from the note, never a second "Deleted:" in front
    assert "Recycle Bin, so look" not in done.message


def test_a_file_in_the_recycle_bin_with_a_call_that_failed_is_still_said_plainly(shell, bin_on, folder, note):
    shell.outcome = ShellOutcome(-2147467259, False, False, True)  # an item is in the Recycle Bin, yet the call says it failed
    result = recycle.to_recycle_bin(folder / note, "T")
    assert result.ok and not result.for_good and result.message == (
        "Windows did not say it went to the Recycle Bin, so look there before counting on getting it back.")


def test_a_folder_named_like_a_note_or_a_link_is_refused_before_the_call(shell, bin_on, tmp_path, monkeypatch):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    real = elsewhere / "real.md"
    real.write_text("outside", encoding="utf-8")
    (tmp_path / "x.md").mkdir()  # a folder named like a note
    make_file_link(tmp_path / "link.md", real, monkeypatch)  # a link to a file (a stand-in where links cannot be made)
    make_dir_link(tmp_path / "junction.md", elsewhere)  # a junction (or link) to a folder
    for name in ("x.md", "link.md", "junction.md", "missing.md"):
        assert recycle.to_recycle_bin(tmp_path / name) == recycle.RecycleResult(False, CHANGED_WORDS), name
    assert shell.calls == [] and real.read_text(encoding="utf-8") == "outside" and (tmp_path / "x.md").is_dir()


def test_a_test_that_reaches_the_real_recycle_bin_fails(bin_on, folder, note):
    """The guard of ``conftest.py`` is in force here (no ``shell`` fixture): the call looked up at call time is the one that
    fails the test, however the function was imported."""
    path = folder / note
    imported = recycle.to_recycle_bin  # imported before and used later: the lookup of the shell call is at the call
    with pytest.raises(pytest.fail.Exception) as caught:
        imported(path)
    assert "real Recycle Bin" in str(caught.value) and path.is_file()


class Item:
    """A collected test, as far as the collection hook looks at it."""

    def __init__(self, marked: bool):
        self.marked = marked
        self.added: list = []

    def get_closest_marker(self, name):
        return object() if self.marked and name == "windows_runner" else None

    def add_marker(self, marker):
        self.added.append(marker)


def test_the_marked_test_is_skipped_on_a_laptop_and_runs_on_the_hosted_runner():
    from conftest import collect_windows_runner_tests

    marked, other = Item(True), Item(False)
    collect_windows_runner_tests([marked, other], {}, "win32")  # a laptop
    assert len(marked.added) == 1 and other.added == []  # counted: exactly the one marked test is skipped
    marked = Item(True)
    collect_windows_runner_tests([marked], {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}, "win32")
    assert marked.added == []  # it runs there
    for env, platform in [({"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "self-hosted"}, "win32"),  # somebody's own PC
                          ({"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}, "linux")]:  # not Windows
        marked = Item(True)
        collect_windows_runner_tests([marked], env, platform)
        assert len(marked.added) == 1, (env, platform)


@pytest.mark.parametrize("env", [
    {"GITHUB_ACTIONS": "true"},  # the name of the runner's kind missing
    {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": ""},  # empty
    {"GITHUB_ACTIONS": "true", "RUNNER_KIND": "github-hosted"},  # renamed
    {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "something-new"},
])
def test_on_actions_a_runner_that_is_not_recognised_stops_the_run_instead_of_skipping_the_proof(env):
    """CI's summary would show one more skip among many, and the real call would be unproved with a green run."""
    from conftest import collect_windows_runner_tests

    marked = Item(True)
    with pytest.raises(pytest.UsageError, match="windows_runner"):
        collect_windows_runner_tests([marked, Item(False)], env, "win32")
    assert marked.added == []
    collect_windows_runner_tests([Item(False)], env, "win32")  # a run with no such test has nothing to lose


def test_the_ci_runner_condition_is_the_hosted_windows_runner_only():
    hosted = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}
    assert on_ci_runner(hosted, "win32") is True
    assert on_ci_runner({}, "win32") is False  # a laptop
    assert on_ci_runner(hosted, "linux") is False
    assert on_ci_runner({"GITHUB_ACTIONS": "true"}, "win32") is False  # no word of where it runs
    assert on_ci_runner({**hosted, "RUNNER_ENVIRONMENT": "self-hosted"}, "win32") is False  # somebody's own PC
    assert on_ci_runner({**hosted, "GITHUB_ACTIONS": "false"}, "win32") is False


# ---- the sink: a COM object the shell calls into, tested through its own vtable (the shell is not involved) ------------

def vcall(pointer, index, restype, argtypes, *args):
    """Call method ``index`` of the COM object at ``pointer`` the way the shell does: the object's first word is its table."""
    table = ctypes.cast(pointer, ctypes.POINTER(ctypes.c_void_p))[0]
    function = ctypes.cast(table, ctypes.POINTER(ctypes.c_void_p))[index]
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(function)(pointer, *args)


def hr(value: int) -> int:
    return value & 0xFFFFFFFF


def query(pointer, iid: str):
    wanted = ctypes.create_string_buffer(uuid.UUID(iid).bytes_le)
    out = ctypes.c_void_p()
    code = vcall(pointer, 0, ctypes.c_long, [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)], ctypes.addressof(wanted),
                 ctypes.byref(out))
    return hr(code), out.value


def pre_delete(pointer, flags):
    return hr(vcall(pointer, 11, ctypes.c_long, [ctypes.c_uint32, ctypes.c_void_p], flags, 1))


def post_delete(pointer, flags, result, newly):
    return hr(vcall(pointer, 12, ctypes.c_long, [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p], flags, 1,
                    result, newly))


@pytest.mark.skipif(sys.platform != "win32", reason="COM objects of the Windows shell")
def test_the_sink_answers_the_shell_for_its_own_interface_and_no_other():
    sink = recycle._Sink()
    pointer = sink.pointer
    assert query(pointer, IID_SINK) == (0, pointer) and query(pointer, IID_UNKNOWN) == (0, pointer)
    code, found = query(pointer, "947aab5f-0a5c-4c13-b4d6-4bf7836fc9f8")  # IFileOperation: not this object
    assert code == E_NOINTERFACE and found is None
    assert vcall(pointer, 1, ctypes.c_ulong, []) >= 1 and vcall(pointer, 2, ctypes.c_ulong, []) >= 0  # AddRef, Release
    for index, argtypes, args in [(3, [], []), (4, [ctypes.c_long], [0]), (15, [ctypes.c_uint, ctypes.c_uint], [1, 1]),
                                  (16, [], []), (17, [], []), (18, [], [])]:  # the methods that only say "go on"
        assert vcall(pointer, index, ctypes.c_long, argtypes, *args) == 0, index


@pytest.mark.skipif(sys.platform != "win32", reason="COM objects of the Windows shell")
def test_the_sink_says_no_to_a_delete_that_does_not_ask_to_recycle():
    sink = recycle._Sink()
    assert pre_delete(sink.pointer, TSF_RECYCLE) == 0 and not sink.refused
    for flags in (0, 0x1, 0x100, 0x7F, 0xFFFFFF00):  # anything without the recycle request
        sink = recycle._Sink()
        assert pre_delete(sink.pointer, flags) == E_ABORT, hex(flags)  # "the delete and all pending after it are canceled"
        assert sink.refused
    sink = recycle._Sink()
    assert pre_delete(sink.pointer, 0xFFFFFFFF) == 0 and not sink.refused  # the request among others still asks to recycle


@pytest.mark.skipif(sys.platform != "win32", reason="COM objects of the Windows shell")
def test_a_sink_that_breaks_while_deciding_says_no(monkeypatch):
    sink = recycle._Sink()
    monkeypatch.setattr(recycle, "_asks_to_recycle", lambda flags: 1 / 0)  # an exception inside a callback reads as success
    assert pre_delete(sink.pointer, TSF_RECYCLE) == E_ABORT and sink.refused


@pytest.mark.skipif(sys.platform != "win32", reason="COM objects of the Windows shell")
def test_the_sink_knows_a_note_was_recycled_only_when_the_shell_gives_the_item_in_the_bin():
    for result, newly, recycled in [(0, 12345, True), (0, None, False), (-2147467259, 12345, False)]:
        sink = recycle._Sink()
        assert post_delete(sink.pointer, TSF_RECYCLE, result, newly) == 0  # never stops the rest by its own answer
        assert sink.recycled is recycled, (result, newly)
    assert recycle._Sink().recycled is False  # nothing happened: nothing was recycled


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shell objects")
def test_the_shell_objects_take_the_queued_delete_and_it_is_never_performed(tmp_path):
    """The plumbing in front of the one real action (create the operation, set its flags, hand it the sink, queue one
    item) is run against the real shell, and the operation is let go without ``PerformOperations``: Microsoft's own words,
    "the actual renaming is done when you call PerformOperations", apply to a delete. The file is not touched."""
    target = tmp_path / "MU-queued-only.md"
    target.write_bytes(b"made up")
    sink = recycle._Sink()
    with recycle._apartment():
        operation = recycle._queue_delete(str(target), recycle.RECYCLE_FLAGS, sink)
        operation.close()
    assert target.read_bytes() == b"made up" and not sink.refused and not sink.recycled


def in_fresh_thread(work, timeout: float = 30.0):
    """Run ``work()`` on a thread of its own (as the app's delete job does) and give back what it returned or raised."""
    box: dict = {}

    def run():
        try:
            box["value"] = work()
        except BaseException as error:  # handed back to the test
            box["error"] = error

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), "the thread did not end (a dialog waiting for an answer?)"
    if "error" in box:
        raise box["error"]
    return box["value"]


@pytest.mark.skipif(sys.platform != "win32", reason="COM of the Windows shell")
def test_a_thread_already_in_a_multithreaded_apartment_is_refused_not_used(tmp_path, monkeypatch):
    """Microsoft: IFileOperation "can only be applied in a single-threaded apartment". A thread that has COM in the other
    mode (RPC_E_CHANGED_MODE) makes the call raise before the shell is asked anything, so the answer is FAILED_WORDS. The
    real call is reached through conftest's kept copy, with the step after the apartment replaced by one that fails the test:
    whatever this test does, nothing is ever sent to the shell."""
    from conftest import REAL_SHELL_CALL

    target = tmp_path / "MU-never-asked.md"
    target.write_bytes(b"made up")

    def reached_the_shell(*args, **kwargs):
        raise AssertionError("the call went on to the shell from a multithreaded apartment")

    monkeypatch.setattr(recycle, "_queue_delete", reached_the_shell)

    def work():
        ole32 = ctypes.WinDLL("ole32")
        ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        ole32.CoInitializeEx.restype = ctypes.c_long
        assert ole32.CoInitializeEx(None, 0) in (0, 1)  # COINIT_MULTITHREADED: this thread is in the MTA
        try:
            with pytest.raises(OSError, match="CoInitializeEx"):
                with recycle._apartment():
                    pass
            with pytest.raises(OSError, match="CoInitializeEx"):
                REAL_SHELL_CALL(str(target), recycle.RECYCLE_FLAGS)
        finally:
            ole32.CoUninitialize()

    in_fresh_thread(work)
    assert target.read_bytes() == b"made up"


def test_the_recycle_bin_query_structure_is_laid_out_as_the_headers_say():
    """shellapi.h packs to one byte only ``#if !defined(_WIN64)``: on 64-bit it is a DWORD, 4 bytes of padding and two
    64-bit numbers (24 bytes); on 32-bit, 20."""
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(RecycleBinInfo) == 24
        assert (RecycleBinInfo.size.offset, RecycleBinInfo.items.offset) == (8, 16)
    else:
        assert ctypes.sizeof(RecycleBinInfo) == 20
        assert (RecycleBinInfo.size.offset, RecycleBinInfo.items.offset) == (4, 12)


# ---- the readers of Windows' own settings (read only: nothing here touches a Recycle Bin) ---------------------------------

@pytest.mark.skipif(sys.platform != "win32", reason="Windows settings")
def test_the_real_readers_answer_for_the_drive_of_a_temp_folder(tmp_path):
    root = tmp_path.anchor
    assert recycle._drive_type(root) in (2, 3, 4, 5, 6)  # something Windows names (not 0 "unknown" or 1 "no root")
    found = recycle._volume_guid(root)
    assert found is None or (found.startswith("{") and found.endswith("}") and len(found) == 38)
    assert recycle._read_dword("HKCU", r"Software\MU-Not-A-Key", "MU-Not-A-Value") is None  # absent is None, not an error
    assert recycle._read_dword("HKLM", r"Software\MU-Not-A-Key", "MU-Not-A-Value") is None


# ---- folder mode: the same checked path, no git, the words of the design -------------------------------------------------

def test_folder_mode_delete_makes_no_git_call(shell, bin_on, folder, note, monkeypatch):
    from transcript_shelf import proc

    calls = []
    real_run, real_popen = subprocess.run, subprocess.Popen

    def recording_run(*a, **k):
        calls.append(("subprocess.run", a))
        return real_run(*a, **k)

    def recording_popen(*a, **k):
        calls.append(("Popen", a))
        return real_popen(*a, **k)

    monkeypatch.setattr(subprocess, "run", recording_run)
    monkeypatch.setattr(subprocess, "Popen", recording_popen)
    # A positive control: a real git call, made the way commit.py and repo.py make theirs (``proc.run``, bound by name in
    # them), is seen by these recorders. Without it, an empty list below could mean the recorders see nothing.
    assert proc.run(["git", "--version"]).code == 0
    assert [name for name, _ in calls] == ["Popen"]
    calls.clear()
    facts = recycle.folder_facts(folder, note)
    assert facts == DeleteFacts("How to tie a bowline knot", "youtube", "folder", False)
    done = recycle.delete_folder_note(folder, note)
    assert done.ok and done.message == "Deleted: How to tie a bowline knot. It's in the Recycle Bin."
    assert calls == [] and not (folder / note).exists() and len(shell.calls) == 1
    assert not (folder / ".git").exists()  # and none was made


def test_folder_mode_delete_refuses_a_junction_platform_folder(shell, bin_on, folder, note, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.md").write_bytes((folder / note).read_bytes())
    (folder / note).unlink()
    (folder / "youtube").rmdir()  # the platform folder is now a junction to somewhere else
    make_dir_link(folder / "youtube", outside)
    rel = "youtube/keep.md"
    assert recycle.delete_folder_note(folder, rel) == DeleteResult(False, CHANGED_WORDS)
    assert recycle.folder_facts(folder, rel) == CHANGED_WORDS
    assert shell.calls == [] and (outside / "keep.md").is_file()  # the outside file is untouched


def test_folder_mode_delete_refuses_a_note_that_is_a_link_or_a_folder(shell, bin_on, folder, note, monkeypatch):
    real = folder / note
    (folder / "youtube" / "2026-12-08-x.md").mkdir()
    make_file_link(folder / "youtube" / "2026-12-08-y.md", real, monkeypatch)
    for name in ("2026-12-08-x.md", "2026-12-08-y.md", "2026-12-08-gone.md"):
        assert recycle.delete_folder_note(folder, f"youtube/{name}") == DeleteResult(False, CHANGED_WORDS), name
    assert recycle.delete_folder_note(folder, "../outside.md") == DeleteResult(False, CHANGED_WORDS)
    assert shell.calls == [] and real.is_file()


def test_a_note_the_checker_refuses_is_still_deleted_to_the_recycle_bin_under_its_file_name(shell, bin_on, folder, note):
    path = folder / note
    path.write_text(path.read_text(encoding="utf-8").replace("type: transcript", "type: note"), encoding="utf-8", newline="")
    facts = recycle.folder_facts(folder, note)  # design D7: nothing else is needed in a folder
    assert facts.kind == "folder" and facts.title == Path(note).stem and facts.platform == "youtube"
    done = recycle.delete_folder_note(folder, note)
    assert done.ok and done.message == f"Deleted: {Path(note).stem}. It's in the Recycle Bin." and not path.exists()


def test_a_refusal_of_the_recycle_bin_is_the_deletes_answer_too(shell, folder, note, monkeypatch):
    Settings(monkeypatch, values={("HKCU", VOLUME_KEY, "NukeOnDelete"): 1})
    assert recycle.delete_folder_note(folder, note) == DeleteResult(False, BIN_WORDS)
    assert shell.calls == [] and (folder / note).is_file()


def test_the_folder_confirm_says_recycle_bin():
    from transcript_shelf.read_screen import delete_words

    assert delete_words(DeleteFacts("T", "tiktok", "folder", False)) == FOLDER_WORDS
    assert delete_words(DeleteFacts("T", "tiktok", "folder", True)) == FOLDER_WORDS  # no edit is saved first in a folder


# ---- the real call, on CI's runner only --------------------------------------------------------------------------------

class RecycleBinInfo(ctypes.Structure):
    """SHQUERYRBINFO (shellapi.h): packed to one byte only on 32-bit (``#if !defined(_WIN64)``), the compiler's own layout on
    64-bit."""

    if ctypes.sizeof(ctypes.c_void_p) == 4:
        _pack_ = 1
    _fields_ = [("cbSize", ctypes.c_uint32), ("size", ctypes.c_int64), ("items", ctypes.c_int64)]


def recycle_bin_items(root: str) -> int:
    """How many items the Recycle Bin of the drive ``root`` holds, asked of Windows (a second reader, apart from the file
    being gone from its folder)."""
    info = RecycleBinInfo()
    info.cbSize = ctypes.sizeof(info)
    code = ctypes.WinDLL("shell32").SHQueryRecycleBinW(ctypes.c_wchar_p(root), ctypes.byref(info))
    assert code == 0, f"SHQueryRecycleBinW said {code:#x}"
    return info.items


@contextlib.contextmanager
def runner_bin_setting(root: str, nuke_on_delete: int):
    """Set "Don't move files to the Recycle Bin" (``NukeOnDelete``) for the drive ``root`` in the current user's registry, and
    put it back as it was (or take it away again) when the block ends. CI's runner only: a machine thrown away after the job.
    Refuses, before touching anything, anywhere else."""
    import winreg

    assert on_ci_runner(dict(os.environ), sys.platform), "this changes a Recycle Bin setting: CI's hosted runner only"
    volume = recycle._volume_guid(root)
    assert volume is not None
    key_path = f"{recycle.VOLUME_KEY}\\{volume}"
    before = recycle._read_dword("HKCU", key_path, "NukeOnDelete")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as key:
        winreg.SetValueEx(key, "NukeOnDelete", 0, winreg.REG_DWORD, nuke_on_delete)
    try:
        yield
    finally:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            if before is None:
                winreg.DeleteValue(key, "NukeOnDelete")
            else:
                winreg.SetValueEx(key, "NukeOnDelete", 0, winreg.REG_DWORD, before)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows settings")
def test_the_runner_setting_helper_refuses_anywhere_but_ci_and_changes_nothing(monkeypatch, tmp_path):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)  # whatever machine this is, it is not CI's runner now
    root = tmp_path.anchor
    key = f"{recycle.VOLUME_KEY}\\{recycle._volume_guid(root)}"
    before = recycle._read_dword("HKCU", key, "NukeOnDelete")
    with pytest.raises(AssertionError, match="CI's hosted runner only"):
        with runner_bin_setting(root, 1):
            pytest.fail("the block must not run")
    assert recycle._read_dword("HKCU", key, "NukeOnDelete") == before  # not touched


@pytest.fixture
def one_real_call_at_a_time():
    """Re-check N1: the real-call tests share the drive's Recycle Bin (its item count, and the "off" setting one of them
    sets), and CI runs tests in several processes; a named Windows mutex lets only one of them in at a time."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel32.ReleaseMutex.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.CreateMutexW(None, False, "Local\\transcript-shelf-tests-real-recycle-bin")
    assert handle, f"CreateMutexW failed: {ctypes.get_last_error()}"
    try:
        assert kernel32.WaitForSingleObject(handle, 120_000) in (0, 0x80), "another real-call test held the Recycle Bin too long"
        try:
            yield
        finally:
            kernel32.ReleaseMutex(handle)
    finally:
        kernel32.CloseHandle(handle)


@pytest.mark.windows_runner
@pytest.mark.usefixtures("one_real_call_at_a_time")
def test_the_real_call_refuses_when_the_drives_recycle_bin_is_off_and_never_hangs_the_job(tmp_path):
    """The configuration the app runs: a fresh thread. With the drive set to "don't move files to the Recycle Bin", the
    shell must not delete the note for good, must not wait on a dialog, and the sink must have been the one to say no. (If this
    fails, the shell recycles "if possible" and then deletes: the choice about FOF_WANTNUKEWARNING goes back to Ariel.)"""
    target = tmp_path / "MU-keep-me.md"
    target.write_bytes(b"made up, to be kept")
    with runner_bin_setting(target.anchor, 1):
        outcome = in_fresh_thread(lambda: recycle._shell_call(str(target), recycle.RECYCLE_FLAGS), timeout=30)
    assert target.read_bytes() == b"made up, to be kept"  # still there: nothing was deleted for good
    assert outcome.refused  # the sink said no, because the shell did not ask to recycle


@pytest.mark.windows_runner
@pytest.mark.usefixtures("one_real_call_at_a_time")
def test_the_real_call_moves_a_file_to_the_recycle_bin_from_a_fresh_thread(tmp_path):
    target = tmp_path / "MU-recycle-me-too.md"
    target.write_bytes(b"made up, for the runner's own Recycle Bin")
    root = target.anchor
    before = recycle_bin_items(root)
    result = in_fresh_thread(lambda: recycle.to_recycle_bin(target), timeout=30)
    assert result == recycle.RecycleResult(True, "It's in the Recycle Bin."), result.message
    assert not target.exists() and recycle_bin_items(root) == before + 1


@pytest.mark.windows_runner
@pytest.mark.usefixtures("one_real_call_at_a_time")
def test_the_real_call_moves_a_file_to_the_recycle_bin(tmp_path):
    target = tmp_path / "MU-recycle-me.md"
    target.write_bytes(b"made up, for the runner's own Recycle Bin")
    root = target.anchor
    before = recycle_bin_items(root)
    result = recycle.to_recycle_bin(target)
    assert result == recycle.RecycleResult(True, "It's in the Recycle Bin."), result.message
    assert not target.exists()  # gone from its folder
    assert recycle_bin_items(root) == before + 1  # and the drive's Recycle Bin holds one more
