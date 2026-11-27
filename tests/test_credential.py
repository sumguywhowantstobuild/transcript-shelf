"""The laptop key in Windows Credential Manager. The tests marked ``real_store`` go through the real API under the per-test
target the autouse fixture (conftest.py) swaps in; the others get an in-memory store behind the same functions (see
``fake_credential.py``). Nothing here touches the real target, and what a test stores is removed when it ends."""

import subprocess
import threading
import traceback

import pytest

from study_transcriber import credential
from study_transcriber.credential import CredentialError

ORIGINAL_TARGET = credential.target


def listed(target: str) -> str:
    """What Windows itself says is stored under ``target`` (an independent view of the real store)."""
    done = subprocess.run(["cmdkey", f"/list:{target}"], capture_output=True, text=True, timeout=30,
                          stdin=subprocess.DEVNULL)
    return done.stdout


@pytest.mark.real_store
def test_credential_round_trip_and_delete(credential_target, canary):
    assert credential.target() == credential_target
    assert credential.load() is None and credential.exists() is False
    assert credential.delete() is False  # nothing there: not an error, just "nothing was removed"
    credential.save(canary)
    assert credential.load() == canary
    assert credential.exists() is True
    shown = listed(credential_target)
    assert credential_target in shown and "Local machine persistence" in shown  # kept on this machine only
    assert canary not in shown  # the store never prints a secret
    credential.save(canary[::-1])  # saving again replaces it
    assert credential.load() == canary[::-1]
    assert credential.delete() is True
    assert credential.load() is None and credential.exists() is False
    assert "NONE" in listed(credential_target)


@pytest.mark.real_store
def test_a_secret_with_other_characters_comes_back_exactly(canary):
    odd = canary + "é€"
    credential.save(odd)
    assert credential.load() == odd


def test_tests_never_use_the_real_target(credential_target):
    assert credential.PRODUCTION_TARGET == "study-transcriber/inbox-key"
    assert credential_target != credential.PRODUCTION_TARGET
    assert credential.target() != credential.PRODUCTION_TARGET
    assert credential_target.startswith("study-transcriber/test-")


def test_the_production_target_is_what_the_function_answers_without_the_fixture():
    assert ORIGINAL_TARGET() == "study-transcriber/inbox-key"  # taken at import, before any fixture swapped it


def test_the_fixtures_target_is_new_for_each_test(credential_target):
    assert credential_target.removeprefix("study-transcriber/test-") not in _seen
    _seen.add(credential_target.removeprefix("study-transcriber/test-"))


_seen: set[str] = set()


@pytest.mark.parametrize("secret", ["", None, 5])
def test_an_empty_or_odd_secret_is_refused(secret):
    with pytest.raises((ValueError, TypeError)):
        credential.save(secret)
    assert credential.load() is None


def test_a_secret_too_big_for_the_store_is_an_error_without_the_secret(canary):
    big = canary * 200
    with pytest.raises(CredentialError) as error:
        credential.save(big)
    assert canary not in str(error.value) and canary not in repr(error.value)
    assert canary not in "".join(traceback.format_exception(error.value))
    assert error.value.__cause__ is None and error.value.__suppress_context__
    assert credential.load() is None


def test_the_buffer_that_held_the_secret_is_cleared_after_the_call(canary, monkeypatch):
    seen = []
    real = credential._clear

    def spy(buffer):
        seen.append((buffer, bytes(buffer)))
        real(buffer)

    monkeypatch.setattr(credential, "_clear", spy)
    credential.save(canary)
    assert seen, "the buffer was never cleared"
    for buffer, before in seen:
        assert canary.encode("utf-16-le") in before  # it did hold the secret at the call
        assert bytes(buffer) == bytes(len(buffer))  # and is all zeros now


def test_a_failing_store_gives_a_fixed_message(monkeypatch, canary):
    monkeypatch.setattr(credential, "_write", lambda *args: False)
    with pytest.raises(CredentialError) as error:
        credential.save(canary)
    assert canary not in str(error.value)
    assert str(error.value) == credential.SAVE_FAILED


def test_a_write_the_store_dropped_or_refused_is_tried_again(monkeypatch, canary):
    """Under load Credential Manager was seen to refuse a write, and to answer "done" for one it never kept (one in a few
    hundred, with six programs hammering it). A save counts only once the key reads back; until then it is tried again."""
    real = credential._write
    calls = []

    def flaky(name, buffer):
        calls.append(len(calls))
        if len(calls) == 1:
            return False  # refused
        if len(calls) == 2:
            return True  # said done, kept nothing
        return real(name, buffer)

    monkeypatch.setattr(credential, "_write", flaky)
    monkeypatch.setattr(credential, "_RETRY_SECONDS", 0.001)
    credential.save(canary)
    assert len(calls) == 3 and credential.load() == canary


def test_a_key_that_never_reads_back_is_an_error_not_a_saved_key(monkeypatch, canary):
    monkeypatch.setattr(credential, "_write", lambda name, buffer: True)  # always "done", never kept
    monkeypatch.setattr(credential, "_RETRY_SECONDS", 0.001)
    with pytest.raises(CredentialError) as error:
        credential.save(canary)
    assert str(error.value) == credential.SAVE_FAILED and canary not in str(error.value)
    assert credential.load() is None and credential.exists() is False


def test_a_stored_key_that_differs_is_not_taken_for_the_one_just_written(monkeypatch, canary):
    credential.save(canary[::-1])
    monkeypatch.setattr(credential, "_write", lambda name, buffer: True)  # the old key stays, whatever "done" says
    monkeypatch.setattr(credential, "_RETRY_SECONDS", 0.001)
    with pytest.raises(CredentialError):
        credential.save(canary)
    assert credential.load() == canary[::-1]


def test_the_end_of_test_drain_finishes_a_held_up_key_job_while_the_tests_name_is_still_current(canary):
    """A key check a failed test left waiting on a fake GitHub is let go and waited for before the test's entry is
    removed, so it writes (if it writes) under this test's name and is cleaned up with it, never under a later one."""
    from fake_github import FakeGitHub, drain, response

    from study_transcriber.background import Background

    fake = FakeGitHub({("GET", "/repos/o/n"): response(200, {"private": True})})
    fake.block = threading.Event()
    bg = Background()
    ticket = bg.submit(lambda: (fake("GET", "/repos/o/n", canary), credential.save(canary)))
    assert fake.entered.wait(5) and not ticket.done  # held up, as a failed test would leave it
    assert drain([bg]) == []
    assert ticket.done and ticket.error is None and not bg.alive()
    assert credential.load() == canary  # it wrote, under this test's name, and the fixture removes it at the end


def test_an_unreadable_store_is_an_error_not_a_missing_key(monkeypatch):
    monkeypatch.setattr(credential, "_read", lambda *args, **kwargs: (_ for _ in ()).throw(OSError(5, "denied")))
    with pytest.raises(CredentialError):
        credential.load()


# ---- which tests use the real store ----------------------------------------------------------------------------------
# Windows' own store was seen to roll an entry back or lose it, a moment after a write that had read back correctly, when
# several test processes used it at once (a key check's saved key read back as the one before it, or as nothing). So a test
# gets a memory store in its place, and only the few marked ``real_store`` use Windows' own, one process at a time.

def _store_contract(canary: str) -> None:
    """What the rest of the program relies on, whichever store is behind ``credential``."""
    assert credential.load() is None and credential.exists() is False and credential.delete() is False
    credential.save(canary)
    assert credential.load() == canary and credential.exists() is True
    credential.save(canary[::-1])  # replaces
    assert credential.load() == canary[::-1]
    assert credential.delete() is True
    assert credential.load() is None and credential.exists() is False and credential.delete() is False


def test_a_test_that_is_not_marked_never_reaches_the_real_credential_manager(canary, credential_target):
    credential.save(canary)
    assert credential.load() == canary and credential.exists() is True
    assert "NONE" in listed(credential_target)  # Windows itself has nothing under this name


def test_the_memory_store_keeps_the_same_contract_as_the_real_one(canary):
    _store_contract(canary)


@pytest.mark.real_store
def test_the_real_store_keeps_the_contract(canary):
    _store_contract(canary)


@pytest.mark.real_store
def test_a_real_store_test_holds_the_lock_so_no_other_process_uses_the_store_meanwhile():
    import fake_credential

    assert fake_credential.lock_is_held_by_another_thread() is True


@pytest.mark.real_store
def test_a_real_store_test_reaches_windows_itself(canary, credential_target):
    credential.save(canary)
    shown = listed(credential_target)
    assert credential_target in shown and "NONE" not in shown


def test_the_guard_lets_through_only_the_active_tests_exact_target():
    import types

    import fake_credential

    seen = []
    stub = types.SimpleNamespace(_write=lambda name, buffer: seen.append(("w", name)) or True,
                                 _read=lambda name, with_secret=True: seen.append(("r", name)),
                                 _delete=lambda name: seen.append(("d", name)) or True)
    guard = fake_credential.BackendGuard(stub)
    mine, other = "study-transcriber/test-mine", "study-transcriber/test-other"
    for call in (lambda: stub._write(mine, b""), lambda: stub._read(mine), lambda: stub._delete(mine)):
        with pytest.raises(fake_credential.RealBackendRefused):  # nobody is allowed yet
            call()
    guard.allowed = mine
    stub._write(mine, b"")
    stub._read(mine)
    stub._delete(mine)
    assert seen == [("w", mine), ("r", mine), ("d", mine)]
    for call in (lambda: stub._write(other, b""), lambda: stub._read(other), lambda: stub._delete(other),
                 lambda: stub._read(credential.PRODUCTION_TARGET)):
        with pytest.raises(fake_credential.RealBackendRefused):
            call()
    guard.allowed = credential.PRODUCTION_TARGET  # never allowed, whatever is asked
    with pytest.raises(fake_credential.RealBackendRefused):
        stub._read(credential.PRODUCTION_TARGET)
    assert len(seen) == 3 and len(guard.refused) == 3 + 4 + 1  # what was refused is recorded, and nothing else got through


def test_a_late_job_that_reaches_the_real_backend_after_its_test_ended_is_refused(canary, monkeypatch):
    """The state after a test's end is the real backend behind the guard, with nobody allowed. A job left behind (a held-up
    key check) that then calls the credential functions is refused, under a name that is not any test's, and the guard
    records it so the worker fails."""
    import fake_credential
    from fake_github import drain

    from study_transcriber.background import Background

    guard = fake_credential.GUARD
    late = f"study-transcriber/test-late-{canary[4:20].lower()}"
    release = threading.Event()
    bg = Background()

    def late_job():
        release.wait(10)
        credential.save(canary)
        return "reached"

    try:
        ticket = bg.submit(late_job)
        with monkeypatch.context() as after:  # put back before the fixture checks the name at the end
            # the test has "ended": the fixture's memory store and name are gone, the guarded real backend is what is left
            after.setattr(credential, "_write", guard.guarded[0])
            after.setattr(credential, "_read", guard.guarded[1])
            after.setattr(credential, "_delete", guard.guarded[2])
            after.setattr(credential, "target", lambda: late)
            release.set()
            assert ticket.wait(10)
        assert isinstance(ticket.error, fake_credential.RealBackendRefused) and ticket.error.__cause__ is None
        assert canary not in repr(ticket.error)
        assert [kind for kind, name in guard.refused] == ["write"] and guard.refused[0][1] == late
        assert "NONE" in listed(late)  # Windows itself was never reached
    finally:
        release.set()
        drain([bg])
        guard.real[2](late)  # whatever a broken guard let through is removed again
        guard.refused.clear()


def test_the_memory_store_is_per_test_and_thread_safe(canary):
    import fake_credential

    store = fake_credential.MemoryStore()
    errors = []

    def work(n):
        try:
            for i in range(200):
                data = f"{n}-{i}".encode()
                store.write(f"t{n}", bytearray(data))
                assert store.read(f"t{n}") == data
                assert store.read(f"t{n}", with_secret=False) == b""
                assert store.delete(f"t{n}") is True
        except BaseException as error:  # noqa: BLE001
            errors.append(error)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
    for each in threads:
        each.start()
    for each in threads:
        each.join(30)
    assert errors == [] and not any(each.is_alive() for each in threads)
    assert store.read("t0") is None and store.delete("t0") is False
