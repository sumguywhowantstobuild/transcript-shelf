"""The one background thread for short outside calls, and its locked result box."""

import threading
import time

import pytest

from study_transcriber import background
from study_transcriber.background import Background


@pytest.fixture
def bg():
    thread = Background()
    yield thread
    thread.stop()


def wait_done(ticket, seconds=5.0):
    end = time.monotonic() + seconds
    while not ticket.done and time.monotonic() < end:
        time.sleep(0.005)
    assert ticket.done, "the job never finished"


def test_a_job_runs_off_the_calling_thread_and_its_answer_is_read_from_the_ticket(bg):
    ran_on = []
    ticket = bg.submit(lambda: ran_on.append(threading.get_ident()) or "answer")
    wait_done(ticket)
    assert ticket.result == "answer" and ticket.error is None
    assert ran_on and ran_on[0] != threading.get_ident()


def test_submit_returns_at_once_and_the_ticket_is_not_done_while_the_job_runs(bg):
    gate = threading.Event()
    started = time.monotonic()
    ticket = bg.submit(lambda: gate.wait(20))
    assert time.monotonic() - started < 1
    assert ticket.done is False
    with pytest.raises(RuntimeError):
        ticket.result
    gate.set()
    wait_done(ticket)
    assert ticket.result is True


def test_one_thread_does_every_job_in_the_order_they_came(bg):
    order, threads = [], set()
    tickets = [bg.submit(lambda n=n: (order.append(n), threads.add(threading.get_ident()))) for n in range(8)]
    wait_done(tickets[-1])
    assert order == list(range(8)) and len(threads) == 1


class _Secret:
    """Stands for a key held by a job's closure; weak references show whether anything still reaches it."""


@pytest.mark.parametrize("fails", [False, True])
def test_the_idle_thread_keeps_nothing_of_a_finished_job(bg, fails):
    """The thread sits waiting for its next job; what the last job captured (a key, in the key check) must not stay
    reachable from it, neither through the job nor through the frames of an error the job raised."""
    import gc
    import weakref

    secret = _Secret()
    seen = weakref.ref(secret)

    def job(held=secret):  # held by the job itself and also a local of its frame, as the key check's job has it
        if fails:
            raise ValueError("boom")
        return id(held)

    ticket = bg.submit(job)
    del job, secret
    wait_done(ticket)
    assert (ticket.error is not None) is fails
    time.sleep(0.05)  # the thread has gone back to waiting
    gc.collect()
    assert seen() is None
    assert ticket.error is None or ticket.error.__traceback__ is None
    assert bg.alive()  # and it is the same idle thread, still there


def test_a_thread_that_is_not_the_windows_can_wait_for_the_answer(bg):
    gate = threading.Event()
    ticket = bg.submit(lambda: gate.wait(20) and "late")
    assert ticket.wait(0.05) is False  # not yet
    gate.set()
    assert ticket.wait(5) is True and ticket.result == "late"
    boom = bg.submit(lambda: 1 / 0)
    assert boom.wait(5) is True and isinstance(boom.error, ZeroDivisionError)  # a failed job also ends the wait


def test_a_job_that_raises_leaves_its_error_and_the_thread_carries_on(bg):
    boom = bg.submit(lambda: 1 / 0)
    after = bg.submit(lambda: "still here")
    wait_done(after)
    assert isinstance(boom.error, ZeroDivisionError)
    with pytest.raises(RuntimeError):
        boom.result  # a failed job has no answer
    assert after.result == "still here"


def test_a_slow_job_does_not_stop_the_caller_from_doing_other_things(bg):
    gate = threading.Event()
    slow = bg.submit(lambda: gate.wait(20))
    ticks = 0
    end = time.monotonic() + 0.3
    while time.monotonic() < end:
        ticks += 1
        time.sleep(0.01)
    assert ticks > 10 and not slow.done
    gate.set()
    wait_done(slow)


def test_the_thread_is_a_daemon_so_the_app_can_end_while_a_call_is_out():
    bg = Background()
    gate = threading.Event()
    bg.submit(lambda: gate.wait(20))
    time.sleep(0.05)
    thread = next(t for t in threading.enumerate() if t.name == "background-calls")
    assert thread.daemon is True
    gate.set()
    bg.stop()


def test_the_thread_starts_only_when_first_needed():
    before = [t for t in threading.enumerate() if t.name == "background-calls"]
    bg = Background()
    assert [t for t in threading.enumerate() if t.name == "background-calls"] == before
    ticket = bg.submit(lambda: 1)
    wait_done(ticket)
    assert len([t for t in threading.enumerate() if t.name == "background-calls"]) == len(before) + 1
    bg.stop()


def test_stop_ends_the_thread_and_later_jobs_are_refused(bg):
    wait_done(bg.submit(lambda: 1))
    assert bg.alive() is True
    bg.stop()
    assert bg.alive() is False
    with pytest.raises(RuntimeError):
        bg.submit(lambda: 2)


def test_the_module_level_submit_uses_one_shared_thread():
    first = background.submit(lambda: threading.get_ident())
    second = background.submit(lambda: threading.get_ident())
    wait_done(second)
    wait_done(first)
    assert first.result == second.result != threading.get_ident()


def test_ticket_reads_are_safe_from_other_threads(bg):
    ticket = bg.submit(lambda: "x")
    seen = []
    readers = [threading.Thread(target=lambda: (wait_done(ticket), seen.append(ticket.result))) for _ in range(4)]
    for reader in readers:
        reader.start()
    for reader in readers:
        reader.join(timeout=5)
    assert seen == ["x"] * 4
