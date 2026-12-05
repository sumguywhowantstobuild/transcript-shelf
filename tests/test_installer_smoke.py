"""Task 19b: the installer installed, upgraded and uninstalled on a clean runner. The script itself installs and deletes,
so here it only ever runs refused (no runner in its environment) or in ``-SelfTest`` (made-up folders under the temp
folder, nothing installed). The real run is CI's installer job; these tests also read how that job and the build call it."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from transcript_shelf import credential, engine_setup, settings, uninstall

ROOT = Path(__file__).resolve().parent.parent
PACKAGING = ROOT / "packaging"
SMOKE = PACKAGING / "installer_smoke.ps1"
BUILD_PS1 = PACKAGING / "build.ps1"
CI = ROOT / ".github" / "workflows" / "ci.yml"
BUILD_WORKFLOW = ROOT / ".github" / "workflows" / "build-installer.yml"
POWERSHELL = shutil.which("powershell.exe") or shutil.which("pwsh")

needs_powershell = pytest.mark.skipif(POWERSHELL is None, reason="PowerShell runs the script")


def without_runner(environ) -> dict[str, str]:
    """This process's environment minus everything that marks a GitHub-hosted runner (the tests themselves run on one).
    PSModulePath goes too: started from PowerShell 7 (CI's shell), Windows PowerShell 5.1 inherits 7's module path and
    then cannot load its own modules (``Get-FileHash`` not recognized, seen on CI 2026-12-01); without it, 5.1 uses its
    defaults."""
    return {name: value for name, value in environ.items()
            if name.upper() not in ("GITHUB_ACTIONS", "RUNNER_ENVIRONMENT", "CI", "PSMODULEPATH")}


def run_smoke(*args: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(SMOKE),
                           *args], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120, env=env)


def installer_job(ci: str) -> str:
    """The text of CI's installer job, up to the next job."""
    start = ci.index("\n  installer:\n")
    following = re.search(r"\n  [a-z][a-z0-9_-]*:\n", ci[start + 1:])
    return ci[start:start + 1 + following.start()] if following else ci[start:]


@needs_powershell
def test_the_installer_smoke_check_refuses_off_a_github_hosted_runner(tmp_path):
    never_run = tmp_path / "MU-not-an-installer.exe"
    never_run.write_text("if this ran, the guard failed")
    for extra in ({}, {"GITHUB_ACTIONS": "true"}, {"RUNNER_ENVIRONMENT": "github-hosted"},
                  {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "self-hosted"}):
        env = without_runner(os.environ) | extra
        ran = run_smoke("-Installer", str(never_run), "-Upgrade", str(never_run), "-SmokeRoot", str(tmp_path), env=env)
        assert ran.returncode == 3, (extra, ran.stdout, ran.stderr)
        assert "GitHub-hosted" in ran.stdout + ran.stderr
        assert "PASS" not in ran.stdout and "Installing" not in ran.stdout


@needs_powershell
def test_the_installer_smoke_check_proves_its_own_comparisons():
    env = without_runner(os.environ)
    ran = run_smoke("-SelfTest", env=env)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    lines = [line for line in ran.stdout.splitlines() if line.startswith(("PASS", "FAIL"))]
    assert len(lines) >= 8 and all(line.startswith("PASS") for line in lines), ran.stdout
    for proved in ("same files", "a changed file", "a missing file", "an added file", "the PATH entry counted",
                   "the wait gives up at its limit", "a listing that says NONE is no stored key",
                   "a listing with the entry is a stored key", "a target never stored is no stored key"):
        assert any(proved in line for line in lines), (proved, ran.stdout)


def test_the_script_runs_every_stage_and_waits_for_the_uninstall_with_a_limit():
    script = SMOKE.read_text(encoding="utf-8")
    for flag in ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-"):
        assert flag in script
    assert "GITHUB_ACTIONS" in script and "RUNNER_ENVIRONMENT" in script and "exit 3" in script
    assert "transcript-shelf/inbox-key" in script  # the key is planted and must be gone after
    assert "_internal" in script  # the stray file an upgrade must clear
    assert re.search(r"UninstallSeconds\s*=\s*300", script)  # a box nobody sees fails at this limit, not at the job's
    assert "MU-" in script
    # `check` refuses a full path: the note goes in as <platform>/<name>.md inside --root (the first CI run's failure).
    check = [line for line in script.splitlines() if "'tshelf.exe') check" in line]
    assert len(check) == 1 and "check --root $rootFull $relative" in check[0] and "FullName" not in check[0]
    assert ".Replace('\\', '/')" in script


def test_the_script_refuses_to_start_when_the_key_target_is_taken_or_cannot_be_read():
    """Review finding 2: the made-up key is stored under the real target and deleted by the uninstall, so a key already there
    would be lost. Before any installer starts or any key is written, the listing must plainly say nothing is stored (the
    states of ``Get-KeyState`` are proved by ``-SelfTest``: present, absent, and empty or odd listings as unreadable)."""
    script = SMOKE.read_text(encoding="utf-8")
    guard = script.index("$keyState = Get-KeyState $listing $KeyTarget")
    assert guard < script.index("Invoke-Setup $Installer $Version") and guard < script.index("/generic:")
    after = script[guard:guard + 600]
    assert "-ne 'absent'" in after and "exit 3" in after and "Nothing was done" in after
    assert "$LASTEXITCODE -ne 0) { $listing = '' }" in script  # a failed listing is an unreadable one


def test_the_script_follows_the_clean_up_to_the_windowed_program():
    """End-of-plan review (2026-12-02): the uninstaller's clean-up is ``TranscriptShelf.exe --cleanup``, started in view. The
    script waits on that program, plants a run folder named as the clean-up deletes them (a plain stray name would now stay
    and fail "the working folder is gone"), and proves the windowed program's route on the real bundle by giving it a word
    after the flag, which it refuses with exit 1 before touching anything."""
    from transcript_shelf.cleanup import is_run_folder_name

    script = SMOKE.read_text(encoding="utf-8")
    assert "runhidden" not in script  # no hidden start any more, and no comment saying a box is hidden by it
    processes = next(line for line in script.splitlines() if "ProcessName -eq" in line)
    assert "'TranscriptShelf'" in processes and "'tshelf'" in processes
    planted = re.findall(r"runs\\([^\\'\s]+)", script)
    assert planted and all(is_run_folder_name(name) for name in planted), planted
    refusal = [line for line in script.splitlines() if "'--cleanup'" in line]
    assert len(refusal) == 1 and "TranscriptShelf.exe" in refusal[0] and "MU-" in refusal[0]
    assert "ExitCode -eq 1" in script


def test_the_names_the_script_checks_are_the_apps_own():
    """A name copied wrong would fail CI or quiet a diagnostic, never pass: still, tie each to its one source."""
    script = SMOKE.read_text(encoding="utf-8")
    iss = (PACKAGING / "installer.iss").read_text(encoding="utf-8")
    app_id = re.search(r"\$AppId = '(\{[0-9A-F-]+\})_is1'", script).group(1)
    assert re.search(r"(?m)^AppId=\{" + re.escape(app_id) + r"\s*$", iss)  # Inno writes the key as <AppId>_is1
    assert re.search(r'(?m)^Name: "\{autoprograms\}\\Transcript Shelf";', iss) and "'Transcript Shelf.lnk'" in script
    assert f"$KeyTarget = '{credential.PRODUCTION_TARGET}'" in script
    assert f"\\{engine_setup.OWNED_MARKER}" in script and f"engine\\{engine_setup.MANIFEST}" in script
    assert f"'{uninstall.REPORT_NAME}'" in script
    assert "'Programs\\Transcript Shelf'" in script and "'transcript-shelf'" in script
    assert settings.home_dir({"LOCALAPPDATA": r"C:\MU"}) == Path(r"C:\MU") / "transcript-shelf"


def test_the_build_can_compile_the_next_version_from_the_same_bundle():
    build = BUILD_PS1.read_text(encoding="utf-8")
    assert re.search(r"\[switch\]\$NextVersion", build)
    assert "installer-next" in build
    # The next version comes from the same ISCC call (one list of defines), only the version and folder differ.
    assert len(re.findall(r"(?m)^\s*Run \$Iscc\b", build)) == 1
    assert len(re.findall(r"(?m)^[^#\n]*Compile-Installer \$", build)) == 2  # this version and the next


def test_ci_runs_the_installer_smoke_check_on_this_build_and_the_next():
    # CI's installer job calls the reusable build (the release calls it too), so the steps are read there.
    job = BUILD_WORKFLOW.read_text(encoding="utf-8")
    assert "-NextVersion" in job
    smoke = [line for line in job.splitlines() if "installer_smoke.ps1" in line]
    assert len(smoke) == 1
    assert "-Installer" in smoke[0] and "-Upgrade" in smoke[0] and "installer-next" in smoke[0]
    assert "-SmokeRoot" in smoke[0]
    # Before the upload: an installer that fails install, upgrade or uninstall is never kept as the artifact.
    assert job.index("installer_smoke.ps1") < job.index("upload-artifact")


def test_the_installer_job_can_be_started_by_hand():
    ci = CI.read_text(encoding="utf-8")
    on = re.search(r"(?ms)^on:\n(.*?)^\S", ci).group(1)
    assert re.search(r"(?m)^  workflow_dispatch:", on)
    condition = re.search(r"(?m)^    if: (.+)$", installer_job(ci)).group(1)
    assert "github.event_name == 'workflow_dispatch'" in condition
