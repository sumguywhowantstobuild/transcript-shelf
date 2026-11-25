"""The worker's gate and the window's device switcher: who may pause the worker and when, and the switch that runs on its
own thread with its progress in plain words. The switch itself (``engine_setup.switch_device``) is replaced by a fake
here; ``test_engine_setup.py`` tests the real one against fake downloads."""

import threading
import time

import pytest

from study_transcriber.engine_setup import SetupResult, SetupStep
from study_transcriber.gate import ALREADY_CHANGING, LINK_RUNNING, WindowReservation, WorkerGate
from study_transcriber.switcher import DeviceSwitcher, SwitchRun, step_words


def wait_until(condition, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.01)
    return False


# ---- the gate and the reservation ------------------------------------------------------------------------------------

def test_a_free_gate_hands_out_the_next_link_and_counts_it_as_running():
    gate = WorkerGate()
    assert (gate.paused, gate.running) == (False, False)
    assert gate.claim(lambda: None) is None and not gate.running  # an empty line is not a running link
    assert gate.claim(lambda: "link 1") == "link 1" and gate.running
    gate.release()
    assert not gate.running


def test_a_paused_gate_does_not_even_ask_for_a_link():
    gate = WorkerGate()
    assert gate.pause() is None and gate.paused
    asked = []
    assert gate.claim(lambda: asked.append(1) or "link") is None and asked == []
    gate.resume()
    assert gate.claim(lambda: "link") == "link"


def test_pausing_is_refused_while_a_link_runs_and_while_already_paused():
    gate = WorkerGate()
    gate.claim(lambda: "link")
    assert gate.pause() == LINK_RUNNING and not gate.paused  # a refusal changes nothing
    gate.release()
    assert gate.pause() is None
    assert gate.pause() == ALREADY_CHANGING and gate.paused
    assert LINK_RUNNING == "A link is being transcribed. Wait for it to finish, then try again."
    assert ALREADY_CHANGING == "The speech engine is already being changed."


def test_a_claim_that_fails_leaves_the_gate_free():
    gate = WorkerGate()

    def broken():
        raise RuntimeError("the line is broken")

    with pytest.raises(RuntimeError):
        gate.claim(broken)
    assert not gate.running and gate.pause() is None


def test_the_reservation_resumes_only_what_it_paused():
    gate = WorkerGate()
    first, second = WindowReservation(gate), WindowReservation(gate)
    assert first.take() is None
    assert second.take() == ALREADY_CHANGING
    second.give_back()  # it never held the pause: the other's stays
    assert gate.paused
    first.give_back()
    assert not gate.paused
    first.give_back()  # giving back twice is harmless
    assert second.take() is None
    second.give_back()


def test_no_link_is_taken_in_the_instant_the_engine_is_reserved():
    """The claim and the pause share one lock: over many tries, a link is never running at the moment the pause is granted,
    and the worker never gets a link while the gate is paused. (Bounded: 1500 rounds, one pair of threads.)"""
    gate = WorkerGate()
    taken_while_paused: list[int] = []
    pause_with_a_link_running: list[int] = []
    stop = threading.Event()

    def worker():
        while not stop.is_set():
            item = gate.claim(lambda: "link")
            if item is not None:
                if gate.paused:
                    taken_while_paused.append(1)
                time.sleep(0.0003)  # the link takes a moment, so a pause is sometimes asked for during it
                gate.release()
            time.sleep(0.0003)  # and a link is not the whole of its time: the window gets its turns

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    try:
        granted = refused = 0
        for _ in range(1500):
            if gate.pause() is None:
                granted += 1
                if gate.running:
                    pause_with_a_link_running.append(1)
                time.sleep(0.0002)  # held for a moment: the worker keeps asking and is told no
                gate.resume()
            else:
                refused += 1
            time.sleep(0.0001)
    finally:
        stop.set()
        thread.join(10)
    assert granted > 0 and refused > 0  # (not blind: pauses were really granted, and really refused during a link)
    assert taken_while_paused == [] and pause_with_a_link_running == []


# ---- the words for each step ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("step, words", [
    (SetupStep("download", "model.bin", 126_156_902, 483_546_902), "downloading model.bin: 120.3 of 461.1 MB"),
    (SetupStep("download", "config.json", None, None), "downloading config.json"),
    (SetupStep("python", "", None, None), "unpacking Python"),
    (SetupStep("packages", "", None, None), "installing the engine's packages"),
    (SetupStep("libs", "", None, None), "unpacking the graphics card files"),
    (SetupStep("model", "", None, None), "placing the speech model"),
    (SetupStep("self-check", "", None, None), "checking the new engine"),
    (SetupStep("swap", "", None, None), "changing over"),
    (SetupStep("done", "", None, None), "done"),
    (SetupStep("something-new", "", None, None), "working"),
])
def test_each_setup_step_has_plain_words(step, words):
    assert step_words(step) == words


def test_a_run_reads_as_switching_to_the_device_with_the_latest_step():
    run = SwitchRun("cpu")
    assert run.text() == "Switching to the processor…" and not run.done and run.result is None
    run.report(SetupStep("packages", "", None, None))
    assert run.text() == "Switching to the processor: installing the engine's packages"
    assert SwitchRun("gpu").text() == "Switching to the graphics card…"
    run.finish(SetupResult(True, "The speech engine now runs on the processor."))
    assert run.done and run.result == SetupResult(True, "The speech engine now runs on the processor.")


# ---- the switcher ----------------------------------------------------------------------------------------------------

class FakeSwitch:
    """Stands in for ``engine_setup.switch_device``: records its call and the thread it ran on, reports a step or two, and
    waits for the test to let it end."""

    def __init__(self, result=SetupResult(True, "The speech engine now runs on the processor.")):
        self.calls: list[tuple] = []
        self.threads: list[int] = []
        self.result = result
        self.go = threading.Event()
        self.started = threading.Event()
        self.raise_error: BaseException | None = None

    def __call__(self, home, engine, device, reservation, report, *, publish=None, **more):
        self.threads.append(threading.get_ident())
        refusal = reservation.take()
        self.calls.append((home, engine, device, refusal, publish))
        self.started.set()
        try:
            if refusal is not None:
                return SetupResult(False, refusal)
            report(SetupStep("packages", "", None, None))
            assert self.go.wait(10)
            if self.raise_error is not None:
                raise self.raise_error
            if self.result.ok and publish is not None:
                publish(device)
            return self.result
        finally:
            if refusal is None:
                reservation.give_back()


def make_switcher(tmp_path, switch, published=None, engine=None, gate=None):
    gate = gate or WorkerGate()
    return DeviceSwitcher(tmp_path, lambda: (tmp_path / "engine") if engine is None else engine, gate,
                          (published.append if published is not None else (lambda device: None)), switch=switch), gate


def test_a_switch_runs_on_its_own_thread_with_the_window_reservation(tmp_path):
    switch, published = FakeSwitch(), []
    switcher, gate = make_switcher(tmp_path, switch, published)
    run = switcher.start("cpu")
    assert switch.started.wait(10)
    assert switch.threads[0] != threading.get_ident()  # never the window's thread
    assert not run.done and switcher.busy and gate.paused  # the worker is held for the whole switch
    assert run.text() == "Switching to the processor: installing the engine's packages"
    switch.go.set()
    assert wait_until(lambda: run.done)
    assert run.result == SetupResult(True, "The speech engine now runs on the processor.")
    assert published == ["cpu"] and not gate.paused and not switcher.busy
    home, engine, device, refusal, publish = switch.calls[0]
    assert (home, engine, device, refusal) == (tmp_path, tmp_path / "engine", "cpu", None)


def test_a_second_switch_while_one_runs_is_refused_without_touching_the_first(tmp_path):
    switch = FakeSwitch()
    switcher, gate = make_switcher(tmp_path, switch)
    first = switcher.start("cpu")
    assert switch.started.wait(10)
    second = switcher.start("gpu")
    assert second.done and second.result == SetupResult(False, ALREADY_CHANGING) and len(switch.calls) == 1
    assert switcher.current is first
    switch.go.set()
    assert wait_until(lambda: first.done)


def test_a_switch_is_refused_while_a_link_runs_and_the_worker_is_not_paused(tmp_path):
    switch = FakeSwitch()
    gate = WorkerGate()
    gate.claim(lambda: "a link")
    switcher, _ = make_switcher(tmp_path, switch, gate=gate)
    run = switcher.start("cpu")
    assert wait_until(lambda: run.done)
    assert run.result == SetupResult(False, LINK_RUNNING) and not gate.paused and not switcher.busy


def test_a_switch_whose_settings_cannot_be_read_says_so_and_runs_nothing(tmp_path):
    switch = FakeSwitch()
    switcher = DeviceSwitcher(tmp_path, lambda: None, WorkerGate(), lambda device: None, switch=switch)
    run = switcher.start("cpu")
    assert run.done and not run.result.ok and "settings" in run.result.message and switch.calls == []


@pytest.mark.parametrize("error", [RuntimeError("secret C:\\path"), KeyboardInterrupt()])
def test_an_unexpected_error_in_the_switch_ends_the_run_in_plain_words(tmp_path, error):
    switch = FakeSwitch()
    switch.raise_error = error
    switcher, gate = make_switcher(tmp_path, switch)
    run = switcher.start("cpu")
    assert switch.started.wait(10)
    switch.go.set()
    assert wait_until(lambda: run.done)  # a run that never ends would hold the Settings screen at "Switching" for ever
    assert not run.result.ok and "secret" not in run.result.message and run.result.message
    assert not gate.paused and not switcher.busy


def test_a_new_switch_may_start_once_the_last_one_is_over(tmp_path):
    switch = FakeSwitch()
    switch.go.set()
    switcher, _ = make_switcher(tmp_path, switch)
    first = switcher.start("cpu")
    assert wait_until(lambda: first.done)
    second = switcher.start("gpu")
    assert wait_until(lambda: second.done) and len(switch.calls) == 2 and switcher.current is second
