"""The engine setup and its start check, on small fake files: a fake download, a fake pip and self-check, fake
reservations, a temporary folder. Nothing here touches the network, the real working folder or the graphics card."""

import ctypes
import hashlib
import io
import json
import os
import random
import re
import stat
import subprocess
import sys
import tarfile
import time
import warnings
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from transcript_shelf import engine_setup, lock, net, resources
from transcript_shelf.engine_setup import (OWNED_MARKER, Pin, SetupResult, SetupStep, engine_problem,
                                              setup_engine)
from transcript_shelf.proc import Result

HOLDER = Path(__file__).parent / "helpers" / "hold_lock.py"
RUN_MAIN = Path(__file__).parent / "helpers" / "run_setup_main.py"


@pytest.fixture(autouse=True)
def no_job_object(monkeypatch):
    """``engine_setup.main`` puts its own process in a kill-on-close job object. A test that calls it in this process
    must not do that to pytest itself, so the call is replaced here; the real one is tested through a helper process
    (tests/helpers/run_setup_main.py)."""
    monkeypatch.setattr(engine_setup, "contain_self", lambda: None, raising=False)

CUBLAS_ROOT = "libcublas-fake-archive"
CUBLAS_FILES = {"cublas64_12.dll": b"CUBLAS", "cublasLt64_12.dll": b"CUBLASLT", "LICENSE": b"LICENSE TEXT"}
MODEL_FILES = {"model.bin": b"M" * 5000, "config.json": b'{"a": 1}', "tokenizer.json": b"{}", "vocabulary.txt": b"a\nb\n"}

DONE = "The speech engine is set up."
NOT_SET_UP = "The speech engine is not set up. Run the engine setup."
DIFFERENT = "The speech engine is from a different setup. Run the engine setup again."
INCOMPLETE = "The speech engine is incomplete. Run the engine setup again."
GRAPHICS = "The graphics card could not be used, so the new engine was not installed."
IN_USE = "Windows kept a file in use, so the swap could not finish. Close other programs and run the setup again."
PIP_FAILED = "The engine's packages could not be installed. Check the internet connection and run the setup again."


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_tar(members: dict[str, bytes | None]) -> bytes:
    """A .tar.gz of the given names (None makes a folder entry). Names are written as given, even unsafe ones."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            if data is None:
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            else:
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def make_zip(entries: dict[str, bytes] | list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    items = entries.items() if isinstance(entries, dict) else entries
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # a duplicate name is the point of one test
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in items:
                archive.writestr(name, data)
    return buffer.getvalue()


def good_python_members() -> dict[str, bytes | None]:
    return {"python/": None, "python/python.exe": b"NEW", "python/python314.dll": b"DLL",
            "python/DLLs/": None, "python/DLLs/_ssl.pyd": b"PYD", "python/Lib/": None,
            "python/Lib/site.py": b"# site", "python/Lib/__pycache__/site.cpython-314.pyc": b"PYC"}


def good_cublas_entries() -> list[tuple[str, bytes]]:
    return [(f"{CUBLAS_ROOT}/LICENSE", CUBLAS_FILES["LICENSE"]),
            (f"{CUBLAS_ROOT}/bin/cublas64_12.dll", CUBLAS_FILES["cublas64_12.dll"]),
            (f"{CUBLAS_ROOT}/bin/cublasLt64_12.dll", CUBLAS_FILES["cublasLt64_12.dll"]),
            (f"{CUBLAS_ROOT}/bin/nvblas64_12.dll", b"NVBLAS"),
            (f"{CUBLAS_ROOT}/include/cublas.h", b"HEADER")]


class FakeRun:
    """Stands in for proc.run: pip and the helper's --self-check. Records each call and the folders that existed."""

    def __init__(self, engine: Path):
        self.engine = engine
        self.calls: list[SimpleNamespace] = []
        self.pip = Result(0, "pip output", "")
        self.behave = None  # optional: (call, number of self-checks so far) -> Result
        self.checks = 0
        self.on_first_check = None

    def __call__(self, cmd, env=None, cwd=None, input_text=None, timeout=None):
        siblings = {n: (self.engine.parent / n).exists() for n in
                    (self.engine.name, self.engine.name + ".new", self.engine.name + ".old")}
        call = SimpleNamespace(cmd=list(cmd), env=env, cwd=cwd, timeout=timeout, siblings=siblings,
                               exe_text=Path(cmd[0]).read_bytes() if Path(cmd[0]).is_file() else None)
        self.calls.append(call)
        if "--self-check" not in cmd:
            return self.pip
        self.checks += 1
        if self.checks == 1 and self.on_first_check:
            self.on_first_check(call)
        return self.behave(call, self.checks) if self.behave else Result(0, "check output", "")

    def checks_made(self):
        return [c for c in self.calls if "--self-check" in c.cmd]

    def pips(self):
        return [c for c in self.calls if "--self-check" not in c.cmd]


class FakeFetch:
    def __init__(self, blobs: dict[str, bytes]):
        self.blobs = dict(blobs)
        self.calls: list[tuple] = []
        self.fail_for: dict[str, Exception] = {}
        self.chunks = 1

    def __call__(self, url, dest, on_bytes=None, max_bytes=None, **kwargs):
        self.calls.append((url, dest, max_bytes))
        if url in self.fail_for:
            raise self.fail_for[url]
        data = self.blobs[url]
        with dest.open("wb") as out:
            step = max(1, len(data) // self.chunks)
            for start in range(0, len(data), step):
                out.write(data[start:start + step])
                if on_bytes:
                    on_bytes(min(start + step, len(data)))


class FakeReservation:
    def __init__(self, refusal=None):
        self.refusal = refusal
        self.events: list[str] = []

    def take(self):
        self.events.append("take")
        return self.refusal

    def give_back(self):
        self.events.append("give_back")


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    engine = home / "engine"
    python_tar = make_tar(good_python_members())
    cublas_zip = make_zip(good_cublas_entries())
    pins = [Pin("python", "cpython-fake-install_only.tar.gz", "https://example.test/py.tar.gz", sha(python_tar),
                len(python_tar)),
            Pin("cublas", CUBLAS_ROOT + ".zip", "https://example.test/cublas.zip", sha(cublas_zip), len(cublas_zip))]
    blobs = {pins[0].url: python_tar, pins[1].url: cublas_zip}
    for name, data in MODEL_FILES.items():
        pin = Pin("model", name, f"https://example.test/model/{name}", sha(data), len(data))
        pins.append(pin)
        blobs[pin.url] = data
    monkeypatch.setattr(engine_setup, "PINS", tuple(pins))
    monkeypatch.setattr(engine_setup, "_free_space", lambda path: 10 ** 18)  # plenty, unless a test says otherwise
    handles: list = []
    yield SimpleNamespace(tmp=tmp_path, home=home, engine=engine, pins=tuple(pins), blobs=blobs, steps=[],
                          sleeps=[], reserve=FakeReservation(), fetch=FakeFetch(blobs), run=FakeRun(engine),
                          helper=tmp_path / "fake_helper.py", handles=handles, monkeypatch=monkeypatch)
    for handle in handles:
        handle.close()


def go(env, **over) -> SetupResult:
    arguments = dict(home=env.home, engine=env.engine, report=env.steps.append, reserve=env.reserve,
                     fetch=env.fetch, run=env.run, helper=env.helper, sleep=env.sleeps.append)
    arguments.update(over)
    return setup_engine(**arguments)


def mark(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / OWNED_MARKER).write_text("made by the setup\n", encoding="utf-8")
    return folder


def make_old_engine(engine: Path, marker: bool = False, version: int = 1, exe: bytes = b"OLD") -> Path:
    """A working engine from an earlier setup: python.exe, a dll, a libs file and a model file, and its manifest."""
    files = {"python/python.exe": exe, "python/python314.dll": b"OLDDLL", "libs/cublas64_12.dll": b"x",
             "libs/cublasLt64_12.dll": b"y", "model/config.json": b"{}", "model/model.bin": b"MODEL"}
    for relative, data in files.items():
        target = engine / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    manifest = {"setup_version": version, "files": [{"path": p, "size": len(d)} for p, d in files.items()]}
    (engine / "engine.json").write_text(json.dumps(manifest), encoding="utf-8")
    if marker:
        mark(engine)
    return engine


def tree(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


@pytest.fixture
def holder(tmp_path):
    """A child process holding the real tool lock on tmp_path/home, as a running Transcript Shelf would."""
    home = tmp_path / "locked-home"
    home.mkdir()
    process = subprocess.Popen([sys.executable, str(HOLDER), str(home)], stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline().strip() == "locked"
        yield home
    finally:
        process.kill()
        process.wait()
        process.stdout.close()


# ---- the whole setup, the pins -------------------------------------------------------------------------------------

def test_setup_makes_the_engine_folder_and_reports_success(env):
    result = go(env)
    assert result == SetupResult(True, DONE)
    engine = env.engine
    assert (engine / "python" / "python.exe").read_bytes() == b"NEW"
    assert {p.name: p.read_bytes() for p in (engine / "libs").iterdir()} == CUBLAS_FILES
    assert {p.name: p.read_bytes() for p in (engine / "model").iterdir()} == MODEL_FILES
    assert not (engine / "downloads").exists()
    assert not (env.home / "engine.new").exists() and not (env.home / "engine.old").exists()
    assert "pip output" in (engine / "setup-pip.log").read_text(encoding="utf-8")
    assert (engine / "self-check.log").is_file()
    assert engine_problem(engine, "gpu") is None
    assert env.steps[-1] == SetupStep("done", "", None, None)
    assert env.reserve.events == ["take", "give_back"]


def test_manifest_lists_python_exe_binaries_libs_and_model_files(env):
    go(env)
    manifest = json.loads((env.engine / "engine.json").read_text(encoding="utf-8"))
    assert manifest["setup_version"] == engine_setup.SETUP_VERSION == 2 and manifest["device"] == "gpu"
    listed = {entry["path"]: entry["size"] for entry in manifest["files"]}
    expected = {"python/python.exe": 3, "python/python314.dll": 3, "python/DLLs/_ssl.pyd": 3,
                **{f"libs/{n}": len(d) for n, d in CUBLAS_FILES.items()},
                **{f"model/{n}": len(d) for n, d in MODEL_FILES.items()}}
    assert listed == expected  # no .pyc, no .py, no logs, no marker
    assert [e["path"] for e in manifest["files"]] == sorted(listed)  # POSIX paths in a steady order


def test_the_pins_are_the_ones_researched():
    """Values taken 2026-11-17 from the release pages and Hugging Face; see the task's pins research."""
    revision = "536b0662742c02347bc0e980a01041f333bce120"
    by_name = {pin.name: pin for pin in engine_setup.PINS}
    assert [pin.kind for pin in engine_setup.PINS] == ["python", "cublas", "model", "model", "model", "model"]
    python = by_name["cpython-3.14.10+20261026-x86_64-pc-windows-msvc-install_only.tar.gz"]
    assert python.kind == "python" and python.size == 51031912
    assert python.sha256 == "98bbe6a0d798bcbad142e96e5930a330e4dc407638e898b515c51eb73a27580d"
    assert python.url == ("https://github.com/astral-sh/python-build-standalone/releases/download/20261026/"
                          "cpython-3.14.10%2B20261026-x86_64-pc-windows-msvc-install_only.tar.gz")
    cublas = by_name["libcublas-windows-x86_64-12.9.0.13-archive.zip"]
    assert cublas.kind == "cublas" and cublas.size == 549211990
    assert cublas.sha256 == "20d9c2cd3810c948b875820917b38053dacf200b23cb3b8b8a14ff3569aa1f31"
    assert cublas.url == ("https://developer.download.nvidia.com/compute/cuda/redist/libcublas/windows-x86_64/"
                          "libcublas-windows-x86_64-12.9.0.13-archive.zip")
    model = {n: (p.size, p.sha256) for n, p in by_name.items() if p.kind == "model"}
    assert model == {
        "model.bin": (483546902, "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671"),
        "config.json": (2370, "b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828"),
        "tokenizer.json": (2203239, "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab"),
        "vocabulary.txt": (459861, "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913")}
    for pin in engine_setup.PINS:
        assert pin.url.startswith("https://") and re.fullmatch(r"[0-9a-f]{64}", pin.sha256) and pin.size > 0
        if pin.kind == "model":
            assert pin.url == f"https://huggingface.co/Systran/faster-whisper-small/resolve/{revision}/{pin.name}"


def test_requirements_found_through_resources():
    path = resources.path("engine/requirements-engine.txt")
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    assert re.search(r"^faster-whisper==1\.2\.1 ", text, re.M) and re.search(r"^ctranslate2==4\.8\.4 ", text, re.M)


def test_every_requirement_is_pinned_with_hashes():
    text = resources.path("engine/requirements-engine.txt").read_text(encoding="utf-8")
    requirements = re.findall(r"^([A-Za-z0-9_.\-]+)==([^\s\\]+)", text, re.M)
    assert len(requirements) >= 5
    blocks = re.split(r"\n(?=[A-Za-z0-9_.\-]+==)", text)
    for block in blocks:
        if re.match(r"[A-Za-z0-9_.\-]+==", block):
            assert "--hash=sha256:" in block, block.split("\\")[0]


def test_filelock_is_pinned_to_the_clean_version_by_hand():
    lines = resources.path("engine/requirements-engine.txt").read_text(encoding="utf-8").splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith("filelock==")]
    assert len(starts) == 1
    block = [lines[starts[0]]]
    for line in lines[starts[0] + 1:]:
        if not line.startswith("    "):
            break
        block.append(line)
    assert block == [
        "filelock==4.3.0 \\",
        "    --hash=sha256:f933f39f7e01249a4a49b9abab30edc6d4b874624c3de5dd0b0d137aa8adb979",
        "    # via huggingface-hub",
        "    # moved by hand on 2026-12-07 from 4.2.7 (30 published advisories) to 4.3.0, outside the pip-compile cutoff above",
    ]
    assert not [line for line in lines if re.match(r"filelock==4\.2\.7\b", line)]  # the advised version stays out


def test_pip_command_and_helper_are_exactly_as_frozen(env):
    go(env, helper=None)
    pip = env.run.pips()[0]
    new_python = str(env.home / "engine.new" / "python" / "python.exe")
    assert pip.cmd == [new_python, "-I", "-m", "pip", "install", "--require-hashes", "--only-binary=:all:",
                       "--no-cache-dir", "--no-input", "--disable-pip-version-check", "--no-warn-script-location",
                       "-r", str(resources.path("engine/requirements-engine.txt"))]
    assert pip.timeout == 1800
    check = env.run.checks_made()[0]
    assert check.cmd == [new_python, "-I", str(resources.path("engine_helper.py")), "--self-check"]


def test_self_check_environment_and_limits(env):
    go(env)
    first, final = env.run.checks_made()
    assert first.timeout == engine_setup.SELF_CHECK_SECONDS == 300
    assert first.cwd == env.home / "engine.new" and final.cwd == env.engine
    for call, folder in ((first, env.home / "engine.new"), (final, env.engine)):
        assert call.env["PATH"].split(os.pathsep)[0] == str(folder / "libs")
        assert call.env["HF_HUB_OFFLINE"] == "1" and call.env["ORT_DISABLE_TELEMETRY"] == "1"
        assert call.env["SYSTEMROOT"] == os.environ["SYSTEMROOT"]  # a copy of the base environment, not a bare one
    assert os.environ["PATH"].split(os.pathsep)[0] != str(env.engine / "libs")  # our own environment is untouched


# ---- downloads: fingerprints, sizes, progress ----------------------------------------------------------------------

def test_wrong_hash_refused_and_part_removed(env):
    pin = next(p for p in env.pins if p.name == "model.bin")
    env.fetch.blobs[pin.url] = b"X" * len(MODEL_FILES["model.bin"])  # the right size, the wrong bytes
    result = go(env)
    assert result == SetupResult(False, "model.bin did not match its expected fingerprint, so it was refused. "
                                        "Nothing was changed.")
    assert not any(p.suffix == ".part" for p in env.tmp.rglob("*"))
    assert not (env.home / "engine.new").exists() and not env.engine.exists()
    assert env.run.calls == []  # nothing was installed from a refused download
    assert env.reserve.events == ["take", "give_back"]


def test_wrong_hash_on_the_first_file_stops_before_the_rest_is_fetched(env):
    env.fetch.blobs[env.pins[0].url] = b"tampered"
    result = go(env)
    assert not result.ok and result.message.startswith("cpython-fake-install_only.tar.gz did not match")
    assert len(env.fetch.calls) == 1


@pytest.mark.parametrize("change", [lambda data: data[:-1], lambda data: data + b"!"])
def test_wrong_size_refused(env, change):
    pin = next(p for p in env.pins if p.name == "config.json")
    env.fetch.blobs[pin.url] = change(MODEL_FILES["config.json"])
    result = go(env)
    assert result == SetupResult(False, "config.json did not match its expected fingerprint, so it was refused. "
                                        "Nothing was changed.")
    assert not any(p.suffix == ".part" for p in env.tmp.rglob("*"))


def test_each_download_goes_to_a_part_name_with_its_size_as_the_limit(env):
    go(env)
    assert [url for url, _, _ in env.fetch.calls] == [p.url for p in env.pins]
    for (url, dest, limit), pin in zip(env.fetch.calls, env.pins):
        assert dest == env.home / "engine.new" / "downloads" / f"{pin.name}.part" and limit == pin.size


def test_a_download_failure_is_named_and_stops_the_setup(env):
    pin = next(p for p in env.pins if p.name == "vocabulary.txt")
    env.fetch.fail_for[pin.url] = net.NetError("could not read the page SECRET-SERVER-TEXT")
    result = go(env)
    assert result == SetupResult(False, "vocabulary.txt could not be downloaded. Check the internet connection and "
                                        "run the setup again.")
    assert "SECRET-SERVER-TEXT" not in result.message
    assert not (env.home / "engine.new").exists() and env.run.calls == []


def test_progress_reported_per_file(env):
    env.fetch.chunks = 4
    go(env)
    for pin in env.pins:
        mine = [s for s in env.steps if s.stage == "download" and s.name == pin.name]
        assert mine, pin.name
        assert all(s.total_bytes == pin.size for s in mine)
        assert [s.done_bytes for s in mine] == sorted(s.done_bytes for s in mine)
        assert mine[-1].done_bytes == pin.size  # every file ends on its full size
    names = [s.name for s in env.steps if s.stage == "download"]
    assert names == sorted(names, key=[p.name for p in env.pins].index)  # file after file, in the pins' order


def test_progress_is_not_reported_for_every_chunk(env):
    pin = next(p for p in env.pins if p.name == "model.bin")
    env.fetch.chunks = 1000
    go(env)
    assert len([s for s in env.steps if s.stage == "download" and s.name == pin.name]) < 40


def test_stages_are_reported_in_order(env):
    go(env)
    stages = []
    for step in env.steps:
        if not stages or stages[-1] != step.stage:
            stages.append(step.stage)
    assert stages == ["download", "python", "packages", "libs", "model", "self-check", "swap", "self-check", "done"]


# ---- reservations ------------------------------------------------------------------------------------------------

def test_refused_while_tool_running(holder, env):
    reservation = engine_setup.LockReservation(holder)
    result = setup_engine(holder, holder / "engine", env.steps.append, reservation, fetch=env.fetch, run=env.run,
                          helper=env.helper, sleep=env.sleeps.append)
    assert result == SetupResult(False, "Close Transcript Shelf first; the engine setup can't run while it is open.")
    assert env.fetch.calls == [] and env.run.calls == [] and env.steps == []
    assert not (holder / "engine").exists() and not (holder / "engine.new").exists()


def test_a_second_setup_is_refused_the_same_way_and_the_lock_is_given_back(tmp_path):
    first, second = engine_setup.LockReservation(tmp_path), engine_setup.LockReservation(tmp_path)
    assert first.take() is None
    assert second.take() == "Close Transcript Shelf first; the engine setup can't run while it is open."
    first.give_back()
    assert second.take() is None
    second.give_back()
    taken = lock.acquire(tmp_path)
    assert taken is not None
    taken.release()


def test_lock_reservation_makes_a_missing_working_folder(tmp_path):
    reservation = engine_setup.LockReservation(tmp_path / "not" / "yet")
    assert reservation.take() is None
    reservation.give_back()


def test_a_whole_setup_through_the_lock_reservation_gives_the_lock_back(env):
    assert go(env, reserve=engine_setup.LockReservation(env.home)).ok
    taken = lock.acquire(env.home)
    assert taken is not None
    taken.release()


def test_refused_while_reservation_busy(env):
    busy = FakeReservation("Wait for the current link to finish, then run the setup.")
    before = tree(env.tmp)
    result = go(env, reserve=busy)
    assert result == SetupResult(False, "Wait for the current link to finish, then run the setup.")
    assert busy.events == ["take"]  # never taken, so never given back
    assert env.fetch.calls == [] and env.run.calls == [] and env.steps == []
    assert tree(env.tmp) == before and not (env.home / "engine.new").exists()


def test_runs_under_a_held_reservation_without_taking_the_lock(env, holder):
    """The window already holds the tool lock and hands the setup its own reservation: the setup must not try the lock
    (it would be refused by the very copy that is running it)."""
    folder = holder
    engine = folder / "engine"
    run = FakeRun(engine)
    result = setup_engine(folder, engine, env.steps.append, env.reserve, fetch=env.fetch, run=run, helper=env.helper,
                          sleep=env.sleeps.append)
    assert result.ok and engine_problem(engine, "gpu") is None
    assert env.reserve.events == ["take", "give_back"]


def test_a_held_reservation_never_creates_tool_lock(env):
    assert go(env).ok
    assert not (env.home / "tool.lock").exists()


def test_the_reservation_is_given_back_after_a_failure(env):
    env.run.pip = Result(1, "", "boom")
    assert not go(env).ok
    assert env.reserve.events == ["take", "give_back"]


def test_the_reservation_is_given_back_even_when_something_unexpected_is_raised(env):
    class Broken:
        def __call__(self, *a, **k):
            raise RuntimeError("bug")

    with pytest.raises(RuntimeError):
        go(env, fetch=Broken())
    assert env.reserve.events == ["take", "give_back"]


# ---- space, leftovers, the existing engine -------------------------------------------------------------------------

def test_not_enough_free_space_stops_before_anything_is_made(env, monkeypatch):
    monkeypatch.setattr(engine_setup, "PINS", REAL_PINS)  # the real sizes: the graphics card's setup needs about 4 GB
    monkeypatch.setattr(engine_setup, "_free_space", lambda path: 0)
    result = go(env)
    drive = env.engine.drive or env.engine.anchor
    assert result == SetupResult(False, f"Not enough free space: the speech engine needs about 4 GB free on {drive}.")
    assert env.fetch.calls == [] and not (env.home / "engine.new").exists()


def test_the_graphics_card_peak_space_is_still_four_gigabytes():
    assert engine_setup.space_needed("gpu") == 4_000_000_000


def test_leftover_new_folder_removed(env):
    leftover = mark(env.home / "engine.new")
    (leftover / "junk.bin").write_bytes(b"junk")
    (leftover / "downloads").mkdir()
    (leftover / "downloads" / "half.part").write_bytes(b"half")
    assert go(env).ok
    assert not (env.home / "engine.new").exists()
    assert "junk.bin" not in tree(env.engine) and "downloads/half.part" not in tree(env.engine)


def test_a_marked_old_folder_beside_an_engine_is_removed(env):
    make_old_engine(env.engine)
    leftover = mark(env.home / "engine.old")
    (leftover / "stale.bin").write_bytes(b"stale")
    assert go(env).ok
    assert not (env.home / "engine.old").exists() and not (env.home / "engine.new").exists()


@pytest.mark.parametrize("name", ["engine.new", "engine.old"])
@pytest.mark.parametrize("engine_present", [False, True])
def test_unowned_leftover_folder_left_and_named(env, name, engine_present):
    if engine_present:
        make_old_engine(env.engine)
    foreign = env.home / name
    foreign.mkdir()
    (foreign / "sentinel.txt").write_text("someone else's", encoding="utf-8")
    result = go(env)
    assert result == SetupResult(False, f"{foreign} was not made by this tool, so the setup left it alone. "
                                        "Move or remove it, then run the setup again.")
    assert (foreign / "sentinel.txt").read_text(encoding="utf-8") == "someone else's"
    assert env.fetch.calls == []
    if engine_present:
        assert engine_problem(env.engine, "gpu") is None


def test_unowned_new_folder_beside_a_marked_old_one_touches_nothing(env):
    old = mark(env.home / "engine.old")
    make_old_engine(old)
    foreign = env.home / "engine.new"
    foreign.mkdir()
    (foreign / "sentinel.txt").write_text("keep", encoding="utf-8")
    result = go(env)
    assert not result.ok and str(foreign) in result.message
    assert (foreign / "sentinel.txt").exists()
    assert old.exists() and not env.engine.exists()  # nothing was touched while a refusal is pending


def test_unowned_leftover_that_is_a_file_is_left_alone(env):
    (env.home / "engine.new").write_text("a file", encoding="utf-8")
    result = go(env)
    assert not result.ok and "was not made by this tool" in result.message
    assert (env.home / "engine.new").read_text(encoding="utf-8") == "a file"


def test_swap_recovers_from_old(env):
    """A crash after engine moved to engine.old and before engine.new moved in: the old engine comes back."""
    make_old_engine(mark(env.home / "engine.old"))
    mark(env.home / "engine.new")  # and the half-made new one is cleared
    env.fetch.fail_for[env.pins[0].url] = net.NetError("offline")  # the setup itself then stops at once
    result = go(env)
    assert not result.ok
    assert engine_problem(env.engine, "gpu") is None and (env.engine / "python" / "python.exe").read_bytes() == b"OLD"
    assert not (env.home / "engine.old").exists() and not (env.home / "engine.new").exists()


def test_an_old_folder_without_the_marker_is_never_renamed_back(env):
    old = make_old_engine(env.home / "engine.old")  # no marker
    result = go(env)
    assert not result.ok and str(old) in result.message
    assert old.exists() and not env.engine.exists()


def test_folder_without_manifest_never_replaced(env):
    env.engine.mkdir()
    (env.engine / "mine.txt").write_text("my files", encoding="utf-8")
    result = go(env)
    assert result == SetupResult(False, f"{env.engine} is not a speech engine this tool set up, so it was left alone.")
    assert tree(env.engine) == {"mine.txt": b"my files"}
    assert env.fetch.calls == [] and not (env.home / "engine.new").exists()


def test_an_engine_that_is_a_file_is_never_replaced(env):
    env.engine.write_text("not a folder", encoding="utf-8")
    result = go(env)
    assert not result.ok and "is not a speech engine this tool set up" in result.message
    assert env.engine.read_text(encoding="utf-8") == "not a folder"


# ---- the self-check and the swap ---------------------------------------------------------------------------------

@pytest.mark.parametrize("code, timed_out, message", [
    (30, False, GRAPHICS),
    (1, False, "The new engine did not pass its check (exit code 1), so it was not installed."),
    (-1, True, "The new engine did not finish its check in 5 minutes, so it was not installed."),
])
def test_failed_self_check_keeps_old_engine(env, code, timed_out, message):
    make_old_engine(env.engine)
    before = tree(env.engine)
    env.run.behave = lambda call, n: Result(code, "gpu said NO and a path C:\\secret", "", timed_out)
    result = go(env)
    assert result == SetupResult(False, message)
    assert tree(env.engine) == before and engine_problem(env.engine, "gpu") is None
    assert not (env.home / "engine.new").exists() and not (env.home / "engine.old").exists()
    assert len(env.run.checks_made()) == 1
    assert "C:\\secret" not in result.message


def test_a_self_check_that_cannot_start_is_a_failed_check(env):
    def broken(call, n):
        raise FileNotFoundError("no python.exe")

    env.run.behave = broken
    result = go(env)
    assert not result.ok and result.message.endswith("so it was not installed.")
    assert not (env.home / "engine.new").exists() and not env.engine.exists()


def test_the_self_check_output_goes_to_a_log_not_the_screen(env):
    env.run.behave = lambda call, n: Result(30, "PRIVATE-OUTPUT", "PRIVATE-ERROR")
    result = go(env)
    assert "PRIVATE" not in result.message
    kept = (env.home / "engine-setup-self-check.log").read_text(encoding="utf-8")
    assert "PRIVATE-OUTPUT" in kept and "PRIVATE-ERROR" in kept  # kept for diagnosis; engine.new itself is removed


def test_self_check_runs_from_final_folder_after_swap(env):
    make_old_engine(env.engine)
    assert go(env).ok
    first, final = env.run.checks_made()
    assert first.cwd == env.home / "engine.new" and Path(first.cmd[0]).parent.parent == env.home / "engine.new"
    assert final.cwd == env.engine and Path(final.cmd[0]) == env.engine / "python" / "python.exe"
    # At the moment of the second check the new engine is in place, the old one is still kept, no staging folder.
    assert final.siblings == {"engine": True, "engine.new": False, "engine.old": True}
    assert final.exe_text == b"NEW"
    assert not (env.home / "engine.old").exists()  # removed only after the check passed


def test_first_install_checks_once_in_staging_and_once_in_place(env):
    assert go(env).ok
    first, final = env.run.checks_made()
    assert first.siblings == {"engine": False, "engine.new": True, "engine.old": False}
    assert final.siblings == {"engine": True, "engine.new": False, "engine.old": False}


def test_the_old_engine_is_marked_before_it_is_kept_as_engine_old(env):
    make_old_engine(env.engine)  # an engine from an earlier setup, with no marker
    seen = {}

    def behave(call, n):
        if n == 2:
            seen["marker"] = (env.home / "engine.old" / OWNED_MARKER).is_file()
        return Result(0, "", "")

    env.run.behave = behave
    assert go(env).ok and seen["marker"] is True


def test_final_check_failure_restores_old_engine(env):
    make_old_engine(env.engine)
    before = tree(env.engine)

    def behave(call, n):  # the new engine passes in staging and fails in its final place; the old one is fine
        return Result(30 if (n == 2 and call.exe_text == b"NEW") else 0, "", "")

    env.run.behave = behave
    result = go(env)
    assert result == SetupResult(False, GRAPHICS)
    assert not (env.home / "engine.new").exists() and not (env.home / "engine.old").exists()
    assert {k: v for k, v in tree(env.engine).items() if k != OWNED_MARKER} == before
    assert engine_problem(env.engine, "gpu") is None
    own = env.run(  # the old engine's own self-check passes where it stands again
        [str(env.engine / "python" / "python.exe"), "-I", str(env.helper), "--self-check"], cwd=env.engine)
    assert own.code == 0 and env.run.calls[-1].exe_text == b"OLD"
    assert env.reserve.events == ["take", "give_back"]


def test_final_check_failure_with_no_old_engine_leaves_nothing(env):
    env.run.behave = lambda call, n: Result(30 if n == 2 else 0, "", "")
    result = go(env)
    assert result == SetupResult(False, GRAPHICS)
    assert not env.engine.exists() and not (env.home / "engine.new").exists()
    assert not (env.home / "engine.old").exists()


def _hold_a_file_open_in_the_new_folder(env):
    def hold(call):
        env.handles.append(open(call.cwd / "python" / "python.exe", "rb"))

    env.run.on_first_check = hold


def test_swap_retries_then_says_a_file_is_in_use_and_the_next_run_recovers(env):
    make_old_engine(env.engine)
    _hold_a_file_open_in_the_new_folder(env)  # a virus scan or a stray program holding a new file
    result = go(env)
    assert result == SetupResult(False, IN_USE)
    assert env.sleeps == [1] * 5  # up to 5 retries, 1 s apart
    # The old engine is put back in place at once (never left parked with nothing in its place); the new one, complete,
    # stays as a recoverable leftover.
    assert (env.engine / "python" / "python.exe").read_bytes() == b"OLD" and not (env.home / "engine.old").exists()
    assert (env.home / "engine.new" / "engine.json").is_file()
    for handle in env.handles:
        handle.close()
    env.handles.clear()
    env.sleeps.clear()
    env.run = FakeRun(env.engine)
    again = go(env)
    assert again == SetupResult(True, DONE)
    assert (env.engine / "python" / "python.exe").read_bytes() == b"NEW"
    assert not (env.home / "engine.old").exists() and not (env.home / "engine.new").exists()


def test_first_install_swap_in_use_keeps_the_new_folder_for_the_next_run(env):
    _hold_a_file_open_in_the_new_folder(env)
    result = go(env)
    assert result == SetupResult(False, IN_USE)
    assert env.sleeps == [1] * 5 and (env.home / "engine.new" / "engine.json").is_file() and not env.engine.exists()


def test_a_rename_that_works_on_a_retry_goes_through(env, monkeypatch):
    real = os.rename
    failures = []

    def flaky(src, dst):
        if str(dst).endswith("engine") and not failures:
            failures.append(src)
            raise PermissionError(5, "Access is denied")
        return real(src, dst)

    monkeypatch.setattr(engine_setup.os, "rename", flaky)
    assert go(env) == SetupResult(True, DONE)
    assert failures and env.sleeps == [1]


# ---- packages ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("pip", [Result(1, "no matching distribution SECRET-PIP-TEXT", "err"),
                                 Result(-1, "", "", True)])
def test_a_failed_or_timed_out_install_stops_with_a_plain_message(env, pip):
    env.run.pip = pip
    result = go(env)
    assert result == SetupResult(False, PIP_FAILED)
    assert not (env.home / "engine.new").exists() and not env.engine.exists()
    assert len(env.run.checks_made()) == 0
    assert pip.out in (env.home / "engine-setup-pip.log").read_text(encoding="utf-8")  # kept for diagnosis only


# ---- the Python archive and the cuBLAS zip -------------------------------------------------------------------------

def _use_python_tar(env, members) -> None:
    data = make_tar(members)
    pin = Pin("python", env.pins[0].name, env.pins[0].url, sha(data), len(data))
    env.monkeypatch.setattr(engine_setup, "PINS", (pin,) + env.pins[1:])
    env.fetch.blobs[pin.url] = data


def _use_cublas_zip(env, entries) -> None:
    data = make_zip(entries)
    pin = Pin("cublas", env.pins[1].name, env.pins[1].url, sha(data), len(data))
    env.monkeypatch.setattr(engine_setup, "PINS", (env.pins[0], pin) + env.pins[2:])
    env.fetch.blobs[pin.url] = data


def test_archive_entries_matched_exactly(env):
    """cuBLAS: only the three named entries are written, flat; look-alikes, nested paths and traversal are not."""
    entries = good_cublas_entries() + [
        ("..\\evil.dll", b"EVIL"), ("../evil2.dll", b"EVIL"), (f"{CUBLAS_ROOT}/bin/../../evil3.dll", b"EVIL"),
        (f"{CUBLAS_ROOT}/bin/nested/cublas64_12.dll", b"NESTED-IMPOSTOR"),
        ("other-root/bin/cublas64_12.dll", b"OTHER-IMPOSTOR"), (f"{CUBLAS_ROOT}/BIN/CUBLAS64_12.DLL", b"CASE"),
        (f"{CUBLAS_ROOT}/bin/cublas64_12.dll.exe", b"EXE"), ("C:\\Windows\\evil4.dll", b"EVIL"),
        ("/abs/evil5.dll", b"EVIL")]
    _use_cublas_zip(env, entries)
    assert go(env).ok
    assert {p.name: p.read_bytes() for p in (env.engine / "libs").iterdir()} == CUBLAS_FILES
    written = {p.name for p in env.tmp.rglob("*") if p.is_file()}
    assert not [n for n in written if n.startswith("evil") or n.endswith(".dll.exe") or n == "nvblas64_12.dll"]
    assert not (env.home.parent / "evil.dll").exists() and not (env.home / "evil.dll").exists()


@pytest.mark.parametrize("drop", ["LICENSE", "bin/cublas64_12.dll", "bin/cublasLt64_12.dll"])
def test_a_missing_cublas_entry_stops_the_setup(env, drop):
    entries = [(n, d) for n, d in good_cublas_entries() if n != f"{CUBLAS_ROOT}/{drop}"]
    _use_cublas_zip(env, entries)
    result = go(env)
    assert not result.ok and "libcublas" in result.message and result.message.endswith("Nothing was changed.")
    assert not (env.home / "engine.new").exists() and not env.engine.exists()


def test_a_cublas_entry_present_twice_stops_the_setup(env):
    _use_cublas_zip(env, good_cublas_entries() + [(f"{CUBLAS_ROOT}/bin/cublas64_12.dll", b"SECOND")])
    result = go(env)
    assert not result.ok and result.message.endswith("Nothing was changed.")
    assert not env.engine.exists()


@pytest.mark.parametrize("bad_name", [
    "python/../evil.txt", "evil.txt", "../evil.txt", "/evil.txt", "C:/evil.txt", "python\\..\\evil.txt",
    "python/sub/../../evil.txt", "pythonx/python.exe", "python/a:b", "python/a\\b", "python//evil.txt",
    "python/./x", "python/ends.", "python/ends ", "python/bad\x01name"])
def test_python_archive_with_an_unsafe_entry_is_refused_whole(env, bad_name):
    _use_python_tar(env, {**good_python_members(), bad_name: b"EVIL"})
    result = go(env)
    assert result.ok is False and result.message.endswith("Nothing was changed.")
    assert not (env.tmp / "evil.txt").exists() and not (env.home / "evil.txt").exists()
    assert not list(env.tmp.rglob("evil.txt")) and not (env.home / "engine.new").exists()
    assert env.run.calls == []


def test_python_archive_with_a_link_or_device_entry_is_refused(env):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in good_python_members().items():
            info = tarfile.TarInfo(name)
            if data is None:
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            else:
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("python/Lib/link")
        link.type = tarfile.SYMTYPE
        link.linkname = "../../outside"
        archive.addfile(link)
    data = buffer.getvalue()
    pin = Pin("python", env.pins[0].name, env.pins[0].url, sha(data), len(data))
    env.monkeypatch.setattr(engine_setup, "PINS", (pin,) + env.pins[1:])
    env.fetch.blobs[pin.url] = data
    result = go(env)
    assert not result.ok and result.message.endswith("Nothing was changed.")


def test_python_archive_without_python_exe_is_refused(env):
    _use_python_tar(env, {"python/": None, "python/Lib/site.py": b"x"})
    result = go(env)
    assert not result.ok and "python.exe" in result.message and result.message.endswith("Nothing was changed.")
    assert not (env.home / "engine.new").exists() and env.run.calls == []


def test_archive_member_names_allow_list_accepts_legitimate_names_fast():
    """Fuzz: many names of the shapes a real Python tree has all pass, and the slowest takes well under a tenth of a
    second (no pattern that can run away on odd input)."""
    rng = random.Random(7)
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-."  # what the real archive's names use
    slowest = 0.0
    for _ in range(3000):
        parts = ["".join(rng.choice(alphabet) for _ in range(rng.randint(1, 30))).strip(" .") or "x"
                 for _ in range(rng.randint(0, 8))]
        name = "/".join(["python", *parts])
        started = time.perf_counter()
        accepted = engine_setup._python_member_ok(name)
        slowest = max(slowest, time.perf_counter() - started)
        assert accepted, name
    assert slowest < 0.1
    long_name = "python/" + "/".join(["a" * 200] * 40)
    started = time.perf_counter()
    engine_setup._python_member_ok(long_name + "\\" + "." * 10000)
    assert time.perf_counter() - started < 0.1


# ---- unexpected failures ---------------------------------------------------------------------------------------

def test_an_unexpected_file_error_stops_the_setup_and_cleans_up(env):
    env.fetch.fail_for[env.pins[2].url] = OSError(28, "No space left on device")
    result = go(env)
    assert not result.ok and "No space" not in result.message and result.message
    assert not (env.home / "engine.new").exists() and env.reserve.events == ["take", "give_back"]


def test_a_stop_never_touches_files_the_setup_did_not_make(env):
    sentinel = env.home / "other-file.txt"
    sentinel.write_text("mine", encoding="utf-8")
    other = env.home / "engines"  # a folder with a similar name
    other.mkdir()
    (other / "keep.txt").write_text("keep", encoding="utf-8")
    env.run.pip = Result(1, "", "")
    assert not go(env).ok
    assert sentinel.read_text(encoding="utf-8") == "mine" and (other / "keep.txt").exists()


# ---- the start check ---------------------------------------------------------------------------------------------

def _good_engine(env) -> list[dict]:
    assert go(env).ok
    return json.loads((env.engine / "engine.json").read_text(encoding="utf-8"))["files"]


def test_start_check_passes_on_a_finished_engine(env):
    _good_engine(env)
    assert engine_problem(env.engine, "gpu") is None


@pytest.mark.parametrize("which", range(10))
def test_start_check_blocks_on_each_missing_piece(env, which):
    files = _good_engine(env)
    entry = files[which % len(files)]
    (env.engine / entry["path"]).unlink()
    assert engine_problem(env.engine, "gpu") == INCOMPLETE


@pytest.mark.parametrize("change", [lambda d: d + b"x", lambda d: d[:-1] if len(d) > 1 else b""])
def test_start_check_blocks_on_a_size_that_differs(env, change):
    files = _good_engine(env)
    target = env.engine / files[-1]["path"]
    target.write_bytes(change(target.read_bytes()))
    assert engine_problem(env.engine, "gpu") == INCOMPLETE


def test_start_check_blocks_on_a_missing_folder_or_manifest(env, tmp_path):
    assert engine_problem(tmp_path / "no-engine-here", "gpu") == NOT_SET_UP
    (tmp_path / "bare").mkdir()
    assert engine_problem(tmp_path / "bare", "cpu") == NOT_SET_UP
    _good_engine(env)
    (env.engine / "engine.json").unlink()
    assert engine_problem(env.engine, "gpu") == NOT_SET_UP


@pytest.mark.parametrize("version, message", [(0, DIFFERENT), (3, DIFFERENT), (99, DIFFERENT)])
def test_start_check_blocks_on_older_manifest(env, version, message):
    _good_engine(env)
    manifest = json.loads((env.engine / "engine.json").read_text(encoding="utf-8"))
    manifest["setup_version"] = version
    (env.engine / "engine.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert engine_problem(env.engine, "gpu") == message


@pytest.mark.parametrize("text", [
    "", "not json", "[]", "null", "42", '"text"', "{}", '{"setup_version": 1}', '{"setup_version": 1, "files": null}',
    '{"setup_version": 1, "files": "x"}', '{"setup_version": 1, "files": [1]}',
    '{"setup_version": 1, "files": [{"path": "python/python.exe"}]}',
    '{"setup_version": 1, "files": [{"path": "python/python.exe", "size": "3"}]}',
    '{"setup_version": 1, "files": [{"path": "python/python.exe", "size": true}]}',
    '{"setup_version": 1, "files": [{"path": 5, "size": 3}]}',
    '{"setup_version": "1", "files": []}', '{"setup_version": true, "files": []}', "\ufeff{broken",
])
def test_start_check_blocks_on_an_unreadable_or_odd_manifest(env, text):
    _good_engine(env)
    (env.engine / "engine.json").write_text(text, encoding="utf-8")
    assert engine_problem(env.engine, "gpu") == INCOMPLETE


def test_start_check_blocks_on_a_manifest_that_lists_files_outside_the_folder(env):
    """Finding 29: start from a manifest that passes, change ONE listed path, and see each bad path refused. (A harmless
    path in a manifest that is wrong in some other way would also be refused: that proves nothing about the path.)"""
    (env.home / "outside.bin").write_bytes(b"abc")  # a real file of the size the entry says, so only containment can refuse it
    _good_engine(env)
    good = json.loads((env.engine / "engine.json").read_text(encoding="utf-8"))
    assert engine_problem(env.engine, "gpu") is None  # the unchanged manifest passes
    target = next(i for i, entry in enumerate(good["files"]) if entry["path"] == "model/config.json")
    for path in ("../outside.bin", "..\\outside.bin", str(env.home / "outside.bin"), "/x", "python/../../outside.bin",
                 "model/./config.json", "model//config.json", "model/config.json\x00", "C:model/config.json"):
        manifest = json.loads(json.dumps(good))
        manifest["files"][target] = {"path": path, "size": 3 if "outside" in path else manifest["files"][target]["size"]}
        (env.engine / "engine.json").write_text(json.dumps(manifest), encoding="utf-8")
        assert engine_problem(env.engine, "gpu") == INCOMPLETE, path
    (env.engine / "engine.json").write_text(json.dumps(good), encoding="utf-8")
    assert engine_problem(env.engine, "gpu") is None


def test_start_check_does_not_hash(env, monkeypatch):
    _good_engine(env)
    monkeypatch.setattr(engine_setup.hashlib, "sha256", lambda *a, **k: pytest.fail("the start check must not hash"))
    assert engine_problem(env.engine, "gpu") is None


# ---- the by-hand entry -------------------------------------------------------------------------------------------

def test_format_step_lines():
    assert engine_setup.format_step(SetupStep("download", "model.bin", 126_156_902, 483_546_902)) == \
        "download model.bin: 120.3 of 461.1 MB"
    assert engine_setup.format_step(SetupStep("download", "x", None, None)) == "download x"
    assert engine_setup.format_step(SetupStep("self-check", "", None, None)) == "self-check"
    assert engine_setup.format_step(SetupStep("python", "unpacking", None, None)) == "python unpacking"


def test_main_prints_each_step_and_the_message_and_exits_0(env, monkeypatch, capsys):
    seen = {}

    def fake_setup(home, engine, report, reserve, **kwargs):
        seen.update(home=home, engine=engine, reserve=reserve, kwargs=kwargs)
        for done in range(0, 1001, 10):  # a flood of progress: shown at most about once a second
            report(SetupStep("download", "model.bin", done * 1_000_000, 1_000_000_000))
        report(SetupStep("self-check", "", None, None))
        return SetupResult(True, DONE)

    monkeypatch.setenv("TRANSCRIPT_SHELF_HOME", str(env.home))
    monkeypatch.setattr(engine_setup, "setup_engine", fake_setup)
    assert engine_setup.main([]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[-1] == DONE and lines[-2] == "self-check"
    downloads = [line for line in lines if line.startswith("download model.bin: ")]
    assert 1 <= len(downloads) <= 4 and downloads[-1].endswith("of 953.7 MB")  # the last one always shows
    assert seen["home"] == env.home and seen["engine"] == env.home / "engine"
    assert isinstance(seen["reserve"], engine_setup.LockReservation)


def test_main_builds_in_the_engine_folder_the_settings_name(env, monkeypatch, capsys):
    seen = {}
    elsewhere = env.tmp / "elsewhere" / "speech engine"
    (env.home / "settings.env").write_text(f"ENGINE_PATH={elsewhere}\n", encoding="utf-8")
    monkeypatch.setenv("TRANSCRIPT_SHELF_HOME", str(env.home))
    monkeypatch.setattr(engine_setup, "setup_engine",
                        lambda home, engine, report, reserve, **k: seen.update(engine=engine) or SetupResult(True, DONE))
    assert engine_setup.main([]) == 0 and seen["engine"] == elsewhere


def test_main_stops_with_the_settings_message_on_a_bad_settings_file(env, monkeypatch, capsys):
    (env.home / "settings.env").write_text("BUZZ_PATH=C:\\old\n", encoding="utf-8")
    monkeypatch.setenv("TRANSCRIPT_SHELF_HOME", str(env.home))
    started = []
    monkeypatch.setattr(engine_setup, "setup_engine", lambda *a, **k: started.append(1))
    assert engine_setup.main([]) == 1 and started == []
    assert capsys.readouterr().out.strip() == ("settings.env line 1 has BUZZ_PATH, which is no longer used: "
                                               "the tool no longer uses Buzz. Remove that line.")


def test_main_exits_1_with_the_reason_when_the_tool_is_open(holder, monkeypatch, capsys):
    monkeypatch.setenv("TRANSCRIPT_SHELF_HOME", str(holder))
    assert engine_setup.main([]) == 1
    assert capsys.readouterr().out.strip() == "Close Transcript Shelf first; the engine setup can't run while it is open."
    assert not (holder / "engine").exists() and not (holder / "engine.new").exists()


# ---- the by-hand entry puts itself in the job object ---------------------------------------------------------------

def test_main_contains_the_process_before_anything_else(env, monkeypatch):
    order = []
    monkeypatch.setenv("TRANSCRIPT_SHELF_HOME", str(env.home))
    monkeypatch.setattr(engine_setup, "contain_self", lambda: order.append("contain"), raising=False)
    monkeypatch.setattr(engine_setup, "setup_engine",
                        lambda *a, **k: order.append("setup") or SetupResult(True, DONE))
    assert engine_setup.main([]) == 0
    assert order == ["contain", "setup"]


def test_main_does_not_start_when_the_process_cannot_be_contained(env, monkeypatch, capsys):
    def fail():
        raise OSError("no job object")

    started = []
    monkeypatch.setenv("TRANSCRIPT_SHELF_HOME", str(env.home))
    monkeypatch.setattr(engine_setup, "contain_self", fail, raising=False)
    monkeypatch.setattr(engine_setup, "setup_engine", lambda *a, **k: started.append(1))
    assert engine_setup.main([]) == 1
    assert started == []
    assert "no job object" in capsys.readouterr().out
    assert not (env.home / "engine.new").exists()


_k = ctypes.WinDLL("kernel32", use_last_error=True)
_k.OpenProcess.restype = ctypes.c_void_p
_k.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
_k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
_k.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
_k.CloseHandle.argtypes = [ctypes.c_void_p]


def test_terminating_the_standalone_entry_ends_its_children(tmp_path):
    """The real job object, through a child process: kill the entry and the program it started goes with it."""
    environment = {**os.environ, "TRANSCRIPT_SHELF_HOME": str(tmp_path)}
    entry = subprocess.Popen([sys.executable, str(RUN_MAIN)], stdout=subprocess.PIPE, text=True, env=environment)
    child = None
    try:
        label, pid = entry.stdout.readline().split()
        assert label == "child"
        child = _k.OpenProcess(0x00100000 | 0x0001, 0, int(pid))  # SYNCHRONIZE | PROCESS_TERMINATE
        assert child
        assert _k.WaitForSingleObject(child, 0) != 0  # alive while the entry runs
        entry.kill()
        entry.wait()
        assert _k.WaitForSingleObject(child, 10_000) == 0  # gone with it
    finally:
        entry.kill()
        entry.wait()
        entry.stdout.close()
        if child:
            _k.TerminateProcess(child, 1)
            _k.CloseHandle(child)


# ---- an old engine beside an engine: kept until the engine passes its own check ------------------------------------

def _bad_engine_fails(call, n):
    return Result(30 if call.exe_text == b"BAD" else 0, "", "")


def _engine_beside_old(env, engine_exe: bytes) -> None:
    make_old_engine(env.engine, exe=engine_exe)
    make_old_engine(mark(env.home / "engine.old"), exe=b"OLD")


def test_old_beside_a_working_engine_is_removed_only_after_the_engine_passes(env):
    _engine_beside_old(env, b"GOOD")
    assert go(env).ok
    first = env.run.checks_made()[0]
    assert first.cwd == env.engine and first.exe_text == b"GOOD"
    assert first.siblings["engine.old"] is True  # still kept at the moment of the check


def test_old_beside_an_engine_that_fails_its_check_is_put_back(env):
    _engine_beside_old(env, b"BAD")
    env.run.behave = _bad_engine_fails
    env.fetch.fail_for[env.pins[0].url] = net.NetError("offline")  # the setup stops right after the clean-up
    result = go(env)
    assert not result.ok and "could not be downloaded" in result.message
    assert env.run.checks_made()[0].cwd == env.engine
    assert (env.engine / "python" / "python.exe").read_bytes() == b"OLD" and engine_problem(env.engine, "gpu") is None
    assert not (env.home / "engine.old").exists() and not (env.home / "engine.new").exists()


def test_old_beside_an_engine_whose_check_cannot_run_is_put_back(env):
    _engine_beside_old(env, b"BAD")

    def cannot_run(call, n):
        if call.exe_text == b"BAD":
            raise FileNotFoundError("python.exe is not there")
        return Result(0, "", "")

    env.run.behave = cannot_run
    env.fetch.fail_for[env.pins[0].url] = net.NetError("offline")
    assert not go(env).ok
    assert (env.engine / "python" / "python.exe").read_bytes() == b"OLD"
    assert not (env.home / "engine.old").exists() and not (env.home / "engine.new").exists()


def test_old_put_back_then_the_setup_goes_on_to_replace_it(env):
    _engine_beside_old(env, b"BAD")
    env.run.behave = _bad_engine_fails
    assert go(env) == SetupResult(True, DONE)
    assert (env.engine / "python" / "python.exe").read_bytes() == b"NEW"
    assert not (env.home / "engine.old").exists() and not (env.home / "engine.new").exists()


def test_failed_final_check_then_blocked_rollback_then_another_setup_keeps_the_last_working_engine(env):
    """Setup 1: the new engine fails its final check and the rollback rename is blocked (a file held open), so
    ``engine`` holds the failed engine and ``engine.old`` the working one. Setup 2 must not throw ``engine.old`` away."""
    make_old_engine(env.engine, exe=b"OLD")

    def new_engine_in_place_fails(call, n):
        if call.cwd.name == "engine" and call.exe_text == b"NEW":
            if not env.handles:
                env.handles.append(open(call.cwd / "python" / "python.exe", "rb"))  # blocks engine -> engine.new
            return Result(30, "", "")
        return Result(0, "", "")

    env.run.behave = new_engine_in_place_fails
    assert go(env) == SetupResult(False, IN_USE)
    assert (env.engine / "python" / "python.exe").read_bytes() == b"NEW"  # the failed one in place
    assert (env.home / "engine.old" / "python" / "python.exe").read_bytes() == b"OLD"
    for handle in env.handles:
        handle.close()
    env.handles.clear()
    env.sleeps.clear()
    env.run = FakeRun(env.engine)
    env.run.behave = lambda call, n: Result(30 if call.exe_text == b"NEW" else 0, "", "")  # no longer blocked
    env.fetch.fail_for[env.pins[0].url] = net.NetError("offline")  # the second attempt then stops at once
    assert not go(env).ok
    assert (env.engine / "python" / "python.exe").read_bytes() == b"OLD" and engine_problem(env.engine, "gpu") is None
    assert not (env.home / "engine.old").exists() and not (env.home / "engine.new").exists()


def test_the_put_back_stops_with_a_plain_message_when_a_rename_stays_blocked(env):
    _engine_beside_old(env, b"BAD")
    env.run.behave = _bad_engine_fails
    env.handles.append(open(env.engine / "python" / "python.exe", "rb"))  # the failing engine cannot be moved away
    assert go(env) == SetupResult(False, IN_USE)
    assert env.sleeps == [1] * 5
    assert (env.home / "engine.old" / "python" / "python.exe").read_bytes() == b"OLD"  # still there, as a leftover


# ---- removing a folder keeps its marker until the rest is gone -----------------------------------------------------

def test_interrupted_cleanup_keeps_the_marker_so_the_next_setup_can_finish(env):
    leftover = mark(env.home / "engine.new")
    (leftover / "python").mkdir()
    (leftover / "python" / "inner.bin").write_bytes(b"removable")
    (leftover / "aaa.txt").write_bytes(b"removable")
    (leftover / "zzz.bin").write_bytes(b"held by another program")  # a top-level file, met after the marker
    env.handles.append(open(leftover / "zzz.bin", "rb"))
    first = go(env)
    assert not first.ok and first.message
    assert (leftover / OWNED_MARKER).is_file()  # still ours: the next run may clear it
    for handle in env.handles:
        handle.close()
    env.handles.clear()
    assert go(env) == SetupResult(True, DONE)
    assert not (env.home / "engine.new").exists()


def test_a_failed_cleanup_after_a_stop_leaves_a_marked_folder(env):
    """A stop removes engine.new best-effort; a file held open must not strip the marker off what is left."""
    def hold_a_file(call):
        env.handles.append(open(call.cwd / "setup-pip.log", "rb"))  # a top-level file, met after the marker

    env.run.on_first_check = hold_a_file
    env.run.behave = lambda call, n: Result(30, "", "")
    assert not go(env).ok
    assert (env.home / "engine.new" / OWNED_MARKER).is_file()
    for handle in env.handles:
        handle.close()
    env.handles.clear()
    env.run = FakeRun(env.engine)
    assert go(env) == SetupResult(True, DONE)


# =====================================================================================================================
# Task 22, half 2: the processor engine. The manifest names its device; a switch is safe to fail; recovery checks each
# engine against its own device. Everything below uses the same fakes: no download, no real engine, no real settings.
# =====================================================================================================================

REAL_PINS = engine_setup.PINS  # taken when this file is imported: the fixture only replaces them while a test runs
MISMATCH_CPU = ("The speech engine is set up for the graphics card, but the settings use the processor. Switch it in "
                "Settings, or run the engine setup again.")
MISMATCH_GPU = ("The speech engine is set up for the processor, but the settings use the graphics card. Switch it in "
                "Settings, or run the engine setup again.")
SETTING_NOT_SAVED = "The setting could not be saved, so the speech engine was put back as it was."


def make_engine_for(folder: Path, device: str, exe: bytes = b"X", marker: bool = False, version: int = 2) -> Path:
    """A whole engine for ``device`` as a version-2 setup writes it (the graphics card's has the two cuBLAS files)."""
    files = {"python/python.exe": exe, "python/python314.dll": b"DLL", "model/config.json": b"{}",
             "model/model.bin": b"MODEL"}
    if device == "gpu":
        files.update({"libs/cublas64_12.dll": b"x", "libs/cublasLt64_12.dll": b"y"})
    for relative, data in files.items():
        target = folder / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    manifest = {"setup_version": version, "device": device, "files": [{"path": p, "size": len(d)} for p, d in files.items()]}
    (folder / "engine.json").write_text(json.dumps(manifest), encoding="utf-8")
    if marker:
        mark(folder)
    return folder


def engine_files(folder: Path) -> dict[str, bytes]:
    """The files of an engine folder, without the setup's own marker (a swap writes it and a rollback leaves it)."""
    return {name: data for name, data in tree(folder).items() if name != OWNED_MARKER}


def write_manifest_text(folder: Path, **manifest) -> None:
    (folder / "engine.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_legacy_manifest_reads_as_gpu(env):
    """Ariel's installed engine: version 1, no device field, the cuBLAS files. It reads as the graphics card, with the file
    checks it always had, and is never read as the processor's."""
    make_old_engine(env.engine)
    assert engine_setup.manifest_device(env.engine) == "gpu"
    assert engine_problem(env.engine, "gpu") is None
    assert engine_problem(env.engine, "cpu") == MISMATCH_CPU
    (env.engine / "libs" / "cublasLt64_12.dll").unlink()
    assert engine_problem(env.engine, "gpu") == INCOMPLETE  # the same file check as before: a missing piece is incomplete


@pytest.mark.parametrize("manifest", [
    {"setup_version": 1, "files": [{"path": "python/python.exe", "size": 3}]},  # no cuBLAS files: not the legacy shape
    {"setup_version": 1, "device": "gpu", "files": [
        {"path": "libs/cublas64_12.dll", "size": 1}, {"path": "libs/cublasLt64_12.dll", "size": 1}]},  # v1 has no device
    {"setup_version": 1, "device": "cpu", "files": []},
])
def test_a_version_1_manifest_that_is_not_the_legacy_shape_is_malformed(env, manifest):
    make_old_engine(env.engine)
    write_manifest_text(env.engine, **manifest)
    assert engine_setup.manifest_device(env.engine) is None
    assert engine_problem(env.engine, "gpu") == INCOMPLETE and engine_problem(env.engine, "cpu") == INCOMPLETE


def test_cpu_manifest_needs_no_cublas(env):
    make_engine_for(env.engine, "cpu")
    assert not (env.engine / "libs").exists()
    assert engine_setup.manifest_device(env.engine) == "cpu"
    assert engine_problem(env.engine, "cpu") is None
    # ... while the graphics card's manifest does need them, whatever else it lists
    make_engine_for(env.tmp / "gpu-engine", "gpu")
    assert engine_problem(env.tmp / "gpu-engine", "gpu") is None
    manifest = json.loads((env.tmp / "gpu-engine" / "engine.json").read_text(encoding="utf-8"))
    manifest["files"] = [e for e in manifest["files"] if not e["path"].startswith("libs/")]
    write_manifest_text(env.tmp / "gpu-engine", **manifest)
    assert engine_problem(env.tmp / "gpu-engine", "gpu") == INCOMPLETE


def test_cpu_files_are_still_checked(env):
    make_engine_for(env.engine, "cpu")
    (env.engine / "python" / "python314.dll").unlink()
    assert engine_problem(env.engine, "cpu") == INCOMPLETE


def test_device_mismatch_reported(env):
    make_engine_for(env.engine, "gpu")
    assert engine_problem(env.engine, "cpu") == MISMATCH_CPU
    make_engine_for(env.tmp / "cpu-engine", "cpu")
    assert engine_problem(env.tmp / "cpu-engine", "gpu") == MISMATCH_GPU
    for words in (MISMATCH_CPU, MISMATCH_GPU):
        assert "\\" not in words and "engine.json" not in words  # plain words, no path


@pytest.mark.parametrize("manifest", [
    {"setup_version": 2, "files": []},
    {"setup_version": 2, "device": None, "files": []},
    {"setup_version": 2, "device": "GPU", "files": []},
    {"setup_version": 2, "device": "tpu", "files": []},
    {"setup_version": 2, "device": 5, "files": []},
    {"setup_version": 2, "device": ["cpu"], "files": []},
    {"setup_version": 2, "device": "", "files": []},
])
def test_version2_manifest_without_device_is_malformed(env, manifest):
    make_engine_for(env.engine, "cpu")
    write_manifest_text(env.engine, **manifest)
    assert engine_problem(env.engine, "cpu") == INCOMPLETE and engine_problem(env.engine, "gpu") == INCOMPLETE
    assert engine_setup.manifest_device(env.engine) is None


@pytest.mark.parametrize("version, expected", [(0, DIFFERENT), (3, DIFFERENT), (True, INCOMPLETE), ("2", INCOMPLETE)])
def test_other_manifest_versions_keep_their_words(env, version, expected):
    make_engine_for(env.engine, "cpu")
    write_manifest_text(env.engine, setup_version=version, device="cpu", files=[])
    assert engine_problem(env.engine, "cpu") == expected


def test_a_new_setup_writes_version_2_with_its_device(env):
    assert go(env, device="cpu").ok
    manifest = json.loads((env.engine / "engine.json").read_text(encoding="utf-8"))
    assert manifest["setup_version"] == 2 and manifest["device"] == "cpu"
    assert not any(entry["path"].startswith("libs/") for entry in manifest["files"])
    assert engine_problem(env.engine, "cpu") is None and engine_problem(env.engine, "gpu") == MISMATCH_GPU


def test_cpu_setup_fetches_no_cublas_and_counts_its_space(env):
    result = go(env, device="cpu")
    assert result == SetupResult(True, DONE)
    cublas = next(p for p in env.pins if p.kind == "cublas")
    assert [url for url, _, _ in env.fetch.calls] == [p.url for p in env.pins if p.kind != "cublas"]
    assert cublas.url not in [url for url, _, _ in env.fetch.calls]
    assert not (env.engine / "libs").exists() and not (env.home / "engine.new").exists()
    stages = []
    for step in env.steps:
        if not stages or stages[-1] != step.stage:
            stages.append(step.stage)
    assert stages == ["download", "python", "packages", "model", "self-check", "swap", "self-check", "done"]  # no libs
    last = {}
    for step in env.steps:
        if step.stage == "download":
            last[step.name] = step
    assert sum(step.total_bytes for step in last.values()) == engine_setup.download_total("cpu")  # what it fetches
    assert engine_setup.download_total("gpu") - engine_setup.download_total("cpu") == cublas.size
    assert engine_setup.download_total("gpu") == sum(p.size for p in env.pins)
    assert all(step.done_bytes == step.total_bytes for step in last.values())


def test_cpu_setup_asks_for_the_processors_space_and_the_graphics_cards_asks_for_its_own(env, monkeypatch):
    asked = []
    monkeypatch.setattr(engine_setup, "_free_space", lambda path: asked.append(path) or 0)
    drive = env.engine.drive or env.engine.anchor
    for device, gigabytes in (("cpu", engine_setup.space_needed("cpu")), ("gpu", engine_setup.space_needed("gpu"))):
        assert go(env, device=device) == SetupResult(False, "Not enough free space: the speech engine needs about "
                                                            f"{-(-gigabytes // 10 ** 9)} GB free on {drive}.")
    assert len(asked) == 2 and env.fetch.calls == []


def test_cpu_space_check_counts_peak_not_downloads(env, monkeypatch):
    """The peak is the downloads, the unpacked Python and packages and the staging copy kept until the swap: far more than
    the bytes fetched, which is what the progress total counts. The two are computed apart."""
    monkeypatch.setattr(engine_setup, "PINS", REAL_PINS)
    fetched = engine_setup.download_total("cpu")
    peak = engine_setup.space_needed("cpu")
    assert fetched == sum(p.size for p in REAL_PINS if p.kind != "cublas") and fetched < 600_000_000
    assert peak > 2 * fetched and peak % 1_000_000_000 == 0  # peak, not downloads; in whole gigabytes, rounded up
    assert peak < engine_setup.space_needed("gpu")
    cublas = next(p for p in REAL_PINS if p.kind == "cublas")
    assert engine_setup.space_needed("gpu") - peak >= cublas.size  # the 549 MB it does not fetch, and what it unpacks to
    # With room for twice the downloads and no more, the setup is refused; with the peak, it goes ahead.
    monkeypatch.setattr(engine_setup, "_free_space", lambda path: 2 * fetched)
    assert not go(env, device="cpu").ok and env.fetch.calls == []
    monkeypatch.setattr(engine_setup, "_free_space", lambda path: peak - 1)
    assert not go(env, device="cpu").ok and env.fetch.calls == []


def test_cpu_setup_with_room_for_its_peak_goes_ahead(env, monkeypatch):
    needed = engine_setup.space_needed("cpu")  # with the fixture's small pins
    monkeypatch.setattr(engine_setup, "_free_space", lambda path: needed - 1)
    assert not go(env, device="cpu").ok and env.fetch.calls == []
    monkeypatch.setattr(engine_setup, "_free_space", lambda path: needed)
    assert go(env, device="cpu").ok


def test_the_graphics_card_setup_is_unchanged(env):
    assert go(env).ok and go(env, device="gpu").ok
    assert [url for url, _, _ in env.fetch.calls][:len(env.pins)] == [p.url for p in env.pins]  # cuBLAS included
    assert engine_problem(env.engine, "gpu") is None


def test_an_unknown_device_is_refused_before_anything_is_touched(env):
    with pytest.raises(ValueError):
        go(env, device="tpu")
    with pytest.raises(ValueError):
        engine_setup.switch_device(env.home, env.engine, "tpu", env.reserve, env.steps.append)
    assert env.reserve.events == [] and env.fetch.calls == [] and not env.home.joinpath("engine.new").exists()


@pytest.mark.parametrize("device", ["gpu", "cpu"])
def test_every_self_check_is_told_the_device(env, device):
    go(env, device=device)
    first, final = env.run.checks_made()
    assert first.env["TRANSCRIPT_SHELF_DEVICE"] == device and final.env["TRANSCRIPT_SHELF_DEVICE"] == device


def test_the_processors_failed_self_check_says_so_and_changes_nothing(env):
    make_engine_for(env.engine, "gpu", exe=b"OLD", marker=True)
    before = engine_files(env.engine)
    env.run.behave = lambda call, n: Result(30, "", "")
    result = go(env, device="cpu")
    assert result == SetupResult(False, "The processor could not be used, so the new engine was not installed.")
    assert engine_files(env.engine) == before


# ---- the by-hand entry takes the device from ENGINE_DEVICE or --device --------------------------------------------------

def _main_with(env, monkeypatch, argv, settings_text=""):
    seen = {}
    if settings_text:
        (env.home / "settings.env").write_text(settings_text, encoding="utf-8")
    monkeypatch.setenv("TRANSCRIPT_SHELF_HOME", str(env.home))
    monkeypatch.setattr(engine_setup, "setup_engine", lambda home, engine, report, reserve, **k: seen.update(k) or
                        SetupResult(True, DONE))
    return engine_setup.main(argv), seen


@pytest.mark.parametrize("argv, settings_text, device", [
    ([], "", "gpu"), ([], "ENGINE_DEVICE=cpu\n", "cpu"), ([], "ENGINE_DEVICE=gpu\n", "gpu"),
    (["--device", "cpu"], "", "cpu"), (["--device", "gpu"], "ENGINE_DEVICE=cpu\n", "gpu"),
    (["--device", "cpu"], "ENGINE_DEVICE=cpu\n", "cpu"),
])
def test_main_takes_the_device_from_the_setting_or_its_own_argument(env, monkeypatch, argv, settings_text, device):
    code, seen = _main_with(env, monkeypatch, argv, settings_text)
    assert code == 0 and seen["device"] == device


@pytest.mark.parametrize("argv", [["--device", "tpu"], ["--device"], ["--device", "GPU"], ["cpu"], ["--device=cpu", "x"]])
def test_main_refuses_a_wrong_argument_with_exit_2(env, monkeypatch, capsys, argv):
    started = []
    monkeypatch.setenv("TRANSCRIPT_SHELF_HOME", str(env.home))
    monkeypatch.setattr(engine_setup, "setup_engine", lambda *a, **k: started.append(1))
    with pytest.raises(SystemExit) as raised:
        engine_setup.main(argv)
    assert raised.value.code == 2 and started == []


def test_main_with_its_own_device_does_not_write_the_setting(env, monkeypatch):
    _main_with(env, monkeypatch, ["--device", "cpu"])
    assert not (env.home / "settings.env").exists()  # a by-hand build never changes what the window will ask of it


# ---- the safe switch -----------------------------------------------------------------------------------------------------

class Crash(BaseException):
    """A stop the switch cannot catch: the process ending between the swap and the write."""


class Switching:
    """What the switch's outside parts saw, in order: the reservation, the setting's write, the worker's refresh. Each one
    also notes how the engine folders stood at that moment."""

    def __init__(self, env):
        self.env = env
        self.events: list[str] = []
        self.seen: dict[str, dict] = {}
        self.fail_write: BaseException | None = None
        self.reservation = self._Reservation(self)

    def state(self) -> dict:
        engine, old = self.env.engine, self.env.home / "engine.old"
        return {"device": engine_setup.manifest_device(engine) if (engine / "engine.json").is_file() else None,
                "exe": (engine / "python" / "python.exe").read_bytes() if (engine / "python" / "python.exe").is_file() else None,
                "old": old.is_dir(),
                "old_exe": (old / "python" / "python.exe").read_bytes() if (old / "python" / "python.exe").is_file() else None,
                "settings": (self.env.home / "settings.env").read_bytes() if (self.env.home / "settings.env").exists() else None}

    def write(self, home, device):
        self.events.append("write")
        self.seen["write"] = self.state()
        if self.fail_write is not None:
            raise self.fail_write

    def publish(self, device):
        self.events.append(f"publish {device}")
        self.seen["publish"] = self.state()

    class _Reservation:
        def __init__(self, owner):
            self.owner = owner

        def take(self):
            self.owner.events.append("take")
            return None

        def give_back(self):
            self.owner.events.append("give_back")
            self.owner.seen["give_back"] = self.owner.state()


@pytest.fixture
def sw(env):
    return Switching(env)


def switch(env, sw, device="cpu", **over) -> SetupResult:
    arguments = dict(home=env.home, engine=env.engine, device=device, reservation=sw.reservation,
                     report=env.steps.append, publish=sw.publish, write_setting=sw.write, fetch=env.fetch, run=env.run,
                     helper=env.helper, sleep=env.sleeps.append)
    arguments.update(over)
    return engine_setup.switch_device(**arguments)


def test_a_switch_gives_the_new_engine_and_says_so(env, sw):
    make_old_engine(env.engine, exe=b"OLD")  # Ariel's engine: the legacy graphics card manifest
    assert switch(env, sw, "cpu") == SetupResult(True, "The speech engine now runs on the processor.")
    assert engine_setup.manifest_device(env.engine) == "cpu" and engine_problem(env.engine, "cpu") is None
    assert (env.engine / "python" / "python.exe").read_bytes() == b"NEW"
    assert not (env.home / "engine.new").exists() and not (env.home / "engine.old").exists()
    assert env.steps[-1] == SetupStep("done", "", None, None)
    # and back again, from a version-2 graphics card engine's point of view
    assert switch(env, sw, "gpu") == SetupResult(True, "The speech engine now runs on the graphics card.")
    assert engine_setup.manifest_device(env.engine) == "gpu" and (env.engine / "libs" / "cublas64_12.dll").is_file()


def test_the_switch_builds_the_new_device_in_staging_with_the_working_engine_in_place(env, sw):
    make_old_engine(env.engine, exe=b"OLD")
    switch(env, sw, "cpu")
    first = env.run.checks_made()[0]
    assert first.cwd == env.home / "engine.new" and first.env["TRANSCRIPT_SHELF_DEVICE"] == "cpu"
    assert first.siblings["engine"] is True  # the working engine was still where it was
    assert [url for url, _, _ in env.fetch.calls] == [p.url for p in env.pins if p.kind != "cublas"]


def test_setting_written_only_after_swap(env, sw):
    make_old_engine(env.engine, exe=b"OLD")
    result = switch(env, sw, "cpu")
    assert result.ok
    assert sw.events == ["take", "write", "publish cpu", "give_back"]  # the setting, then the worker, then the release
    after_swap = {"device": "cpu", "exe": b"NEW", "old": True, "old_exe": b"OLD", "settings": None}
    assert sw.seen["write"] == after_swap  # the new engine in place and the old one kept, the file not yet written
    assert sw.seen["publish"] == after_swap and sw.seen["give_back"] == after_swap  # engine.old goes after the release
    assert not (env.home / "engine.old").exists()


def test_the_real_setting_is_written_in_place_keeping_the_rest_of_the_file(env, sw):
    make_old_engine(env.engine, exe=b"OLD")
    (env.home / "settings.env").write_bytes(b"# mine\r\nWORD_LIST=Python.\r\nENGINE_DEVICE=gpu\r\n")
    assert switch(env, sw, "cpu", write_setting=None).ok
    assert (env.home / "settings.env").read_bytes() == b"# mine\r\nWORD_LIST=Python.\r\nENGINE_DEVICE=cpu\r\n"
    from transcript_shelf.settings import load_settings

    assert load_settings(env.home, {}).engine_device == "cpu"


@pytest.mark.parametrize("fails", ["download", "pip", "self-check", "in-place check"])
def test_failed_switch_leaves_engine_and_setting_unchanged(env, sw, fails):
    make_old_engine(env.engine, exe=b"OLD")
    (env.home / "settings.env").write_text("# mine\nENGINE_DEVICE=gpu\n", encoding="utf-8")
    before_files, before_settings = engine_files(env.engine), (env.home / "settings.env").read_bytes()
    assert len(before_files) == 7 and before_files["python/python.exe"] == b"OLD"  # (a comparison of nothing proves nothing)
    if fails == "download":
        env.fetch.fail_for[env.pins[0].url] = net.NetError("offline")
    elif fails == "pip":
        env.run.pip = Result(1, "", "boom")
    elif fails == "self-check":
        env.run.behave = lambda call, n: Result(30, "", "")
    else:
        env.run.behave = lambda call, n: Result(30 if n == 2 else 0, "", "")  # the second check, run in place
    result = switch(env, sw, "cpu")
    assert not result.ok and result.message
    assert engine_files(env.engine) == before_files and engine_problem(env.engine, "gpu") is None
    assert (env.home / "settings.env").read_bytes() == before_settings
    assert sw.events == ["take", "give_back"]  # nothing was written and the worker was told nothing
    assert not (env.home / "engine.new").exists() and not (env.home / "engine.old").exists()


@pytest.mark.parametrize("error", ["settings", "os"])
def test_settings_write_failure_after_swap_undoes_it(env, sw, error):
    from transcript_shelf.settings import SettingsError

    make_old_engine(env.engine, exe=b"OLD")
    before = engine_files(env.engine)
    assert len(before) == 7 and before["python/python.exe"] == b"OLD"
    sw.fail_write = SettingsError("settings.env could not be saved") if error == "settings" else OSError("disk")
    result = switch(env, sw, "cpu")
    assert result == SetupResult(False, SETTING_NOT_SAVED)
    assert sw.seen["write"]["device"] == "cpu"  # the swap had happened when the write failed
    assert engine_files(env.engine) == before and engine_problem(env.engine, "gpu") is None
    assert not (env.home / "engine.new").exists() and not (env.home / "engine.old").exists()
    assert sw.events == ["take", "write", "give_back"]  # never told the worker


def test_a_swap_that_cannot_be_undone_keeps_the_old_engine_for_the_next_start(env, sw):
    make_old_engine(env.engine, exe=b"OLD")

    def write_that_fails_with_a_file_held(home, device):
        env.handles.append(open(env.engine / "python" / "python.exe", "rb"))  # now blocks engine -> engine.new
        raise OSError("disk")

    result = switch(env, sw, "cpu", write_setting=write_that_fails_with_a_file_held)
    assert result.message.startswith(IN_USE) and not result.ok
    assert sw.events == ["take"]  # the reservation is kept: the engine in place is not the one the setting names
    assert env.sleeps == [1] * 5
    assert (env.home / "engine.old" / "python" / "python.exe").read_bytes() == b"OLD"  # kept: the next start offers a choice


def crash_after_the_swap(env, sw):
    make_old_engine(env.engine, exe=b"OLD")
    sw.fail_write = Crash()
    with pytest.raises(Crash):
        switch(env, sw, "cpu")
    return engine_files(env.home / "engine.old")


def test_crash_between_swap_and_write_offers_choice_at_start(env, sw):
    legacy = crash_after_the_swap(env, sw)
    assert sw.events == ["take", "write", "give_back"]  # even a crash hands the reservation back
    assert engine_setup.manifest_device(env.engine) == "cpu" and (env.home / "engine.old").is_dir()
    assert not (env.home / "settings.env").exists()  # the setting still says what it said: the graphics card
    assert engine_setup.interrupted_switch(env.engine, "gpu") == "cpu"  # the start asks: keep the processor, or go back
    assert engine_problem(env.engine, "gpu") == MISMATCH_GPU  # and, unanswered, it blocks with plain words
    assert engine_setup.interrupted_switch(env.engine, "cpu") is None  # the setting agrees: nothing to ask
    assert legacy["python/python.exe"] == b"OLD" and "libs/cublas64_12.dll" in legacy  # the old one is whole: going back works


def test_the_choice_is_not_offered_without_a_kept_old_engine_of_ours(env, sw):
    make_engine_for(env.engine, "cpu")
    assert engine_setup.interrupted_switch(env.engine, "gpu") is None  # a plain mismatch: no old engine, no switch cut short
    make_old_engine(env.home / "engine.old")  # not marked: not ours
    assert engine_setup.interrupted_switch(env.engine, "gpu") is None
    mark(env.home / "engine.old")
    assert engine_setup.interrupted_switch(env.engine, "gpu") == "cpu"
    (env.engine / "engine.json").write_text("not json", encoding="utf-8")
    assert engine_setup.interrupted_switch(env.engine, "gpu") is None  # an unreadable manifest is not a device to offer
    assert engine_setup.interrupted_switch(env.tmp / "no-engine", "gpu") is None


def test_keeping_the_new_device_after_a_crash_writes_the_setting_and_drops_the_old_engine(env, sw):
    crash_after_the_swap(env, sw)
    sw.events.clear()
    sw.fail_write = None  # the next start: nothing crashes now
    result = engine_setup.keep_switched_device(env.home, env.engine, sw.reservation, publish=sw.publish,
                                               write_setting=sw.write, run=env.run, helper=env.helper)
    assert result == SetupResult(True, "The speech engine now runs on the processor.")
    assert sw.events == ["take", "write", "publish cpu", "give_back"]
    assert not (env.home / "engine.old").exists() and engine_problem(env.engine, "cpu") is None
    assert engine_setup.interrupted_switch(env.engine, "cpu") is None


def test_keeping_the_new_device_with_a_write_that_fails_changes_nothing(env, sw):
    crash_after_the_swap(env, sw)
    sw.events.clear()
    sw.fail_write = OSError("disk")
    result = engine_setup.keep_switched_device(env.home, env.engine, sw.reservation, write_setting=sw.write,
                                               run=env.run, helper=env.helper)
    assert not result.ok and result.message
    assert (env.home / "engine.old").is_dir() and engine_setup.manifest_device(env.engine) == "cpu"  # still offered next time


def test_going_back_after_a_crash_puts_the_old_engine_back_and_leaves_the_setting(env, sw):
    legacy = crash_after_the_swap(env, sw)
    sw.events.clear()
    result = engine_setup.undo_switch(env.home, env.engine, sw.reservation, sleep=env.sleeps.append)
    assert result == SetupResult(True, "The speech engine is back on the graphics card.")
    assert sw.events == ["take", "give_back"]  # no write: the setting never changed
    assert engine_files(env.engine) == legacy and engine_problem(env.engine, "gpu") is None
    assert not (env.home / "engine.old").exists() and not (env.home / "engine.new").exists()
    assert not (env.home / "settings.env").exists()


def test_going_back_is_refused_when_the_old_engine_is_not_whole(env, sw):
    crash_after_the_swap(env, sw)
    (env.home / "engine.old" / "libs" / "cublas64_12.dll").unlink()
    result = engine_setup.undo_switch(env.home, env.engine, sw.reservation, sleep=env.sleeps.append)
    assert not result.ok and "incomplete" in result.message
    assert engine_setup.manifest_device(env.engine) == "cpu" and engine_problem(env.engine, "cpu") is None  # untouched


@pytest.mark.parametrize("use", ["keep", "back"])
def test_the_start_choice_is_refused_while_a_link_runs(env, use):
    from transcript_shelf.gate import WindowReservation, WorkerGate

    make_engine_for(env.engine, "cpu")
    make_engine_for(mark(env.home / "engine.old"), "gpu")
    gate = WorkerGate()
    assert gate.claim(lambda: "a link") == "a link"
    reservation = WindowReservation(gate)
    if use == "keep":
        result = engine_setup.keep_switched_device(env.home, env.engine, reservation, write_setting=lambda h, d: None,
                                                   run=env.run, helper=env.helper)
    else:
        result = engine_setup.undo_switch(env.home, env.engine, reservation, sleep=env.sleeps.append)
    assert not result.ok and (env.home / "engine.old").is_dir() and engine_setup.manifest_device(env.engine) == "cpu"


# ---- the window's reservation ------------------------------------------------------------------------------------------

def test_switch_refused_while_a_link_runs(env, sw):
    from transcript_shelf.gate import WindowReservation, WorkerGate

    make_old_engine(env.engine, exe=b"OLD")
    gate = WorkerGate()
    assert gate.claim(lambda: "a link") == "a link"  # the worker has taken a link
    before = tree(env.tmp)
    result = switch(env, sw, "cpu", reservation=WindowReservation(gate))
    assert result == SetupResult(False, "A link is being transcribed. Wait for it to finish, then try again.")
    assert tree(env.tmp) == before and env.fetch.calls == [] and env.run.calls == [] and env.steps == []
    assert sw.events == [] and not gate.paused  # nothing written or told, and the worker was not paused for nothing
    gate.release()
    assert switch(env, sw, "cpu", reservation=WindowReservation(gate)).ok  # once it is done, the switch goes ahead


def test_switch_runs_with_the_window_holding_its_lock(env, sw):
    """The open window holds the tool lock and gives the switch its own reservation: the switch pauses the worker and never
    asks for the lock (it would be refused by the very copy that runs it), and the lock is still the window's after."""
    from transcript_shelf.gate import WindowReservation, WorkerGate

    window_lock = lock.acquire(env.home)
    assert window_lock is not None
    try:
        make_old_engine(env.engine, exe=b"OLD")
        gate = WorkerGate()
        seen = []

        def while_checking(call):
            seen.append((gate.paused, gate.claim(lambda: "taken")))  # the worker is paused: it gets no link now

        env.run.on_first_check = while_checking
        sw.publish = lambda device: sw.events.append(f"publish {gate.paused}")
        result = switch(env, sw, "cpu", reservation=WindowReservation(gate))
        assert result.ok
        assert seen == [(True, None)]
        assert sw.events == ["write", "publish True"]  # still paused when the setting and the worker's refresh were done
        assert not gate.paused and gate.claim(lambda: "next") == "next"  # released after: the worker carries on
        assert lock.acquire(env.home) is None  # the window's lock was never given up by the switch
    finally:
        window_lock.release()


def test_a_second_switch_while_one_runs_is_refused(env, sw):
    from transcript_shelf.gate import WindowReservation, WorkerGate

    make_old_engine(env.engine, exe=b"OLD")
    gate = WorkerGate()
    inner = []
    env.run.on_first_check = lambda call: inner.append(switch(env, sw, "gpu", reservation=WindowReservation(gate)))
    assert switch(env, sw, "cpu", reservation=WindowReservation(gate)).ok
    assert inner == [SetupResult(False, "The speech engine is already being changed.")]


def test_the_reservation_is_given_back_after_a_failed_or_crashed_switch(env, sw):
    from transcript_shelf.gate import WindowReservation, WorkerGate

    make_old_engine(env.engine, exe=b"OLD")
    gate = WorkerGate()
    env.run.pip = Result(1, "", "boom")
    assert not switch(env, sw, "cpu", reservation=WindowReservation(gate)).ok and not gate.paused
    env.run.pip = Result(0, "", "")
    sw.fail_write = Crash()
    with pytest.raises(Crash):
        switch(env, sw, "cpu", reservation=WindowReservation(gate))
    assert not gate.paused


# ---- recovery: each engine by its own device, and the parked fixes ----------------------------------------------------

def test_recovery_checks_each_engine_by_its_own_device(env):
    """The engine in place is a processor engine and the kept one a graphics card engine: the check of the first runs with
    its own device, the completeness of the second is read against its own (not the other's, and not the setting's)."""
    make_engine_for(env.engine, "cpu", exe=b"GOOD", marker=True)
    make_engine_for(mark(env.home / "engine.old"), "gpu", exe=b"OLD")
    env.fetch.fail_for[env.pins[0].url] = net.NetError("offline")  # the setup stops right after the clean-up
    assert not go(env, device="gpu").ok  # the setup is for the graphics card; the engine in place is the processor's
    first = env.run.checks_made()[0]
    assert first.cwd == env.engine and first.env["TRANSCRIPT_SHELF_DEVICE"] == "cpu"  # its own device, not the setup's
    assert not (env.home / "engine.old").exists()  # it passed: the old one went


def test_a_failing_gpu_engine_is_replaced_by_a_whole_cpu_backup_checked_as_a_cpu_engine(env):
    make_engine_for(env.engine, "gpu", exe=b"BAD", marker=True)
    make_engine_for(mark(env.home / "engine.old"), "cpu", exe=b"OLD")  # no cuBLAS files: whole as a processor engine
    env.run.behave = _bad_engine_fails
    env.fetch.fail_for[env.pins[0].url] = net.NetError("offline")
    assert not go(env, device="gpu").ok
    assert env.run.checks_made()[0].env["TRANSCRIPT_SHELF_DEVICE"] == "gpu"  # the failing one, by its own device
    assert (env.engine / "python" / "python.exe").read_bytes() == b"OLD"  # put back: whole against its own device
    assert engine_setup.manifest_device(env.engine) == "cpu"
    assert not (env.home / "engine.old").exists() and not (env.home / "engine.new").exists()


def test_recovery_never_puts_back_a_partly_deleted_old_engine_over_a_complete_one(env):
    """Parked from Task 3's re-check: an earlier removal of ``engine.old`` stopped half-way (its marker is kept to the
    end), and the engine in place fails its check for another reason. The half-deleted folder is not the last engine
    known to work: it is not put back."""
    make_engine_for(env.engine, "gpu", exe=b"BAD", marker=True)
    old = make_engine_for(mark(env.home / "engine.old"), "gpu", exe=b"OLD")
    (old / "libs" / "cublas64_12.dll").unlink()  # partly deleted: the manifest still lists it
    env.run.behave = _bad_engine_fails
    env.fetch.fail_for[env.pins[0].url] = net.NetError("offline")
    result = go(env)
    assert not result.ok and "could not be downloaded" in result.message
    assert (env.engine / "python" / "python.exe").read_bytes() == b"BAD"  # the complete engine in place stayed
    assert engine_problem(env.engine, "gpu") is None
    assert not (env.home / "engine.old").exists()  # the broken leftover was cleared


def test_recovery_restores_old_before_it_cleans_staging(env):
    """Parked from Task 3's re-check: the half-made ``engine.new`` went first, and then a blocked rename of ``engine.old``
    left neither. The backup is put back first, and only then is the staging folder removed."""
    old = make_old_engine(mark(env.home / "engine.old"), exe=b"OLD")
    staging = mark(env.home / "engine.new")
    (staging / "sentinel.bin").write_bytes(b"half made")
    env.handles.append(open(old / "python" / "python.exe", "rb"))  # the restore cannot move it yet
    assert go(env) == SetupResult(False, IN_USE)
    assert (staging / "sentinel.bin").read_bytes() == b"half made"  # staging is still there: it was not cleaned first
    assert (env.home / "engine.old" / "python" / "python.exe").is_file()
    for handle in env.handles:
        handle.close()
    env.handles.clear()
    env.fetch.fail_for[env.pins[0].url] = net.NetError("offline")
    assert not go(env).ok
    assert (env.engine / "python" / "python.exe").read_bytes() == b"OLD" and engine_problem(env.engine, "gpu") is None
    assert not (env.home / "engine.old").exists() and not (env.home / "engine.new").exists()


def test_an_old_engine_that_is_not_whole_is_not_restored_in_place_of_nothing(env):
    old = make_old_engine(mark(env.home / "engine.old"), exe=b"OLD")
    (old / "model" / "config.json").unlink()
    env.fetch.fail_for[env.pins[0].url] = net.NetError("offline")
    assert not go(env).ok
    assert not env.engine.exists()  # nothing whole to restore: the setup goes on to make a fresh engine
    assert not (env.home / "engine.old").exists()  # and the broken leftover, which is ours, is cleared


# =====================================================================================================================
# Fix round (Codex review of Task 22, findings 1, 2, 3, 4, 19, 21): what is accepted as an engine, what is deleted, what
# "keep" may discard, and what a failed swap leaves.
# =====================================================================================================================

def link_to(link: Path, target: Path) -> None:
    from test_repo import make_dir_link

    make_dir_link(link, target)


def other_apps_folder(root: Path, with_marker: bool = False) -> Path:
    """A folder that is not ours: it holds files of its own, and an ``engine.json`` of its own making."""
    folder = root / "other-app"
    (folder / "deep").mkdir(parents=True)
    (folder / "engine.json").write_text('{"app": "somebody else"}', encoding="utf-8")
    (folder / "their.dat").write_bytes(b"theirs")
    (folder / "deep" / "x.bin").write_bytes(b"x")
    if with_marker:
        mark(folder)
    return folder


@pytest.mark.parametrize("name", ["engine.new", "engine.old"])
def test_a_junction_with_a_marker_behind_it_is_never_followed_or_emptied(env, name):
    """Finding 1: a junction is not a folder this tool made, whatever its target holds (the marker included)."""
    target = other_apps_folder(env.tmp, with_marker=True)
    before = tree(target)
    link_to(env.home / name, target)
    result = go(env)
    assert not result.ok and "was not made by this tool" in result.message
    assert tree(target) == before and len(before) == 4  # nothing of the target was touched, deleted or marked
    assert env.fetch.calls == []


@pytest.mark.parametrize("name", ["engine.new", "engine.old"])
def test_a_junction_leftover_is_not_followed_by_a_switch_either(env, sw, name):
    make_old_engine(env.engine)
    target = other_apps_folder(env.tmp, with_marker=True)
    before = tree(target)
    link_to(env.home / name, target)
    assert not switch(env, sw, "cpu").ok
    assert tree(target) == before
    assert sw.events == ["take", "give_back"]


def test_an_engine_folder_that_is_a_junction_is_left_alone(env):
    target = make_old_engine(env.tmp / "elsewhere", marker=True)
    before = tree(target)
    link_to(env.engine, target)
    result = go(env)
    assert result == SetupResult(False, f"{env.engine} is not a speech engine this tool set up, so it was left alone.")
    assert tree(target) == before and env.fetch.calls == []


def test_an_unrelated_folder_with_an_engine_json_is_never_claimed_by_a_setup(env):
    """Finding 2: any folder with a file called engine.json used to be marked, parked and finally removed."""
    env.engine.parent.mkdir(exist_ok=True)
    folder = other_apps_folder(env.tmp)
    env.engine.mkdir()
    for item in folder.iterdir():
        item.rename(env.engine / item.name)
    before = tree(env.engine)
    result = go(env)
    assert result == SetupResult(False, f"{env.engine} is not a speech engine this tool set up, so it was left alone.")
    assert tree(env.engine) == before and OWNED_MARKER not in before  # not marked, not moved, not removed
    assert env.fetch.calls == [] and not (env.home / "engine.old").exists()


def test_an_unrelated_folder_with_an_engine_json_is_never_claimed_by_a_switch(env, sw):
    folder = other_apps_folder(env.tmp)
    folder.rename(env.engine)
    before = tree(env.engine)
    result = switch(env, sw, "cpu")
    assert not result.ok and "is not a speech engine this tool set up" in result.message
    assert tree(env.engine) == before and sw.events == ["take", "give_back"]


@pytest.mark.parametrize("how", ["marker", "legacy", "version 2"])
def test_a_folder_that_is_ours_is_still_accepted_and_replaced(env, how):
    """Ariel's installed engine is a version 1 manifest (with its marker from the first setup, or none); a version 2 one has
    its device. Each is recognised and replaced as before."""
    if how == "marker":
        make_old_engine(env.engine, marker=True)
        (env.engine / "engine.json").write_text("{not json at all", encoding="utf-8")  # ours by its marker alone
    elif how == "legacy":
        make_old_engine(env.engine)  # no marker: recognised by its manifest
    else:
        make_engine_for(env.engine, "cpu", marker=True)  # a version 2 engine is ours only with the tool's marker
    assert go(env) == SetupResult(True, DONE)
    assert (env.engine / "python" / "python.exe").read_bytes() == b"NEW"


def test_the_legacy_engine_still_switches(env, sw):
    make_old_engine(env.engine, exe=b"OLD")  # no marker, version 1: Ariel's install
    assert switch(env, sw, "cpu").ok and engine_setup.manifest_device(env.engine) == "cpu"


def test_recovery_never_runs_the_python_of_a_folder_that_is_not_ours(env):
    """Finding 2, the recovery half: an unrelated folder in the engine's place has its python.exe run by the leftover check."""
    folder = other_apps_folder(env.tmp)
    (folder / "python").mkdir()
    (folder / "python" / "python.exe").write_bytes(b"THEIRS")
    folder.rename(env.engine)
    make_old_engine(mark(env.home / "engine.old"))
    before = tree(env.engine)
    result = go(env)
    assert not result.ok and "is not a speech engine this tool set up" in result.message
    assert env.run.calls == [] and tree(env.engine) == before
    assert (env.home / "engine.old").is_dir()  # and the backup was not touched either


def test_undoing_a_switch_never_moves_a_folder_that_is_not_ours(env, sw):
    make_old_engine(mark(env.home / "engine.old"))
    folder = other_apps_folder(env.tmp)
    folder.rename(env.engine)
    before = tree(env.engine)
    result = engine_setup.undo_switch(env.home, env.engine, sw.reservation, sleep=env.sleeps.append)
    assert not result.ok and tree(env.engine) == before and (env.home / "engine.old").is_dir()


# ---- finding 3: keep checks before it discards ----------------------------------------------------------------------

def keep(env, sw, **over):
    arguments = dict(publish=sw.publish, write_setting=sw.write, run=env.run, helper=env.helper)
    arguments.update(over)
    return engine_setup.keep_switched_device(env.home, env.engine, sw.reservation, **arguments)


def test_keep_checks_the_installed_files_before_it_writes_or_deletes(env, sw):
    crash_after_the_swap(env, sw)
    sw.fail_write = None
    sw.events.clear()
    env.run.calls.clear()
    (env.engine / "model" / "model.bin").unlink()  # the new engine lost a file since the crash
    result = keep(env, sw)
    assert not result.ok and "incomplete" in result.message
    assert sw.events == ["take", "give_back"]  # no setting written, the worker not told
    assert (env.home / "engine.old" / "python" / "python.exe").read_bytes() == b"OLD"  # the working backup survives
    assert env.run.calls == []


def test_keep_runs_the_in_place_self_check_on_the_recorded_device_first(env, sw):
    crash_after_the_swap(env, sw)
    sw.fail_write = None
    sw.events.clear()
    env.run.calls.clear()
    env.run.behave = lambda call, n: Result(30, "", "")  # the engine in place does not pass its check
    result = keep(env, sw)
    assert not result.ok and result.message == "The processor could not be used, so the new engine was not installed."
    assert sw.events == ["take", "give_back"] and (env.home / "engine.old").is_dir()
    [check] = env.run.checks_made()
    assert check.cwd == env.engine and check.env["TRANSCRIPT_SHELF_DEVICE"] == "cpu"  # its own recorded device
    env.run.behave = None
    result = keep(env, sw)  # and when it passes, the setting is written and the backup goes
    assert result == SetupResult(True, "The speech engine now runs on the processor.")
    assert sw.events[-4:] == ["take", "write", "publish cpu", "give_back"] and not (env.home / "engine.old").exists()


def test_recovery_does_not_stand_in_the_setups_device_for_an_unreadable_manifest(env):
    """Finding 3, the second half: an engine whose manifest cannot be read has no device to be checked on, so it is not
    judged by the device of the setup that happens to be running; a whole backup replaces it."""
    make_engine_for(env.engine, "cpu", exe=b"BROKEN", marker=True)
    (env.engine / "engine.json").write_text("not json", encoding="utf-8")
    make_old_engine(mark(env.home / "engine.old"), exe=b"OLD")
    env.fetch.fail_for[env.pins[0].url] = net.NetError("offline")
    assert not go(env, device="gpu").ok
    assert env.run.checks_made() == []  # no check was run on a guess
    assert (env.engine / "python" / "python.exe").read_bytes() == b"OLD" and not (env.home / "engine.old").exists()


def test_recovery_checks_the_files_of_the_engine_in_place_not_only_its_self_check(env):
    make_old_engine(env.engine, exe=b"GOOD", marker=True)  # (marked: an unmarked legacy install must be complete to be ours)
    (env.engine / "model" / "model.bin").unlink()  # the manifest still lists it; the self-check would not notice
    make_old_engine(mark(env.home / "engine.old"), exe=b"OLD")
    env.fetch.fail_for[env.pins[0].url] = net.NetError("offline")
    assert not go(env).ok
    assert (env.engine / "python" / "python.exe").read_bytes() == b"OLD"  # the whole backup came back


# ---- finding 4: a failed swap never leaves the worker without its engine -------------------------------------------------

def test_a_new_engine_that_cannot_be_put_in_place_gives_the_old_one_back_at_once(env, sw):
    from transcript_shelf.gate import WindowReservation, WorkerGate

    make_old_engine(env.engine, exe=b"OLD")
    before = engine_files(env.engine)
    gate = WorkerGate()
    _hold_a_file_open_in_the_new_folder(env)  # engine.new cannot be renamed into place
    result = switch(env, sw, "cpu", reservation=WindowReservation(gate))
    assert not result.ok
    assert engine_files(env.engine) == before and engine_problem(env.engine, "gpu") is None  # the old engine is in its place
    assert not gate.paused and gate.claim(lambda: "waiting link") == "waiting link"  # so the worker may go on
    assert sw.events == []  # the setting was never written


def test_the_rollback_restores_the_old_engine_before_it_deletes_the_parked_copy(env):
    """Finding 4: the failed engine was deleted before the old one was confirmed back; a blocked restore then left neither."""
    make_old_engine(env.engine, exe=b"OLD")

    def behave(call, n):
        if n == 2:  # the new engine fails in its final place, and the old one (parked) is held by another program
            env.handles.append(open(env.home / "engine.old" / "python" / "python.exe", "rb"))
            return Result(30, "", "")
        return Result(0, "", "")

    env.run.behave = behave
    assert go(env) == SetupResult(False, IN_USE)
    assert (env.home / "engine.new" / "python" / "python.exe").read_bytes() == b"NEW"  # the parked failed engine is not deleted
    assert (env.home / "engine.old" / "python" / "python.exe").read_bytes() == b"OLD"


# ---- fix round 2: the marker is a plain file; a version 2 manifest alone proves nothing --------------------------------------

def make_linked_marker(folder: Path, target: Path, kind: str) -> None:
    """Make ``folder``'s marker a link to ``target`` (a file, or for the junction a folder), the way ``kind`` says."""
    marker = folder / OWNED_MARKER
    if kind == "hard link":
        os.link(target, marker)
    elif kind == "junction":
        link_to(marker, target)
    else:
        try:
            os.symlink(target, marker)
        except OSError:
            pytest.skip("a file link needs a privilege this account lacks")


@pytest.mark.parametrize("kind", ["hard link", "symbolic link", "junction"])
def test_a_linked_marker_does_not_authorize_cleanup_and_its_target_keeps_its_bytes(env, kind):
    """Review 2, finding 1: a marker that is a link is not the tool's marker, and nothing is rewritten through it."""
    target = env.tmp / ("outside-folder" if kind == "junction" else "outside.txt")
    if kind == "junction":
        target.mkdir()
        (target / "x.txt").write_bytes(b"precious")
    else:
        target.write_bytes(b"precious")
    leftover = env.home / "engine.new"
    leftover.mkdir()
    (leftover / "keep.dat").write_bytes(b"mine")
    make_linked_marker(leftover, target, kind)
    result = go(env)
    assert not result.ok and "was not made by this tool" in result.message
    assert (leftover / "keep.dat").read_bytes() == b"mine" and env.fetch.calls == []  # not emptied, not removed
    assert (target / "x.txt").read_bytes() == b"precious" if kind == "junction" else target.read_bytes() == b"precious"


@pytest.mark.parametrize("kind", ["hard link", "symbolic link"])
def test_a_legacy_engine_with_a_linked_marker_is_not_marked_again_or_moved(env, sw, kind):
    make_old_engine(env.engine)
    target = env.tmp / "outside.txt"
    target.write_bytes(b"precious")
    make_linked_marker(env.engine, target, kind)
    before = tree(env.engine)
    result = switch(env, sw, "cpu")
    assert not result.ok
    assert target.read_bytes() == b"precious"  # nothing was written through the marker
    assert tree(env.engine) == before and not (env.home / "engine.old").exists()  # and nothing moved


def test_an_existing_marker_is_never_rewritten_and_a_missing_one_is_made_without_replacing(env, sw):
    make_old_engine(env.engine, exe=b"OLD")
    (env.engine / OWNED_MARKER).write_bytes(b"mine, not the tool's words\n")
    seen = {}

    def write(home, device):
        seen["parked"] = (env.home / "engine.old" / OWNED_MARKER).read_bytes()

    assert switch(env, sw, "cpu", write_setting=write).ok
    assert seen["parked"] == b"mine, not the tool's words\n"  # the swap marked an engine that was marked: it left it alone
    folder = env.tmp / "unmarked"
    folder.mkdir()
    engine_setup._write_marker(folder)
    made = (folder / OWNED_MARKER).read_bytes()
    assert made.startswith(b"Made by the study-transcriber engine setup")
    (folder / OWNED_MARKER).write_bytes(b"changed")
    engine_setup._write_marker(folder)
    assert (folder / OWNED_MARKER).read_bytes() == b"changed"  # an existing one is not rewritten


def test_a_marker_the_system_says_is_a_link_is_not_a_marker_whatever_this_account_can_make(env, monkeypatch):
    """(The file link above needs a privilege some accounts lack; this is the same check with the system's answer replaced.)"""
    leftover = mark(env.home / "engine.new")
    (leftover / "keep.dat").write_bytes(b"mine")
    real = os.lstat

    def lstat(path, *args, **kwargs):
        info = real(path, *args, **kwargs)
        if Path(path).name == OWNED_MARKER:
            return os.stat_result((stat.S_IFLNK | 0o777, *tuple(info)[1:]))  # "a symbolic link"
        return info

    monkeypatch.setattr(engine_setup.os, "lstat", lstat)
    assert not engine_setup._owned(leftover) and not engine_setup._marker_ok(leftover)
    result = go(env)
    assert not result.ok and "was not made by this tool" in result.message and (leftover / "keep.dat").read_bytes() == b"mine"
    with pytest.raises(OSError):
        engine_setup._write_marker(leftover)  # and it is not written through either


def test_a_marker_that_is_not_a_plain_file_is_not_a_marker(env):
    folder = env.tmp / "f"
    folder.mkdir()
    assert not engine_setup._owned(folder)
    (folder / OWNED_MARKER).mkdir()  # a folder with the marker's name
    assert not engine_setup._owned(folder)
    (folder / OWNED_MARKER).rmdir()
    (folder / OWNED_MARKER).write_bytes(b"x")
    assert engine_setup._owned(folder)


def test_a_copied_version_2_manifest_in_an_unmarked_folder_is_refused_and_nothing_moves(env, sw):
    """Review 2, finding 2: a version 2 engine.json is only a file anyone can copy. Without the marker the folder is not ours."""
    make_engine_for(env.engine, "gpu")
    (env.engine / "their.dat").write_bytes(b"theirs")
    before = tree(env.engine)
    assert OWNED_MARKER not in before
    for result in (go(env), switch(env, sw, "cpu"), go(env, device="cpu")):
        assert not result.ok and "is not a speech engine this tool set up" in result.message
    assert tree(env.engine) == before  # not marked, not moved, nothing deleted
    assert not (env.home / "engine.old").exists() and not (env.home / "engine.new").exists()
    assert env.fetch.calls == [] and env.run.calls == []


def test_a_version_2_engine_with_the_tools_marker_is_ours(env, sw):
    make_engine_for(env.engine, "cpu", marker=True)
    assert switch(env, sw, "gpu").ok


@pytest.mark.parametrize("damage", ["file missing", "manifest not a plain file"])
def test_the_unmarked_exception_is_only_a_complete_legacy_install_with_a_plain_manifest(env, damage):
    make_old_engine(env.engine)
    assert go(env, device="gpu") == SetupResult(True, DONE)  # (the complete legacy one is replaced: Ariel's install switches)
    shutil_rmtree(env.engine)
    make_old_engine(env.engine)
    if damage == "file missing":
        (env.engine / "model" / "model.bin").unlink()
    else:
        manifest = env.engine / "engine.json"
        copy = env.tmp / "elsewhere.json"
        copy.write_bytes(manifest.read_bytes())
        manifest.unlink()
        try:
            os.symlink(copy, manifest)
        except OSError:
            pytest.skip("a file link needs a privilege this account lacks")
    before = tree(env.engine)
    result = go(env)
    assert not result.ok and "is not a speech engine this tool set up" in result.message
    assert tree(env.engine) == before


def test_an_undo_restores_the_old_engine_before_it_deletes_the_parked_new_one(env, sw):
    make_old_engine(env.engine, exe=b"OLD")

    def write_that_fails_with_the_old_engine_held(home, device):
        env.handles.append(open(env.home / "engine.old" / "python" / "python.exe", "rb"))  # the restore will be blocked
        raise OSError("disk")

    result = switch(env, sw, "cpu", write_setting=write_that_fails_with_the_old_engine_held)
    assert result.message.startswith(IN_USE)
    assert (env.home / "engine.new" / "python" / "python.exe").read_bytes() == b"NEW"  # parked, not deleted
    assert (env.home / "engine.old" / "python" / "python.exe").read_bytes() == b"OLD" and not env.engine.exists()
    for handle in env.handles:
        handle.close()
    env.handles.clear()


def test_a_blocked_rollback_after_a_failed_settings_write_keeps_the_worker_paused(env, sw):
    from transcript_shelf.gate import WindowReservation, WorkerGate

    make_old_engine(env.engine, exe=b"OLD")
    gate = WorkerGate()

    def write_that_fails_with_a_file_held(home, device):
        env.handles.append(open(env.engine / "python" / "python.exe", "rb"))  # the new engine cannot be moved aside
        raise OSError("disk")

    result = switch(env, sw, "cpu", reservation=WindowReservation(gate), write_setting=write_that_fails_with_a_file_held)
    assert not result.ok and result.message.startswith(IN_USE)
    assert "close Transcript Shelf and open it again" in result.message
    assert gate.paused  # the worker still holds back its waiting links: the engine is not the one the setting names
    assert gate.claim(lambda: "waiting link") is None
    assert (env.home / "engine.old" / "python" / "python.exe").read_bytes() == b"OLD"  # kept for the next start's choice
    assert engine_setup.interrupted_switch(env.engine, "gpu") == "cpu"
    for handle in env.handles:
        handle.close()
    env.handles.clear()


def test_a_start_with_the_engine_missing_and_its_backup_whole_puts_the_backup_back(env, sw):
    make_old_engine(mark(env.home / "engine.old"), exe=b"OLD")
    result = engine_setup.restore_missing_engine(env.home, env.engine, sw.reservation, sleep=env.sleeps.append)
    assert result == SetupResult(True, "The speech engine was put back.")
    assert (env.engine / "python" / "python.exe").read_bytes() == b"OLD" and not (env.home / "engine.old").exists()
    assert sw.events == ["take", "give_back"]
    # nothing to do when the engine is there, or when the backup is not whole or not ours
    assert engine_setup.restore_missing_engine(env.home, env.engine, sw.reservation) is None
    shutil_rmtree(env.engine)
    broken = make_old_engine(mark(env.home / "engine.old"), exe=b"OLD")
    (broken / "model" / "model.bin").unlink()
    assert engine_setup.restore_missing_engine(env.home, env.engine, sw.reservation) is None and not env.engine.exists()


def shutil_rmtree(folder: Path) -> None:
    import shutil

    shutil.rmtree(folder)


# ---- finding 19: a manifest that names nothing is not an engine -----------------------------------------------------------

@pytest.mark.parametrize("device", ["gpu", "cpu"])
def test_a_manifest_with_no_files_passes_for_no_device(env, device):
    make_engine_for(env.engine, device)
    manifest = json.loads((env.engine / "engine.json").read_text(encoding="utf-8"))
    cublas = [e for e in manifest["files"] if e["path"].startswith("libs/")]
    write_manifest_text(env.engine, setup_version=2, device=device, files=cublas)  # a valid device, nothing else
    assert engine_problem(env.engine, device) == INCOMPLETE and engine_setup.manifest_device(env.engine) is None


@pytest.mark.parametrize("missing", ["python/python.exe", "model/model.bin"])
def test_a_manifest_without_the_executable_or_the_model_is_not_an_engine(env, missing):
    make_engine_for(env.engine, "cpu")
    manifest = json.loads((env.engine / "engine.json").read_text(encoding="utf-8"))
    manifest["files"] = [e for e in manifest["files"] if e["path"] != missing]
    write_manifest_text(env.engine, **manifest)
    assert engine_problem(env.engine, "cpu") == INCOMPLETE


@pytest.mark.parametrize("path", ["model/config.json\x00", "model/\x01x", "model/con\nfig.json", "", None, 5, ["a"]])
def test_a_listed_path_that_cannot_be_a_path_is_a_malformed_manifest_not_a_crash(env, path):
    make_engine_for(env.engine, "cpu")
    manifest = json.loads((env.engine / "engine.json").read_text(encoding="utf-8"))
    manifest["files"].append({"path": path, "size": 3})
    write_manifest_text(env.engine, **manifest)
    assert engine_problem(env.engine, "cpu") == INCOMPLETE
    assert engine_problem(env.engine, "gpu") == INCOMPLETE
    assert engine_setup.manifest_device(env.engine) is None and engine_setup.interrupted_switch(env.engine, "gpu") is None


def test_an_entry_that_is_malformed_stops_the_device_being_read_from_the_manifest(env):
    make_engine_for(env.engine, "cpu")
    manifest = json.loads((env.engine / "engine.json").read_text(encoding="utf-8"))
    manifest["files"].append({"path": "model/x.bin", "size": "3"})
    write_manifest_text(env.engine, **manifest)
    assert engine_setup.manifest_device(env.engine) is None


# ---- finding 21: an engine path with no name -------------------------------------------------------------------------------

@pytest.mark.parametrize("root", ["C:\\", "C:/", "\\", "C:"])
def test_an_engine_path_with_no_folder_name_is_refused_before_anything_is_reserved(env, sw, root):
    nameless = Path(root)
    assert nameless.name == ""
    result = switch(env, sw, "cpu", engine=nameless)
    assert not result.ok and result.message == ("The speech engine folder needs a name of its own; ENGINE_PATH cannot be a "
                                                "drive or an empty path.")
    assert sw.events == []  # the reservation was never taken, so the worker was never paused
    assert engine_setup.interrupted_switch(nameless, "gpu") is None  # and the start-up check does not raise
    assert not go(env, engine=nameless).ok and env.reserve.events == []
    assert not engine_setup.keep_switched_device(env.home, nameless, sw.reservation).ok
    assert not engine_setup.undo_switch(env.home, nameless, sw.reservation).ok
    assert sw.events == []


def test_an_engine_path_error_in_switch_never_leaves_the_gate_paused(env):
    from transcript_shelf.gate import WindowReservation, WorkerGate

    gate = WorkerGate()
    result = engine_setup.switch_device(env.home, Path("C:/"), "cpu", WindowReservation(gate), env.steps.append)
    assert not result.ok and not gate.paused
