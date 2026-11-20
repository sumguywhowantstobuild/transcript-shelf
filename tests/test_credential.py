"""The laptop key in Windows Credential Manager, through the real API under the per-test target the autouse fixture
(conftest.py) swaps in. Nothing here touches the real target, and what a test stores is removed when it ends."""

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
