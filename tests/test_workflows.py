"""Release plan Task 3: what the workflow files say. The release workflow decides what strangers download, so each rule that
protects it is read from the YAML itself (as the parser sees it, so a comment cannot satisfy a check) and each check counts
what it looked at. The guard's own behaviour is in test_release_guard.py; the first live run of these files is Task 15."""

import importlib.util
import json
import re
import sys
from functools import cache
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
CI = WORKFLOWS / "ci.yml"
BUILD = WORKFLOWS / "build-installer.yml"
RELEASE = WORKFLOWS / "release.yml"
GUARD_PATH = "scripts/release_guard.py"
REUSABLE = "./.github/workflows/build-installer.yml"


@cache
def guard():
    spec = importlib.util.spec_from_file_location("release_guard_for_workflows", ROOT / GUARD_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["release_guard_for_workflows"] = module
    spec.loader.exec_module(module)
    return module


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def triggers(workflow: dict) -> dict:
    """The ``on`` key (YAML 1.1 reads a bare ``on`` as the boolean True)."""
    return workflow["on"] if "on" in workflow else workflow[True]


def jobs_of(path: Path) -> dict:
    return load(path)["jobs"]


def steps_of(job: dict) -> list[dict]:
    return job["steps"]


def count_in(value, needle: str) -> int:
    """How often ``needle`` is in the parsed value (comments are gone by now)."""
    return json.dumps(value).count(needle)


def run_texts(job: dict) -> list[str]:
    return [step["run"] for step in job.get("steps", []) if "run" in step]


def needs(job: dict) -> set[str]:
    value = job.get("needs", [])
    return {value} if isinstance(value, str) else set(value)


def step_index(job: dict, fragment: str, field: str = "name") -> int:
    found = [i for i, step in enumerate(job["steps"]) if fragment in step.get(field, "")]
    assert len(found) == 1, (fragment, found)
    return found[0]


def all_workflows() -> list[Path]:
    found = sorted(WORKFLOWS.glob("*.yml"))
    assert {path.name for path in found} >= {"ci.yml", "build-installer.yml", "release.yml"}
    return found


# ---- the workflow starts by hand, on main, with the guard first -------------------------------------------------------------------

def test_the_release_workflow_starts_only_by_hand_and_authorize_comes_first():
    workflow = load(RELEASE)
    assert list(triggers(workflow)) == ["workflow_dispatch"]  # no push, tag, schedule or pull request can start a release
    inputs = triggers(workflow)["workflow_dispatch"]["inputs"]
    assert list(inputs) == ["tag"] and inputs["tag"]["required"] is True and inputs["tag"]["type"] == "string"
    jobs = workflow["jobs"]
    assert list(jobs) == ["authorize", "build", "inspect", "attest", "draft"]
    assert needs(jobs["authorize"]) == set()
    assert needs(jobs["build"]) == {"authorize"}
    assert needs(jobs["inspect"]) == {"authorize", "build"}
    assert needs(jobs["attest"]) == {"authorize", "build", "inspect"}
    assert needs(jobs["draft"]) == {"authorize", "build", "inspect", "attest"}
    assert [name for name, job in jobs.items() if "if" in job] == []  # no job can be skipped past the guard
    authorize = jobs["authorize"]
    checkouts = [step for step in steps_of(authorize) if step.get("uses", "").startswith("actions/checkout@")]
    assert len(checkouts) == 1
    # The workflow's own commit (main's, when started on main), with all history so the guard can tell what is on main.
    assert checkouts[0]["with"] == {"ref": "${{ github.sha }}", "fetch-depth": 0, "persist-credentials": False}
    (guard_step,) = [step for step in steps_of(authorize) if "authorize" in step.get("run", "")]
    assert guard_step["run"] == f"python {GUARD_PATH} authorize"
    assert guard_step["env"] == {"TAG": "${{ inputs.tag }}", "GITHUB_TOKEN": "${{ github.token }}"}
    assert guard_step["id"] == "guard" and "${{" not in guard_step["run"]
    # The tag's text is typed by a person: it reaches code only as an environment variable, and only the guard reads it.
    assert count_in(jobs, "inputs.tag") == 1
    assert count_in(workflow["concurrency"], "inputs.tag") == 1
    assert "github.event.inputs" not in RELEASE.read_text(encoding="utf-8")
    assert "github.ref_name" not in RELEASE.read_text(encoding="utf-8")


def test_later_jobs_get_the_peeled_sha_not_the_tag():
    jobs = jobs_of(RELEASE)
    outputs = jobs["authorize"]["outputs"]
    assert outputs == {"tag": "${{ steps.guard.outputs.tag }}", "source": "${{ steps.guard.outputs.source }}",
                       "version": "${{ steps.guard.outputs.version }}", "guard-sha256": "${{ steps.fingerprint.outputs.sha256 }}"}
    assert jobs["build"]["uses"] == REUSABLE
    # The commit, never the tag's name; and the release always runs the step back (a literal true, not an expression).
    assert jobs["build"]["with"] == {"source": "${{ needs.authorize.outputs.source }}", "step_back": True}
    # No later job fetches or names anything by the tag: no checkout, no ref, only the guard's own outputs.
    text = RELEASE.read_text(encoding="utf-8")
    assert "refs/tags" not in text and "git fetch" not in text and "git checkout" not in text
    later = {name: job for name, job in jobs.items() if name != "authorize"}
    assert len(later) == 4 and all(count_in(job, "inputs.tag") == 0 for job in later.values())
    # What each later job takes from the guard is a named output of the first job (never a re-reading of the input).
    used = set(re.findall(r"needs\.authorize\.outputs\.([a-z0-9-]+)", json.dumps(later)))
    assert used == {"source", "tag", "version", "guard-sha256"}, used
    # The first job's source output is the guard's: a full commit hash (the unit tests prove the guard peels the tag).
    for name in ("attest", "draft"):
        source_uses = re.findall(r"\$\{\{\s*([^}]*source[^}]*)\}\}", json.dumps(jobs[name]))
        assert source_uses and all(use.strip() == "needs.authorize.outputs.source" for use in source_uses), (name, source_uses)


# ---- permissions -------------------------------------------------------------------------------------------------------------------

def test_jobs_hold_only_their_own_permissions():
    workflow = load(RELEASE)
    jobs = workflow["jobs"]
    assert workflow["permissions"] == {}  # the top level grants nothing
    expected = {"authorize": {"contents": "read", "actions": "read"}, "build": {"contents": "read"}, "inspect": {},
                "attest": {"id-token": "write", "attestations": "write"}, "draft": {"contents": "write"}}
    assert {name: job["permissions"] for name, job in jobs.items()} == expected  # every job says its own, none is left to a default
    writers = {name for name, job in jobs.items() if "write" in json.dumps(job["permissions"])}
    assert writers == {"attest", "draft"}
    # The jobs that sign and publish have no checkout and no copy of the repository's code: they run the guard file the first
    # job kept, after checking its digest.
    for name in ("attest", "draft", "inspect"):
        job = jobs[name]
        assert not [s for s in steps_of(job) if s.get("uses", "").startswith("actions/checkout@")], name
        assert "uses" not in job and not [t for t in run_texts(job) if re.search(r"\bgit\b", t)], name
    # The same everywhere: no other workflow writes anything, and the two reusable pieces are read-only.
    assert load(CI)["permissions"] == {"contents": "read"} and load(BUILD)["permissions"] == {"contents": "read"}
    assert all("permissions" not in job or "write" not in json.dumps(job["permissions"]) for job in jobs_of(CI).values())
    assert all("write" not in json.dumps(job.get("permissions", {})) for job in jobs_of(BUILD).values())
    # The write token is handed to the draft job's own steps only (the draft step and its clean-up), as environment.
    draft = jobs["draft"]
    holders = [step["name"] for step in steps_of(draft) if "github.token" in json.dumps(step)]
    assert len(holders) == 2 and all("draft" in name.lower() for name in holders), holders
    assert count_in({n: j for n, j in jobs.items() if n != "draft"}, "github.token") == 1  # only the first job's read-only guard run
    assert "secrets." not in RELEASE.read_text(encoding="utf-8") and "secrets." not in BUILD.read_text(encoding="utf-8")


# Actions used in this repository whose token input defaults to the job's token (read from each action.yml at the pinned commit,
# 2026-12-05): they receive the job's token without a line in the workflow saying so. download-artifact's `github-token` has no
# default, and upload-artifact has no token input.
DEFAULT_TOKEN_ACTIONS = {"actions/checkout", "actions/setup-python", "actions/attest"}
TOKEN_INPUTS = {"token", "github-token"}


def test_no_action_step_in_attest_or_draft_receives_the_job_token_except_the_two_attestations():
    """The write token (``draft``) and the signing rights (``attest``) go only where the plan names them: in ``draft`` the two
    steps that run the guard with it; in ``attest`` the two ``actions/attest`` steps, which cannot sign without. Judged by
    input: an action whose token input defaults to the job's token receives it whether or not the text ``github.token`` is in
    the workflow, and a token input set on any other step is refused too."""
    def receivers(job: dict, allowed_ids: set[str]) -> list[str]:
        """The action steps of the job that receive the token and are not one of the named attestation steps."""
        found = []
        for step in steps_of(job):
            if "uses" not in step:
                continue
            action = step["uses"].split("@")[0]
            named = action == "actions/attest" and step.get("id") in allowed_ids
            if (action in DEFAULT_TOKEN_ACTIONS and not named) or TOKEN_INPUTS & set(step.get("with", {})):
                found.append(f"{step.get('name', step['uses'])} ({action})")
        return found

    jobs = jobs_of(RELEASE)
    assert receivers(jobs["draft"], set()) == []
    assert receivers(jobs["attest"], {"provenance", "binding"}) == []
    counted = sum(1 for name in ("draft", "attest") for step in steps_of(jobs[name]) if "uses" in step)
    assert counted == 6  # draft: two downloads; attest: two downloads and the two attestations
    # The check fires: the setup-python step the first version had, an explicit token input, and an attestation step that is not
    # one of the two named all come back as receivers.
    pinned = "@" + "0" * 40
    with_python = {"steps": [{"name": "Python", "uses": "actions/setup-python" + pinned}]}
    assert receivers(with_python, set()) == ["Python (actions/setup-python)"]
    explicit = {"steps": [{"name": "Fetch", "uses": "actions/download-artifact" + pinned, "with": {"github-token": "${{ github.token }}"}}]}
    assert receivers(explicit, set()) == ["Fetch (actions/download-artifact)"]
    third = {"steps": [{"name": "Extra", "id": "third", "uses": "actions/attest" + pinned}]}
    assert receivers(third, {"provenance", "binding"}) == ["Extra (actions/attest)"]
    # The guard runs on the runner's own Python in the two jobs (it is standard library only and needs nothing newer than the
    # image's 3.12), so no Python is downloaded at run time next to the write token.
    for name in ("draft", "attest"):
        assert not [s for s in steps_of(jobs[name]) if s.get("uses", "").startswith("actions/setup-python@")], name
        runs = [t for t in run_texts(jobs[name]) if "release_guard" not in t and "$GUARD" in t and "sha256sum" not in t]
        assert runs and all(t.startswith('python3 "$GUARD" ') for t in runs), (name, runs)
        assert not [t for t in run_texts(jobs[name]) if re.search(r"(?<![\w-])python(?!3)\b", t)], name


def test_attest_and_draft_run_in_the_release_environment():
    jobs = jobs_of(RELEASE)
    assert jobs["attest"]["environment"] == "release" and jobs["draft"]["environment"] == "release"
    others = [(path.name, name) for path in all_workflows() for name, job in load(path)["jobs"].items()
              if "environment" in job and not (path == RELEASE and name in ("attest", "draft"))]
    assert others == []  # the environment's approval and branch rule guard exactly the two jobs that sign and publish
    assert "environment" not in jobs["authorize"] and "environment" not in jobs["inspect"] and "environment" not in jobs["build"]
    # Nothing is made public: the draft is a draft and a pre-release, and no step publishes.
    text = RELEASE.read_text(encoding="utf-8")
    assert "gh release" not in text and "make_latest" not in text and "publish" not in " ".join(run_texts(jobs["draft"])).lower()


def test_one_run_per_tag_and_none_cancelled():
    workflow = load(RELEASE)
    assert workflow["concurrency"] == {"group": "release-${{ inputs.tag }}", "cancel-in-progress": False}
    # No job in the release cancels anything, and no step uses the API to cancel or re-run.
    assert "cancel" not in " ".join(run_texts(workflow["jobs"]["draft"]) + run_texts(workflow["jobs"]["attest"])).lower().replace("cancelled()", "")
    assert all("concurrency" not in job for job in workflow["jobs"].values())


# ---- pins ----------------------------------------------------------------------------------------------------------------------------

USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(?P<what>\S+)(?P<rest>.*)$")
PINNED = re.compile(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}")
VERSION_COMMENT = re.compile(r"\s+#\s*v\d+(\.\d+){0,2}\b")


def unpinned(text: str) -> list[str]:
    """Each ``uses:`` line that is not a full-SHA pin with its version in a comment (a local workflow call has no version)."""
    bad = []
    for line in text.splitlines():
        found = USES.match(line)
        if not found:
            continue
        what, rest = found["what"], found["rest"]
        if what.startswith("./.github/workflows/") and "@" not in what and not rest.strip():
            continue
        if not PINNED.fullmatch(what) or not VERSION_COMMENT.match(rest):
            bad.append(line.strip())
    return bad


def test_every_action_is_pinned_by_sha():
    seen = 0
    pins: dict[str, set[str]] = {}
    for path in all_workflows():
        text = path.read_text(encoding="utf-8")
        assert unpinned(text) == [], path.name
        for line in text.splitlines():
            found = USES.match(line)
            if found and "@" in found["what"]:
                seen += 1
                action, sha = found["what"].split("@")
                pins.setdefault(action, set()).add(sha)
    assert seen >= 20
    assert all(len(shas) == 1 for shas in pins.values()), pins  # one version of each action across the files
    assert pins["actions/attest"] == {"1e69f48acb82d1966a394da916b4c1698aa569d6"}  # v4.2.2, the latest on 2026-12-05
    assert pins["actions/download-artifact"] == {"9000827ccba6bdab643e8b6fd33ac0654aef8333"}  # v8.0.2
    assert "# v4.2.2" in RELEASE.read_text(encoding="utf-8") and "# v8.0.2" in RELEASE.read_text(encoding="utf-8")
    # The check fires: a tag, a branch, a short hash, a missing version comment and a local path with a ref are all refused.
    for line in ("      - uses: actions/checkout@v7", "      - uses: actions/checkout@main", "      - uses: actions/checkout@3d3c42e # v7",
                 "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1", "    uses: ./.github/workflows/x.yml@main",
                 "      - uses: docker://alpine:3", "      - uses: actions/checkout@" + "G" * 40 + " # v7"):
        assert unpinned(line) == [line.strip()], line
    assert unpinned("      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n    uses: ./.github/workflows/x.yml") == []
    # Runners are the labels CI already uses.
    labels = {job["runs-on"] for path in all_workflows() for job in load(path)["jobs"].values() if "runs-on" in job}
    assert labels == {"ubuntu-24.04", "windows-2025"}, labels


# ---- CI: the installer build on a push to main ----------------------------------------------------------------------------------------

def evaluate(expression: str, **context) -> object:
    """A workflow expression of the few shapes CI uses, evaluated in Python (``&&`` and ``||`` on plain values, ``==``, and
    ``startsWith``). Anything else raises, so a new shape is noticed."""
    text = expression.strip()
    if text.startswith("${{") and text.endswith("}}"):
        text = text[3:-2].strip()
    names = {"github.event_name": "event_name", "github.ref": "ref", "github.base_ref": "base_ref", "github.run_id": "run_id",
             "github.workflow": "workflow"}
    python = re.sub(r"startsWith\(\s*github\.ref\s*,\s*('[^']*')\s*\)", r"ref.startswith(\1)", text)
    for source, name in names.items():
        python = python.replace(source, name)
    python = python.replace("&&", " and ").replace("||", " or ").replace("!", " not ").replace(" not =", " !=")
    assert re.fullmatch(r"[\w\s.'()=!/,-]+", python), python
    return eval(python, {"__builtins__": {}}, {"event_name": "", "ref": "", "base_ref": "", "run_id": "0", "workflow": "CI", **context})  # noqa: S307


def interpolate(template: str, **context) -> str:
    """A text with ``${{ ... }}`` parts (a concurrency group), each part evaluated."""
    return re.sub(r"\$\{\{(.*?)\}\}", lambda found: str(evaluate(found[1], **context)), template)


def test_ci_runs_the_installer_build_on_push_to_main():
    ci = load(CI)
    installer = ci["jobs"]["installer"]
    assert installer["uses"] == REUSABLE
    assert installer["with"] == {"source": "${{ github.sha }}", "step_back": "${{ github.event_name == 'workflow_dispatch' }}"}
    assert "steps" not in installer and "runs-on" not in installer  # the build lives in the one reusable workflow
    condition = installer["if"]
    rows = [
        # (event, ref, base_ref, runs)
        ("push", "refs/heads/main", "", True),  # the run `authorize` looks for
        ("push", "refs/heads/feature", "", False),
        ("push", "refs/heads/mainline", "", False),
        ("push", "refs/tags/v0.2.0", "", True),
        ("pull_request", "refs/pull/4/merge", "main", True),
        ("pull_request", "refs/pull/4/merge", "feature", False),
        ("workflow_dispatch", "refs/heads/feature", "", True),
        ("schedule", "refs/heads/main", "", False),
    ]
    for event, ref, base, runs in rows:
        assert bool(evaluate(condition, event_name=event, ref=ref, base_ref=base)) is runs, (event, ref, base)
    assert len(rows) == 8
    # The gate (the one required check) still waits for the installer job, and its skip rule is untouched by this change.
    assert "installer" in ci["jobs"]["gate"]["needs"]
    assert "build.ps1" not in CI.read_text(encoding="utf-8")  # one place builds: the reusable workflow


def test_a_push_to_main_is_never_cancelled_so_its_run_can_be_found_and_finished():
    concurrency = load(CI)["concurrency"]
    group, cancel = concurrency["group"], concurrency["cancel-in-progress"]

    def groups(event, ref, run_id):
        return interpolate(group, event_name=event, ref=ref, run_id=run_id, workflow="CI")

    # Two pushes to main are in two groups, so a later one neither cancels nor replaces the earlier (a queued run in a shared
    # group is replaced by a newer one); the tagged commit's run is therefore always finished.
    assert groups("push", "refs/heads/main", "1") != groups("push", "refs/heads/main", "2")
    assert evaluate(cancel, event_name="push", ref="refs/heads/main") is False
    # Everything else stays as it was: a newer push to a branch (or a pull request run) replaces the older one.
    assert groups("push", "refs/heads/feature", "1") == groups("push", "refs/heads/feature", "2")
    assert groups("pull_request", "refs/pull/4/merge", "1") == groups("pull_request", "refs/pull/4/merge", "2")
    assert evaluate(cancel, event_name="push", ref="refs/heads/feature") is True
    assert evaluate(cancel, event_name="pull_request", ref="refs/pull/4/merge") is True
    # A push can never cancel the pull request or tag run: the event and the ref are in the group.
    assert groups("push", "refs/heads/feature", "1") != groups("pull_request", "refs/heads/feature", "1")


# ---- the reusable build: one artifact, built once ---------------------------------------------------------------------------------------

def test_the_reusable_build_is_read_only_takes_only_a_commit_and_checks_it_out_exactly():
    workflow = load(BUILD)
    assert list(triggers(workflow)) == ["workflow_call"]
    call = triggers(workflow)["workflow_call"]
    assert list(call["inputs"]) == ["source", "step_back"]
    assert call["inputs"]["source"]["required"] is True and call["inputs"]["source"]["type"] == "string"
    # The step back is optional and off unless the caller turns it on: a caller that says nothing gets the routine check.
    assert call["inputs"]["step_back"]["type"] == "boolean" and call["inputs"]["step_back"]["required"] is False
    assert call["inputs"]["step_back"]["default"] is False
    assert "secrets" not in call and set(call["outputs"]) == {"sha256", "artifact"}
    assert workflow["permissions"] == {"contents": "read"}
    (job,) = workflow["jobs"].values()
    steps = steps_of(job)
    assert job["runs-on"] == "windows-2025" and job["name"] == "Build and smoke test (windows)"
    first, second, third = steps[0], steps[1], steps[2]
    # A branch or a tag moves: only a full lowercase commit hash is built, and the checkout is checked to be that commit.
    assert "cnotmatch" in first["run"] and "[0-9a-f]{40}" in first["run"] and first["env"] == {"SOURCE": "${{ inputs.source }}"}
    assert second["uses"].startswith("actions/checkout@") and second["with"] == {"ref": "${{ inputs.source }}", "persist-credentials": False}
    assert "git rev-parse HEAD" in third["run"] and "$env:SOURCE" in third["run"] and "throw" in third["run"]
    assert count_in(workflow["jobs"], "${{ inputs.source }}") == 3  # the check, the checkout, the head comparison: nothing else reads it


def test_the_shipped_installer_is_the_smoke_tested_one():
    workflow = load(BUILD)
    (job,) = workflow["jobs"].values()
    steps = steps_of(job)
    built = step_index(job, "Build the installer")
    smoke = step_index(job, "Install, upgrade and uninstall on this clean runner")
    digest = step_index(job, "Take the installer's SHA-256")
    unchanged = step_index(job, "Check the installer did not change")
    keep = step_index(job, "Keep the installer and its SHA-256")
    assert built < digest < smoke < unchanged < keep == len(steps) - 1
    assert "build.ps1" in steps[built]["run"] and "-SkipTests" in steps[built]["run"] and "-NextVersion" in steps[built]["run"]
    # The digest is taken of one installer by its path; the smoke run installs that very file; it is hashed again after the
    # smoke run and must be unchanged; the artifact is exactly those two files, by path, not a pattern.
    assert "installer_smoke.ps1" in steps[smoke]["run"] and "-Installer" in steps[smoke]["run"]
    assert steps[digest]["id"] == "digest" and "steps.digest.outputs.sha256" in job["outputs"]["sha256"]
    assert "steps.digest.outputs.path" in json.dumps(steps[smoke]) or "build/installer" in steps[smoke]["run"]
    assert steps[unchanged]["env"]["EXPECTED"] == "${{ steps.digest.outputs.sha256 }}"
    assert steps[unchanged]["env"]["INSTALLER"] == "${{ steps.digest.outputs.path }}"
    upload = steps[keep]
    assert upload["uses"].startswith("actions/upload-artifact@") and upload["with"]["if-no-files-found"] == "error"
    assert upload["with"]["retention-days"] == 7  # the approval window of the two environment jobs
    assert upload["with"]["name"] == job["outputs"]["artifact"] == "transcript-shelf-installer"
    paths = upload["with"]["path"].strip().splitlines()
    assert paths ==["${{ steps.digest.outputs.path }}", "${{ steps.digest.outputs.sidecar }}"]
    # Built once: no other step builds, and the two callers build nothing themselves.
    assert len([s for s in steps if "build.ps1" in s.get("run", "")]) == 1
    assert "build.ps1" not in RELEASE.read_text(encoding="utf-8") and "build.ps1" not in CI.read_text(encoding="utf-8")
    # Every later use of the installer in the release takes the artifact the build named, and the digest the build output.
    release = jobs_of(RELEASE)
    for name in ("inspect", "attest", "draft"):
        fetches = [s for s in steps_of(release[name]) if s.get("uses", "").startswith("actions/download-artifact@") and "installer" in s["with"]["path"]]
        assert len(fetches) == 1 and fetches[0]["with"]["name"] == "${{ needs.build.outputs.artifact }}", name
        checks = [s for s in steps_of(release[name]) if s.get("env", {}).get("EXPECTED_SHA256")]
        assert checks and all(s["env"]["EXPECTED_SHA256"] == "${{ needs.build.outputs.sha256 }}" for s in checks), name
    # The digest that is attested is the one the check of the downloaded file passed on (not the build's own claim).
    attest = release["attest"]
    for step in steps_of(attest):
        if step.get("uses", "").startswith("actions/attest@"):
            assert step["with"]["subject-digest"] == "${{ steps.installer.outputs.digest }}"
            assert step["with"]["subject-name"] == "${{ steps.installer.outputs.name }}"
            assert "subject-path" not in step["with"] and "subject-checksums" not in step["with"]
    assert step_index(attest, "Check the installer is the file the build output") < step_index(attest, "Attest the build provenance")


def runs_step_back(caller_with: dict, event: str) -> bool:
    """Whether the reusable build runs the step back for what a caller passes, on an event (the input is off unless given)."""
    value = caller_with.get("step_back", False)
    if isinstance(value, str):
        value = evaluate(value, event_name=event)
    return value is True


def test_the_step_back_runs_at_the_release_and_on_a_manual_start_only():
    ci_with = jobs_of(CI)["installer"]["with"]
    release_with = jobs_of(RELEASE)["build"]["with"]
    rows = [("push", False), ("pull_request", False), ("workflow_dispatch", True), ("schedule", False)]
    for event, expected in rows:
        assert runs_step_back(ci_with, event) is expected, event
    assert len(rows) == 4
    assert runs_step_back(release_with, "workflow_dispatch") is True
    # The check fires: a caller that says nothing, a caller whose condition is another event, and one that says false all leave
    # the step back off.
    assert runs_step_back({"source": "x"}, "workflow_dispatch") is False
    assert runs_step_back({"step_back": "${{ github.event_name == 'push' }}"}, "workflow_dispatch") is False
    assert runs_step_back({"step_back": False}, "workflow_dispatch") is False
    # In the build, the one input reaches the script through one environment variable, as text the script compares with 'true'.
    workflow = load(BUILD)
    (job,) = workflow["jobs"].values()
    smoke = steps_of(job)[step_index(job, "Install, upgrade and uninstall on this clean runner")]
    assert smoke["env"]["STEP_BACK"] == "${{ inputs.step_back }}"
    assert count_in(workflow["jobs"], "inputs.step_back") == 1
    assert "-StepBack:($env:STEP_BACK -eq 'true')" in smoke["run"]
    assert "STEP_BACK" not in json.dumps([s for s in steps_of(job) if s is not smoke])


def test_the_built_installer_is_inspected_before_it_is_attested():
    jobs = jobs_of(RELEASE)
    inspect = jobs["inspect"]
    assert inspect["runs-on"] == "windows-2025" and "inspect" in needs(jobs["attest"]) and "inspect" in needs(jobs["draft"])
    version_step = [s for s in steps_of(inspect) if "VersionInfo" in s.get("run", "")]
    assert len(version_step) == 1
    run = version_step[0]["run"]
    assert "$env:PRODUCT_VERSION" in run and "$env:FILE_VERSION" in run and "check-embedded-version" in run
    assert "$info.ProductVersion" in run and "$info.FileVersion" in run
    assert version_step[0]["env"]["VERSION"] == "${{ needs.authorize.outputs.version }}"
    assert version_step[0]["env"]["INSTALLER_NAME"] == "${{ steps.installer.outputs.name }}"
    # The file read is the downloaded installer (by its name from the checked folder), after the guard's digest check.
    assert "installer/${{ steps.installer.outputs.name }}" in version_step[0]["env"]["INSTALLER_PATH"]
    assert step_index(inspect, "Check the guard is the file") < step_index(inspect, "Check the installer is the file") < steps_of(inspect).index(version_step[0])


def test_the_statement_steps_attest_the_verified_digest_with_the_guards_type():
    attest = jobs_of(RELEASE)["attest"]
    steps = steps_of(attest)
    provenance = steps[step_index(attest, "Attest the build provenance")]
    binding = steps[step_index(attest, "Attest the bound statement")]
    written = steps[step_index(attest, "Write the statement")]
    checked = steps[step_index(attest, "Check both statements")]
    assert provenance["id"] == "provenance" and "predicate-type" not in provenance["with"]  # GitHub's own build provenance
    assert binding["id"] == "binding" and binding["with"]["predicate-type"] == guard().BINDING_PREDICATE_TYPE
    out = written["env"]["OUT"]
    assert binding["with"]["predicate-path"] == out and "write-binding" in written["run"]
    assert steps.index(written) < steps.index(provenance) < steps.index(binding) < steps.index(checked)
    for field in ("TAG", "SOURCE", "VERSION"):
        assert written["env"][field] in {"${{ needs.authorize.outputs.tag }}", "${{ needs.authorize.outputs.source }}",
                                         "${{ needs.authorize.outputs.version }}"}
    assert written["env"]["NAME"] == "${{ steps.installer.outputs.name }}" and written["env"]["SHA256"] == "${{ steps.installer.outputs.sha256 }}"
    assert checked["env"]["PROVENANCE_BUNDLE"] == "${{ steps.provenance.outputs.bundle-path }}"
    assert checked["env"]["BINDING_BUNDLE"] == "${{ steps.binding.outputs.bundle-path }}"
    assert "check-bundles" in checked["run"] and checked["env"]["NAME"] == written["env"]["NAME"]
    # The bundle check is the attest job's last step: nothing after it can change what was signed.
    assert steps[-1] is checked


# ---- the guard file travels, digest checked, to the jobs that hold rights ------------------------------------------------------------------

def test_the_guard_file_is_kept_by_the_first_job_and_digest_checked_before_each_later_use():
    jobs = jobs_of(RELEASE)
    authorize = jobs["authorize"]
    fingerprint = steps_of(authorize)[step_index(authorize, "Take the guard's digest")]
    assert fingerprint["id"] == "fingerprint" and GUARD_PATH in fingerprint["run"] and "sha256sum" in fingerprint["run"]
    keep = steps_of(authorize)[step_index(authorize, "Keep the guard")]
    assert keep["uses"].startswith("actions/upload-artifact@") and keep["with"]["path"] == GUARD_PATH
    assert keep["with"]["name"] == "release-guard" and keep["with"]["if-no-files-found"] == "error" and keep["with"]["retention-days"] == 7
    # The digest is taken after the guard ran and before it is kept: the file kept is the file that ran.
    assert step_index(authorize, "Check the tag") < step_index(authorize, "Take the guard's digest") < step_index(authorize, "Keep the guard")
    for name in ("inspect", "attest", "draft"):
        job = jobs[name]
        steps = steps_of(job)
        fetch = step_index(job, "Fetch the guard")
        check = step_index(job, "Check the guard is the file")
        assert steps[fetch]["with"]["name"] == "release-guard" and fetch < check
        assert steps[check]["env"]["GUARD_SHA256"] == "${{ needs.authorize.outputs.guard-sha256 }}"
        # Every step that runs the guard (it names the file in GUARD) comes after the digest check of that file.
        running = [i for i, step in enumerate(steps) if "GUARD" in step.get("env", {}) and i != check]
        assert running and all(i > check for i in running), (name, running, check)
        assert steps[check]["env"]["GUARD"].endswith("/release_guard.py") and "release-guard" not in steps[check]["env"]["GUARD"]
    # The clean-up step runs the guard with the write token only when the digest check passed.
    draft = jobs["draft"]
    cleanup = steps_of(draft)[step_index(draft, "Delete the draft if this job did not finish")]
    assert "failure()" in cleanup["if"] and "cancelled()" in cleanup["if"] and "steps.guard-check.outcome == 'success'" in cleanup["if"]
    assert "steps.draft.outcome != 'skipped'" in cleanup["if"] and "discard-draft" in cleanup["run"]
    assert steps_of(draft)[-1] is cleanup  # nothing runs after it, so a draft that passed its checks is never deleted here
    assert steps_of(draft)[step_index(draft, "Check the guard is the file")]["id"] == "guard-check"


def test_the_workflows_name_the_jobs_the_guard_waits_for():
    """The guard lists CI's jobs by the names GitHub's API gives them; the list is the workflow's own, so a renamed or added
    job cannot leave the guard waiting for something else (or for nothing)."""
    ci = jobs_of(CI)
    called = jobs_of(BUILD)
    (called_job,) = called.values()
    derived = []
    for job in ci.values():
        name = job["name"]
        derived.append(f"{name} / {called_job['name']}" if "uses" in job else name)
    assert sorted(derived) == sorted(guard().CI_JOBS)
    assert len(derived) == 6 and "CI gate" in derived
    assert "Installer / Build and smoke test (windows)" in derived


# ---- the release names the one installer, and the page and deploy can rely on the same statement ----------------------------------------

def test_the_release_workflow_runs_the_pieces_in_the_order_the_plan_names():
    jobs = jobs_of(RELEASE)
    draft = jobs["draft"]
    steps = steps_of(draft)
    # check the installer file, then draft (create, upload, download again, compare), then the clean-up
    assert step_index(draft, "Check the installer is the file") < step_index(draft, "Make the draft release") < len(steps) - 1
    make = steps[step_index(draft, "Make the draft release")]
    assert "draft" in make["run"] and make["env"]["EXPECTED_SHA256"] == "${{ needs.build.outputs.sha256 }}"
    assert make["env"]["GITHUB_TOKEN"] == "${{ github.token }}" and make["env"]["SOURCE"] == "${{ needs.authorize.outputs.source }}"
    assert "bundles" not in json.dumps(draft).lower()  # the installer and its sidecar are the draft's two files
    attest = jobs["attest"]
    assert [s["uses"].split("@")[0] for s in steps_of(attest) if "uses" in s].count("actions/attest") == 2
