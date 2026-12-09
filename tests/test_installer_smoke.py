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
    # The step back is a switch of the same script, so it is refused off a runner the same way (nothing is installed).
    ran = run_smoke("-Installer", str(never_run), "-Upgrade", str(never_run), "-SmokeRoot", str(tmp_path), "-StepBack",
                    env=without_runner(os.environ))
    assert ran.returncode == 3, (ran.stdout, ran.stderr)
    assert "GitHub-hosted" in ran.stdout + ran.stderr and "Installing" not in ran.stdout


@needs_powershell
def test_the_installer_smoke_check_proves_its_own_comparisons():
    env = without_runner(os.environ)
    ran = run_smoke("-SelfTest", env=env)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    lines = [line for line in ran.stdout.splitlines() if line.startswith(("PASS", "FAIL"))]
    assert len(lines) >= 8 and all(line.startswith("PASS") for line in lines), ran.stdout
    for proved in ("same files", "a changed file", "a missing file", "an added file", "the PATH entry counted",
                   "the wait gives up at its limit", "a listing that says NONE is no stored key",
                   "a listing with the entry is a stored key", "a target never stored is no stored key",
                   "a lower version is older", "a higher version is not older", "the same version is not older",
                   "versions are compared as numbers", "a file kept is the same file", "a changed file is not kept",
                   "a missing file is not kept", "a file in neither folder is not kept"):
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
    smoke = [line for line in job.splitlines() if "installer_smoke.ps1" in line and not line.lstrip().startswith("#")]
    # Two runs of the one script: this build and the next, and (Task 10a) the last published release and the candidate.
    assert len(smoke) == 2
    assert "-Installer" in smoke[0] and "-Upgrade" in smoke[0] and "installer-next" in smoke[0]
    assert "-SmokeRoot" in smoke[0]
    # The step back is on only when the caller asked for it (the input's text, read as an environment variable, is 'true').
    assert "-StepBack:($env:STEP_BACK -eq 'true')" in smoke[0]
    assert "-StepBack" in smoke[1] and "STEP_BACK" not in smoke[1]  # the published release's run always steps back
    # Before the upload: an installer that fails install, upgrade or uninstall is never kept as the artifact.
    assert job.rindex("installer_smoke.ps1 -Installer") < job.index("upload-artifact")


def test_the_installer_job_can_be_started_by_hand():
    ci = CI.read_text(encoding="utf-8")
    on = re.search(r"(?ms)^on:\n(.*?)^\S", ci).group(1)
    assert re.search(r"(?m)^  workflow_dispatch:", on)
    condition = re.search(r"(?m)^    if: (.+)$", installer_job(ci)).group(1)
    assert "github.event_name == 'workflow_dispatch'" in condition


# ---- release plan Task 4: upgrades and a step back --------------------------------------------------------------------------

def live_run(script: str) -> str:
    """The script's real run: from the first install to the end (the self-test and the guards come before it)."""
    return script[script.index("    Invoke-Setup $Installer $Version"):]


def the_step_back_block(run: str) -> str:
    """The text of ``if ($StepBack) { ... }`` in the real run, up to its closing brace at the same indent."""
    start = run.index("    if ($StepBack) {")
    end = run.index("\n    }\n", start)
    return run[start:end]


def test_the_upgrade_keeps_settings_line_and_key():
    """``upgrade_keeps_settings_line_and_key``: after the second installer goes over the first, the made-up settings, line and
    key are checked by name (the whole working folder is compared too), and the program is the new one. The same checks run
    after the step back, from one function, so the two cannot drift apart."""
    script = SMOKE.read_text(encoding="utf-8")
    kept = script[script.index("function Test-StateKept"):script.index("function Test-ProgramChecksNote")]
    for needle in ("'settings.env'", "'line.db'", "Test-FileKept", "Test-Key", "Compare-Trees $plantedBefore", "Compare-Trees $notesBefore"):
        assert needle in kept, needle
    run = live_run(script)
    upgrade = run.index("Invoke-Setup $Upgrade $NextVersion")
    assert upgrade < run.index("Test-Installed $NextVersion") < run.index("Test-StateKept 'the upgrade'") < run.index("Invoke-Uninstall")
    assert run.index("New-MadeUpState $Transcripts") < run.index("$plantedBefore = Get-TreeHashes $Work") < upgrade
    assert "MU-not-a-real-key" in script  # the key is the made-up one, stored under the test target by New-MadeUpState


def test_an_older_version_over_a_newer_one_keeps_everything():
    """``an_older_version_over_a_newer_one_keeps_everything``: Inno Setup does not refuse an older installer over a newer
    install (its documentation, "Uninstall Code" topic, says a user may install an older version over a newer one, and
    ``installer.iss`` has no version check and copies with ``ignoreversion``), so the way back is the first installer run in
    place over the second. The check runs only with ``-StepBack``, after the upgrade and before the uninstall."""
    script = SMOKE.read_text(encoding="utf-8")
    assert re.search(r"\[switch\]\$StepBack", script)
    run = live_run(script)
    block = the_step_back_block(run)
    assert run.index("Test-StateKept 'the upgrade'") < run.index(block) < run.index("Invoke-Uninstall")
    # The older installer goes over the newer one, and the entry, PATH entry, shortcut and licences are those of the older one.
    assert re.search(r"Invoke-Setup \$Installer \$\S+", block) and "Test-Installed $Version" in block
    assert "Test-StateKept 'the step back'" in block and "Test-ProgramChecksNote" in block
    # A file only a newer build would leave in the program's library folder is cleared by the older installer too.
    assert "MU-stale-from-the-newer-build" in block and "Test-Path -LiteralPath $newerStray" in block
    # The routine run is the same as before: the first install is outside the block, and only one install of each file is outside it.
    assert run.count("Invoke-Setup $Installer $Version") == 1 and "Invoke-Setup $Installer" not in run.replace(block, "").replace("Invoke-Setup $Installer $Version", "")
    # In place, never by backup and restore: nothing in the run copies the working folder back.
    assert not re.search(r"Copy-Item|Move-Item|Restore", run)


def test_settings_line_and_test_key_survive_the_upgrade_and_the_step_back():
    """Task 10a. The run on the published release is the same script, from the same step back, so what it plants and checks is
    what the routine run plants and checks: made-up settings (naming a made-up transcripts folder), a line and the ``MU-`` key
    under the real target are planted on the published install, kept by name and as a whole after the upgrade to the
    candidate, and kept again after the step back to the published release. The workflow step reaches all of it with
    ``-StepBack`` always on and no switch that leaves the planting or a check out; ``-RunName`` only labels the log.

    This reads the script's and the workflow's text: nothing in the ``tests`` job runs the survival itself. The real proof is
    the installer job's second run on ``windows-2025`` (the published release, upgraded and stepped back, every
    ``Test-StateKept`` line PASS)."""
    script = SMOKE.read_text(encoding="utf-8")
    run = live_run(script)
    # Planted on the first install, before the upgrade; checked by the one function after the upgrade and after the step back.
    assert run.index("New-MadeUpState $Transcripts") < run.index("Invoke-Setup $Upgrade $NextVersion")
    assert run.count("Test-StateKept '") == 2 and "Test-StateKept 'the upgrade'" in run and "Test-StateKept 'the step back'" in run
    planted = script[script.index("function New-MadeUpState"):script.index("function Test-Key ")]
    for needle in ("settings.env", "TRANSCRIPTS_PATH=$Transcripts", "line.db", "/generic:$KeyTarget", "MU-not-a-real-key"):
        assert needle in planted, needle
    kept = script[script.index("function Test-StateKept"):script.index("function Test-ProgramChecksNote")]
    assert "'settings.env', 'line.db'" in kept and "Test-Key" in kept and "$notesBefore" in kept
    # The workflow's second run is that script with the step back on, never behind a condition on the caller's input.
    job = BUILD_WORKFLOW.read_text(encoding="utf-8")
    second = [line for line in job.splitlines() if "installer_smoke.ps1 -Installer $env:PREVIOUS" in line]
    assert len(second) == 1 and second[0].count("-StepBack") == 1 and "-StepBack:" not in second[0] and "-RunName '" in second[0]
    # The label never changes what is planted or checked: its only uses are headings, the step names and the log file's name.
    uses = [line.strip() for line in script.splitlines() if "$RunName" in line]
    assert len(uses) == 2 and "Test-" not in " ".join(uses) and "Report" not in uses[0], uses
    assert "[ValidatePattern(" in script and "[string]$RunName" in script  # one plain, short shape of words; anything else is refused


@needs_powershell
def test_the_run_name_is_one_short_plain_label_and_is_refused_otherwise(tmp_path):
    never_run = tmp_path / "MU-not-an-installer.exe"
    never_run.write_text("if this ran, the guard failed")
    base = ["-Installer", str(never_run), "-Upgrade", str(never_run), "-SmokeRoot", str(tmp_path)]
    env = without_runner(os.environ)
    # A plain label gets as far as the runner refusal (exit 3, nothing installed); each odd one is refused before that.
    ran = run_smoke(*base, "-RunName", "upgrading from the published release", env=env)
    assert ran.returncode == 3 and "GitHub-hosted" in ran.stdout + ran.stderr and "Installing" not in ran.stdout
    for odd in ("a; b", "x" * 61, "$(MU-x)", "a\nb", "a'b", 'a"b'):
        ran = run_smoke(*base, "-RunName", odd, env=env)
        assert ran.returncode not in (0, 3), (odd, ran.returncode, ran.stdout, ran.stderr)
        assert "Installing" not in ran.stdout, odd


def test_the_script_refuses_two_installers_that_are_not_an_older_and_a_newer():
    """A step back needs the first installer to be the lower version, compared as numbers; the refusal comes before anything
    is installed (``-SelfTest`` proves the comparison, including 0.2.10 against 0.2.9)."""
    script = SMOKE.read_text(encoding="utf-8")
    refusal = script.index("Test-IsOlder $Version $NextVersion")
    assert refusal < script.index("Invoke-Setup $Installer $Version")
    after = script[refusal:refusal + 400]
    assert "exit 2" in after and "Refused" in after
    assert "function Test-IsOlder" in script and "[version]" in script


def upkeep_going_back() -> str:
    guide = (ROOT / "docs" / "UPKEEP.md").read_text(encoding="utf-8")
    start = guide.index("\n## Going back\n")
    following = re.search(r"\n## ", guide[start + 1:])
    return guide[start:start + 1 + following.start()] if following else guide[start:]


def test_upkeep_describes_the_way_back_that_passed():
    """``upkeep_describes_the_way_back_that_passed``: the guide's way back is the one the script checks (the older installer run
    over the newer install), says plainly that uninstalling first is no way back, and names no restore of a copy as the way back
    (the script does not check one). A plain copy of the working folder is a safety step, so it is allowed, and pinned: it is
    its own step after Quit (a copy taken while the app writes its line can be broken) and before the download. Putting the
    copy back is named only for the case the step back did not work, after the newer installer is run again. The release to
    pick is the newest release older than the one you have (a pre-release counts), not withdrawn (its notes carry a line
    starting with the word Withdrawn), with its SHA-256 checked before it is run. The last paragraph names the check's two runs:
    the same code one patch up, and the newest published release with its step back."""
    section = upkeep_going_back().lower()
    script = SMOKE.read_text(encoding="utf-8")
    assert "-StepBack" in script and "the step back" in script  # the way the guide describes is the mode the script has
    assert "older installer" in section and "over" in section and "in place" in section
    assert "uninstall" in section and "working folder" in section and "key" in section  # why uninstalling is not the way back
    assert "keeps your settings, line, key" in section.replace("\n", " ")
    section = re.sub(r"\s+", " ", section)  # the guide's lines are wrapped

    def restore_ways(text: str) -> list[str]:
        """Each sentence that puts a copy back as the way back: the word itself, or the copy put back by other words, in a
        sentence that does not first run the newer installer again (that one undoes a step back that did not work)."""
        sentences = re.split(r"(?<=[.:])\s+", text)
        return [s for s in sentences if re.search(r"restor|put (?:the|your) copy back|copy it back", s)
                and "newer installer again" not in s]

    assert restore_ways(section) == []
    assert "newer installer again" in section and re.search(r"put (?:the|your) copy back", section)  # how to use the copy
    # The check fires: a guide that says to uninstall, copy the folder and restore it describes a way the script does not run,
    # and so does one that puts the copy back by other words; the safety copy alone is not one, nor the undo after a failed
    # step back.
    assert restore_ways("uninstall, copy the working folder, install the older one, then restore the copy.") != []
    assert restore_ways("uninstall, install the older one, then copy it back.") != []
    assert restore_ways("copy the working folder somewhere safe, then run the older installer over the newer one.") == []
    assert restore_ways("if it does not open, run the newer installer again, then put the copy back.") == []
    # The safety copy is its own step, after Quit and before the step that downloads and runs the older installer.
    quit_at = section.index("1. quit")
    copy_at = section.index("copy the folder", quit_at)
    download_at = section.index("releases page", quit_at)
    assert quit_at < copy_at < download_at and re.search(r"2\. copy the folder", section)
    # The release step: the newest release older than yours (a pre-release counts, as in scripts/previous_release.py's
    # pick_previous), not withdrawn, its SHA-256 checked before it is run.
    step = re.search(r"3\. (.*?) 4\. ", section).group(1)
    assert "newest release older than the one you have (a pre-release counts)" in step
    assert "not a pre-release" not in step and "full release" not in step  # the old rule left no release to go back to
    assert "notes carry a line starting with the word withdrawn" in step  # is_withdrawn's mark, so it is never the pick
    assert "sha-256" in step and "release page" in step and step.index("sha-256") < step.index("run its installer")
    # The last paragraph names both runs (the old text said the check used only two builds of the same code).
    assert "two runs" in section and "same code" in section and "newest published release" in section
    assert "stepped back to" in section and "that check uses two builds" not in section
    # The guide's claim of what stays is the script's list (the settings, the line and the key are each checked by name).
    for name in ("settings.env", "line.db"):
        assert f"'{name}'" in script
    assert "Test-Key" in script
