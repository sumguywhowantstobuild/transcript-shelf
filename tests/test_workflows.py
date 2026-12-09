"""Release plan Task 3 and Task 8: what the workflow files say. The release workflow decides what strangers download and the
site workflow holds a token that can change the live page, so each rule that protects them is read from the YAML itself (as the
parser sees it, so a comment cannot satisfy a check) and each check counts what it looked at. The guard's own behaviour is in
test_release_guard.py; the first live run of these files is Task 15."""

import copy
import importlib.util
import json
import os
import re
import shutil
import subprocess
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
SITE_WORKFLOW = WORKFLOWS / "site.yml"
SITE_FOLDER = ROOT / "site"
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
    assert {path.name for path in found} >= {"ci.yml", "build-installer.yml", "release.yml", "site.yml"}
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
    # The commit, never the tag's name; and the release always runs the step back and always needs a published release to upgrade
    # from (a literal true each, not an expression).
    assert jobs["build"]["with"] == {"source": "${{ needs.authorize.outputs.source }}", "step_back": True, "require_previous": True}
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
    # The build reads the published release's attestations (`gh attestation verify`), and nothing more than that is new.
    expected = {"authorize": {"contents": "read", "actions": "read"}, "build": {"contents": "read", "attestations": "read"}, "inspect": {},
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
    assert load(CI)["permissions"] == {"contents": "read"} and load(BUILD)["permissions"] == {"contents": "read", "attestations": "read"}
    assert all("permissions" not in job or "write" not in json.dumps(job["permissions"]) for job in jobs_of(CI).values())
    # A called workflow gets no more than its caller gives it: CI's installer job grants the same two reads, and no other CI job
    # is given the attestation read.
    assert jobs_of(CI)["installer"]["permissions"] == {"contents": "read", "attestations": "read"}
    assert [name for name, job in jobs_of(CI).items() if "attestations" in job.get("permissions", {})] == ["installer"]
    assert all("write" not in json.dumps(job.get("permissions", {})) for job in jobs_of(BUILD).values())
    # The write token is handed to the draft job's own steps only (the draft step and its clean-up), as environment.
    draft = jobs["draft"]
    holders = [step["name"] for step in steps_of(draft) if "github.token" in json.dumps(step)]
    assert len(holders) == 2 and all("draft" in name.lower() for name in holders), holders
    assert count_in({n: j for n, j in jobs.items() if n != "draft"}, "github.token") == 1  # only the first job's read-only guard run
    assert "secrets." not in RELEASE.read_text(encoding="utf-8") and "secrets." not in BUILD.read_text(encoding="utf-8")


# Actions used in this repository whose token input defaults to the job's token (read from each action.yml at the pinned commit,
# 2026-12-05): they receive the job's token without a line in the workflow saying so. download-artifact's `github-token` has no
# default, and upload-artifact has no token input. setup-node's `token` defaults to `github.token` too (site.yml's upload job, where
# it gets only the read-only job token, before the Cloudflare step); no release job uses it, so the two release checks are unchanged.
DEFAULT_TOKEN_ACTIONS = {"actions/checkout", "actions/setup-python", "actions/attest", "actions/setup-node"}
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
    with_node = {"steps": [{"name": "Node", "uses": "actions/setup-node" + pinned}]}
    assert receivers(with_node, set()) == ["Node (actions/setup-node)"]  # the list knows every token-receiving action in use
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
              if "environment" in job and not (path == RELEASE and name in ("attest", "draft"))
              and not (path == SITE_WORKFLOW and name == "upload")]
    assert others == []  # the release environment guards exactly the two jobs that sign and publish; `site` the one upload (below)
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
    # The site workflow's one new action: setup-node v7.1.0 (released 2026-10-08, past the two-week rule; v7.2.0 came out 2026-12-02).
    assert pins["actions/setup-node"] == {"949feb2413d6458794dcd2491c4babbbce0c15c1"}
    assert "# v7.1.0" in SITE_WORKFLOW.read_text(encoding="utf-8")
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
             "github.workflow": "workflow", "vars.SITE_DEPLOY": "site_deploy"}
    python = re.sub(r"startsWith\(\s*github\.ref\s*,\s*('[^']*')\s*\)", r"ref.startswith(\1)", text)
    for source, name in names.items():
        python = python.replace(source, name)
    python = python.replace("&&", " and ").replace("||", " or ").replace("!", " not ").replace(" not =", " !=")
    assert re.fullmatch(r"[\w\s.'()=!/,-]+", python), python
    return eval(python, {"__builtins__": {}}, {"event_name": "", "ref": "", "base_ref": "", "run_id": "0", "workflow": "CI",
                                                           "site_deploy": "", **context})  # noqa: S307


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
    assert list(call["inputs"]) == ["source", "step_back", "require_previous"]
    assert call["inputs"]["source"]["required"] is True and call["inputs"]["source"]["type"] == "string"
    # The step back and the need for a published release are optional and off unless the caller turns them on: a caller that says
    # nothing gets the routine check.
    for name in ("step_back", "require_previous"):
        assert call["inputs"][name]["type"] == "boolean" and call["inputs"][name]["required"] is False, name
        assert call["inputs"][name]["default"] is False, name
    assert "secrets" not in call and set(call["outputs"]) == {"sha256", "artifact"}
    assert workflow["permissions"] == {"contents": "read", "attestations": "read"}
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


# ---- Plan 4 Task 10a: the upgrade from the last published release -------------------------------------------------------------------

PREVIOUS_FETCH = "Find, download and verify the last published release"
PREVIOUS_SMOKE = "Install the last published release, upgrade it and step back"
FIRST_SMOKE = "Install, upgrade and uninstall on this clean runner"


def build_job() -> dict:
    (job,) = load(BUILD)["jobs"].values()
    return job


def test_the_smoke_installs_the_attested_previous_release_first():
    job = build_job()
    steps = steps_of(job)
    digest = step_index(job, "Take the installer's SHA-256")
    fetch = step_index(job, PREVIOUS_FETCH)
    first = step_index(job, FIRST_SMOKE)
    previous = step_index(job, PREVIOUS_SMOKE)
    unchanged = step_index(job, "Check the installer did not change")
    keep = step_index(job, "Keep the installer and its SHA-256")
    # The release is found and verified before anything is installed from it; its smoke run comes after the routine one and
    # before the installer is hashed again, so "did not change" covers both runs; nothing is kept until both passed.
    assert digest < fetch < first < previous < unchanged < keep == len(steps) - 1
    fetching, smoking = steps[fetch], steps[previous]
    # The fetch is the script, run as written, with the one read-only token as environment of this step only. No condition, no
    # `continue-on-error`: a refusal (exit 1) stops the job, and so does a crash.
    assert fetching["id"] == "previous" and fetching["shell"] == "pwsh"
    assert fetching["run"].splitlines()[0] == "python scripts/previous_release.py" and "$LASTEXITCODE" in fetching["run"]
    assert fetching["env"] == {"GITHUB_TOKEN": "${{ github.token }}", "CANDIDATE": "${{ steps.digest.outputs.path }}",
                               "NEXT_DIR": "build/installer-next", "WORK_DIR": "${{ runner.temp }}/previous-release",
                               "REQUIRE_PREVIOUS": "${{ inputs.require_previous }}"}
    for step in (fetching, smoking):
        assert "continue-on-error" not in step and "uses" not in step
    assert "if" not in fetching
    assert count_in(job, "github.token") == 1 and "secrets." not in BUILD.read_text(encoding="utf-8")
    # The smoke run installs the verified file (the fetch step's output, nothing else) and upgrades to what the fetch chose: the
    # candidate itself (the bytes that ship) or, when the code is the published version, the next build. The step back is always
    # on: it is the way a person would go back to the published release. It runs only when a release was found.
    assert smoking["if"] == "steps.previous.outputs.found == 'true'"
    assert smoking["env"] == {"PREVIOUS": "${{ steps.previous.outputs.installer }}", "UPGRADE": "${{ steps.previous.outputs.upgrade }}"}
    assert smoking["run"].strip() == ("./packaging/installer_smoke.ps1 -Installer $env:PREVIOUS -Upgrade $env:UPGRADE "
                                      "-SmokeRoot build/smoke -StepBack -RunName 'upgrading from the published release'")
    assert count_in(job, "steps.previous.outputs.installer") == 1 and count_in(job, "steps.previous.outputs.upgrade") == 1
    # The candidate is still the one file that was hashed and is kept: the routine smoke run installs it from the digest step.
    assert steps[first]["env"]["INSTALLER"] == "${{ steps.digest.outputs.path }}"
    assert steps[unchanged]["env"]["INSTALLER"] == "${{ steps.digest.outputs.path }}"
    assert steps[unchanged]["env"]["EXPECTED"] == "${{ steps.digest.outputs.sha256 }}"
    assert len([s for s in steps if "installer_smoke.ps1" in s.get("run", "")]) == 2
    assert len([s for s in steps if "previous_release.py" in s.get("run", "")]) == 1


def needs_previous(caller_with: dict) -> bool:
    """Whether the reusable build refuses to go on without a published release, for what a caller passes (off unless given)."""
    return caller_with.get("require_previous", False) is True


def test_only_the_release_requires_a_published_release_to_upgrade_from():
    assert needs_previous(jobs_of(RELEASE)["build"]["with"]) is True
    assert needs_previous(jobs_of(CI)["installer"]["with"]) is False  # CI skips plainly where there is no release (a fork, a new repository)
    # The check fires: a caller that says nothing, says false, or gives an expression leaves it off.
    assert needs_previous({"source": "x"}) is False and needs_previous({"require_previous": False}) is False
    assert needs_previous({"require_previous": "${{ github.event_name == 'push' }}"}) is False
    # In the build the one input reaches the script through one environment variable, as text it compares with 'true'.
    workflow = load(BUILD)
    assert count_in(workflow["jobs"], "inputs.require_previous") == 1
    job = build_job()
    fetching = steps_of(job)[step_index(job, PREVIOUS_FETCH)]
    assert fetching["env"]["REQUIRE_PREVIOUS"] == "${{ inputs.require_previous }}"
    assert "REQUIRE_PREVIOUS" not in json.dumps([s for s in steps_of(job) if s is not fetching])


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


# ---- Task 8: the site workflow. The token that can change the live page is in one step of one job, on main, after the checks -------------
#
# Each rule is a function that returns what is wrong with a parsed workflow. A test shows it returns nothing for the real file and
# something for each planted fault (so a check that stopped looking would fail the test, not pass it).

MAIN_REF = "refs/heads/main"
OTHER_REFS = ("refs/heads/feature", "refs/heads/mainline", "refs/tags/v0.2.0", "refs/pull/4/merge", "")
DEPLOY_COMMAND = 'npx --no-install wrangler pages deploy "$SITE_DIR" --project-name transcript-shelf-site --branch main'
BUILD_COMMAND = "python3 scripts/site_build.py"
ARTIFACT = "site-build"
ARTIFACT_FOLDER = "${{ runner.temp }}/site-files"
STATUS_FUNCTIONS = ("always()", "failure()", "cancelled()", "success()")
HEAD_CHECK_NAME = "Refuse unless this run's commit is still the head of main"
HEAD_CHECK_ENV = {"GH_TOKEN": "${{ github.token }}", "RUN_SHA": "${{ github.sha }}", "REPOSITORY": "${{ github.repository }}"}


def site() -> dict:
    return load(SITE_WORKFLOW)


def planted(workflow: dict, faults: dict, check) -> int:
    """Each fault is applied to its own copy of the workflow and ``check`` must report something for it; returns how many did."""
    found = 0
    for label, change in faults.items():
        broken = copy.deepcopy(workflow)
        change(broken)
        assert check(broken), f"the check did not notice: {label}"
        found += 1
    assert found == len(faults) and found > 0
    return found


def when(job: dict, **context) -> bool:
    """Whether a job runs for a context (a job with no condition runs)."""
    return bool(evaluate(job["if"], **context)) if "if" in job else True


def main_only_problems(workflow: dict) -> list[str]:
    found = []
    on = triggers(workflow)
    if set(on) != {"push", "workflow_dispatch"}:
        found.append(f"the triggers are {sorted(on)}")
    if on.get("push") != {"branches": ["main"], "paths": ["site/**", "scripts/site_build.py"]}:
        found.append("the push trigger is not main with the two paths")
    if on.get("workflow_dispatch") is not None:
        found.append("a start by hand takes inputs: text typed by a person would reach the workflow")
    jobs = workflow["jobs"]
    for name, job in jobs.items():
        if when(job, ref=MAIN_REF, site_deploy="on") is not True:
            found.append(f"{name} does not run on main")
        for ref in OTHER_REFS:
            if when(job, ref=ref, site_deploy="on"):
                found.append(f"{name} runs on {ref!r}")
    for name, job in jobs.items():
        if (job.get("environment") == "site") != (name == "upload") or ("environment" in job and job["environment"] != "site"):
            found.append(f"the environment of {name} is {job.get('environment')!r}")
    return found


def test_deploy_runs_only_from_main_in_the_site_environment():
    workflow = site()
    assert main_only_problems(workflow) == []
    assert list(workflow["jobs"]) == ["site-tests", "build", "upload"]
    text = SITE_WORKFLOW.read_text(encoding="utf-8")
    # No event text and no input reaches the workflow; the one start by hand has no input to type.
    for fragment in ("github.event", "inputs.", "github.head_ref", "github.ref_name", "pull_request", "workflow_run", "schedule"):
        assert fragment not in text, fragment
    assert workflow["concurrency"] == {"group": "site-deploy", "cancel-in-progress": False}  # one deploy at a time, none cancelled half-way
    assert planted(workflow, {
        "a pull request trigger": lambda w: triggers(w).update({"pull_request": None}),
        "a push to other branches": lambda w: triggers(w)["push"].update({"branches": ["main", "dev"]}),
        "other paths": lambda w: triggers(w)["push"].update({"paths": ["**"]}),
        "a start by hand with an input": lambda w: triggers(w).update({"workflow_dispatch": {"inputs": {"x": {}}}}),
        "no ref condition on the upload": lambda w: w["jobs"]["upload"].update({"if": "vars.SITE_DEPLOY == 'on'"}),
        "no condition on the build": lambda w: w["jobs"]["build"].pop("if"),
        "a prefix match on the ref": lambda w: w["jobs"]["site-tests"].update({"if": "startsWith(github.ref, 'refs/heads/main')"}),
        "no environment on the upload": lambda w: w["jobs"]["upload"].pop("environment"),
        "another environment on the upload": lambda w: w["jobs"]["upload"].update({"environment": "release"}),
        "the environment on the build": lambda w: w["jobs"]["build"].update({"environment": "site"}),
    }, main_only_problems) == 10


def off_problems(workflow: dict) -> list[str]:
    found = []
    condition = workflow["jobs"]["upload"].get("if", "")
    if not condition:
        return ["the upload has no condition"]
    if any(status in condition for status in STATUS_FUNCTIONS):
        return ["the condition names a status function, so a failed check could be skipped past"]
    # GitHub compares strings without regard to case, so only the exact words matter here.
    for value, expected in (("on", True), ("", False), ("off", False), ("true", False), ("1", False), ("on ", False), ("yes", False)):
        if bool(evaluate(condition, ref=MAIN_REF, site_deploy=value)) is not expected:
            found.append(f"SITE_DEPLOY {value!r} gives {not expected}")
    others = {name: job for name, job in workflow["jobs"].items() if name != "upload"}
    if count_in(others, "SITE_DEPLOY"):
        found.append("another job reads SITE_DEPLOY")
    return found


def test_deploy_is_off_until_activated():
    workflow = site()
    assert off_problems(workflow) == []
    # With the variable missing (today), off or anything else, the upload job does not run; with `on` on main it does.
    upload = workflow["jobs"]["upload"]
    assert when(upload, ref=MAIN_REF, site_deploy="") is False and when(upload, ref=MAIN_REF, site_deploy="on") is True
    assert planted(workflow, {
        "no condition": lambda w: w["jobs"]["upload"].pop("if"),
        "the wrong word": lambda w: w["jobs"]["upload"].update({"if": "github.ref == 'refs/heads/main' && vars.SITE_DEPLOY == 'off'"}),
        "an or instead of an and": lambda w: w["jobs"]["upload"].update({"if": "github.ref == 'refs/heads/main' || vars.SITE_DEPLOY == 'on'"}),
        "always() in front": lambda w: w["jobs"]["upload"].update({"if": "always() && github.ref == 'refs/heads/main' && vars.SITE_DEPLOY == 'on'"}),
        "the build reads the variable too": lambda w: w["jobs"]["build"].update({"if": "vars.SITE_DEPLOY == 'on'"}),
    }, off_problems) == 5


def waits_problems(workflow: dict) -> list[str]:
    found = []
    jobs = workflow["jobs"]
    if needs(jobs["upload"]) != {"site-tests", "build"}:
        found.append(f"the upload needs {sorted(needs(jobs['upload']))}")
    tests = jobs["site-tests"]
    pytest_runs = [text.strip() for text in run_texts(tests) if "pytest" in text]
    if pytest_runs != ["python -m pytest -q tests/test_site.py tests/test_workflows.py"]:
        found.append(f"the site tests run as {pytest_runs}")
    if tests["runs-on"] != "windows-2025":
        found.append("the page's browser tests run somewhere other than the runner CI runs them on")
    for name, job in jobs.items():
        if job.get("continue-on-error") or any(step.get("continue-on-error") for step in steps_of(job)):
            found.append(f"{name} lets a failure pass")
        if any(status in job.get("if", "") for status in STATUS_FUNCTIONS):
            found.append(f"{name} names a status function")
        # Each job takes the run's own commit: the tests, the build and the upload are about the same files.
        for step in steps_of(job):
            if step.get("uses", "").startswith("actions/checkout@") and "ref" in step.get("with", {}):
                found.append(f"{name} checks out a named ref")
        if not [s for s in steps_of(job) if s.get("uses", "").startswith("actions/checkout@")]:
            found.append(f"{name} has no checkout")
    return found


def test_deploy_waits_for_the_site_tests():
    workflow = site()
    assert waits_problems(workflow) == []
    # The tests are the ones CI runs, on the same commit (they check this workflow too), and the upload cannot start without them.
    assert planted(workflow, {
        "the upload does not wait for the tests": lambda w: w["jobs"]["upload"].update({"needs": ["build"]}),
        "the upload does not wait for the build": lambda w: w["jobs"]["upload"].update({"needs": "site-tests"}),
        "the page tests are left out": lambda w: w["jobs"]["site-tests"]["steps"][-1].update({"run": "python -m pytest -q tests/test_workflows.py"}),
        "a test is deselected": lambda w: w["jobs"]["site-tests"]["steps"][-1].update({"run": "python -m pytest -q tests/test_site.py tests/test_workflows.py -k not_edge"}),
        "the tests may fail": lambda w: w["jobs"]["site-tests"]["steps"][-1].update({"continue-on-error": True}),
        "the tests on Linux": lambda w: w["jobs"]["site-tests"].update({"runs-on": "ubuntu-24.04"}),
        "the build job may fail": lambda w: w["jobs"]["build"].update({"continue-on-error": True}),
        "the tests are skipped on a failure": lambda w: w["jobs"]["upload"].update({"if": "always() && vars.SITE_DEPLOY == 'on'"}),
        "another commit is checked out": lambda w: w["jobs"]["build"]["steps"][0]["with"].update({"ref": "main"}),
    }, waits_problems) == 9


def upload_problems(workflow: dict) -> list[str]:
    found = []
    jobs = workflow["jobs"]
    # The build job: no token of Cloudflare's, no Node, no environment; it checks out, builds and hands the folder on.
    build = jobs["build"]
    build_steps = steps_of(build)
    if "environment" in build or re.search(r"secrets\.|vars\.|npm|node|wrangler|cloudflare", json.dumps(build), re.IGNORECASE):
        found.append("the build job holds a secret, a variable, Node or an environment")
    if len(build_steps) != 4:
        found.append(f"the build job has {len(build_steps)} steps, expected 4")
    else:
        first, head, second, third = build_steps
        if not first.get("uses", "").startswith("actions/checkout@") or first.get("with") != {"persist-credentials": False}:
            found.append("the build checkout is not the plain one without credentials")
        if head.get("env") != HEAD_CHECK_ENV or head.get("name") != HEAD_CHECK_NAME:
            found.append("the second build step is not the check that this commit is main's head")
        if second.get("run", "").strip() != BUILD_COMMAND or second.get("env") != {"GITHUB_TOKEN": "${{ github.token }}"}:
            found.append("the build step is not site_build.py with only the read-only token")
        # Seven days: an approval can come days after the push, and the upload job needs the artifact when it is given.
        if not third.get("uses", "").startswith("actions/upload-artifact@") or third.get("with") != {
                "name": ARTIFACT, "path": "build/site", "if-no-files-found": "error", "retention-days": 7}:
            found.append("the folder is not handed on as the one named artifact, kept seven days")
    # The upload job: two files of the checkout, a locked install without scripts, the artifact, the head check again (the
    # approval can come days after the build job's check, and a withdrawal may have landed since), one deploy step.
    steps = steps_of(jobs["upload"])
    if len(steps) != 6:
        return found + [f"the upload job has {len(steps)} steps, expected 6"]
    checkout, node, install, fetch, upload_head, deploy = steps
    if len(build_steps) == 4:
        if (upload_head.get("env") != HEAD_CHECK_ENV or upload_head.get("name") != HEAD_CHECK_NAME or "if" in upload_head
                or upload_head.get("continue-on-error") or upload_head.get("run") != build_steps[1].get("run")):
            found.append("the step before the deploy is not the build job's check that this commit is main's head")
    if not checkout.get("uses", "").startswith("actions/checkout@") or set(checkout.get("with", {})) != {
            "sparse-checkout", "sparse-checkout-cone-mode", "persist-credentials"}:
        found.append("the checkout is not a sparse one without credentials")
    else:
        if str(checkout["with"]["sparse-checkout"]).split() != ["site/package.json", "site/package-lock.json"]:
            found.append("the checkout takes more or less than the two files")
        if checkout["with"]["sparse-checkout-cone-mode"] is not False or checkout["with"]["persist-credentials"] is not False:
            found.append("the checkout is in cone mode, or keeps credentials")
    if not node.get("uses", "").startswith("actions/setup-node@") or node.get("with") != {"node-version": "24", "package-manager-cache": False}:
        found.append("Node is not the fixed major without a cache")
    if install.get("run", "").strip() != "npm ci --ignore-scripts" or install.get("working-directory") != "site" or "env" in install:
        found.append("the install is not `npm ci --ignore-scripts` in site/ with no environment")
    if not fetch.get("uses", "").startswith("actions/download-artifact@") or fetch.get("with") != {"name": ARTIFACT, "path": ARTIFACT_FOLDER}:
        found.append("the build's artifact is not downloaded by name into its own folder")
    if deploy.get("run", "").strip() != DEPLOY_COMMAND or deploy.get("working-directory") != "site" or deploy.get("env", {}).get("SITE_DIR") != ARTIFACT_FOLDER:
        found.append("the deploy step is not exactly the locked local wrangler on the downloaded folder")
    # Nothing in the upload job builds, runs the repository's code or fetches a tool: the only run lines are the install, the
    # read-only head check (the build job's own script) and the deploy.
    if len(build_steps) == 4 and [text.strip() for text in run_texts(jobs["upload"])] != [
            "npm ci --ignore-scripts", build_steps[1]["run"].strip(), DEPLOY_COMMAND]:
        found.append("the upload job runs something else")
    if "site_build" in json.dumps(jobs["upload"]) or "python" in json.dumps(jobs["upload"]):
        found.append("the upload job rebuilds")
    return found


def test_the_build_job_holds_no_token_and_the_upload_job_runs_only_the_pinned_upload():
    workflow = site()
    assert upload_problems(workflow) == []
    assert planted(workflow, {
        "the Cloudflare token in the build job": lambda w: w["jobs"]["build"]["steps"][2]["env"].update({"CLOUDFLARE_API_TOKEN": "${{ secrets.CLOUDFLARE_API_TOKEN }}"}),
        "an environment on the build job": lambda w: w["jobs"]["build"].update({"environment": "site"}),
        "the build job runs npm": lambda w: w["jobs"]["build"]["steps"].insert(1, {"run": "npm ci"}),
        "a full checkout in the upload job": lambda w: w["jobs"]["upload"]["steps"][0]["with"].pop("sparse-checkout"),
        "a third file in the sparse checkout": lambda w: w["jobs"]["upload"]["steps"][0]["with"].update({"sparse-checkout": "site/package.json\nsite/package-lock.json\nscripts/\n"}),
        "credentials kept by the checkout": lambda w: w["jobs"]["upload"]["steps"][0]["with"].update({"persist-credentials": True}),
        "an install that runs scripts": lambda w: w["jobs"]["upload"]["steps"][2].update({"run": "npm ci"}),
        "an install by version range": lambda w: w["jobs"]["upload"]["steps"][2].update({"run": "npm install --ignore-scripts"}),
        "an install that sees the token": lambda w: w["jobs"]["upload"]["steps"][2].update({"env": {"CLOUDFLARE_API_TOKEN": "${{ secrets.CLOUDFLARE_API_TOKEN }}"}}),
        "no artifact download": lambda w: w["jobs"]["upload"]["steps"].pop(3),
        "another artifact": lambda w: w["jobs"]["upload"]["steps"][3]["with"].update({"name": "other"}),
        "npx that may download wrangler": lambda w: w["jobs"]["upload"]["steps"][5].update({"run": DEPLOY_COMMAND.replace(" --no-install", "")}),
        "another project": lambda w: w["jobs"]["upload"]["steps"][5].update({"run": DEPLOY_COMMAND.replace("transcript-shelf-site", "other")}),
        "another folder deployed": lambda w: w["jobs"]["upload"]["steps"][5]["env"].update({"SITE_DIR": "site"}),
        "a rebuild in the upload job": lambda w: w["jobs"]["upload"]["steps"].insert(3, {"run": BUILD_COMMAND}),
        "no repeated check that the commit is main's head": lambda w: w["jobs"]["upload"]["steps"].pop(4),
        "the repeated head check without the run's commit": lambda w: w["jobs"]["upload"]["steps"][4]["env"].pop("RUN_SHA"),
        "the repeated head check may fail": lambda w: w["jobs"]["upload"]["steps"][4].update({"continue-on-error": True}),
        "the repeated head check only on some runs": lambda w: w["jobs"]["upload"]["steps"][4].update({"if": "github.event_name == 'push'"}),
        "the repeated head check compares nothing": lambda w: w["jobs"]["upload"]["steps"][4].update({"run": "true"}),
        "a build output of another folder": lambda w: w["jobs"]["build"]["steps"][3]["with"].update({"path": "site"}),
        "the artifact kept one day": lambda w: w["jobs"]["build"]["steps"][3]["with"].update({"retention-days": 1}),
        "no check that the commit is main's head": lambda w: w["jobs"]["build"]["steps"].pop(1),
        "the head check without the run's commit": lambda w: w["jobs"]["build"]["steps"][1]["env"].pop("RUN_SHA"),
    }, upload_problems) == 24


def token_problems(workflow: dict) -> list[str]:
    found = []
    text = json.dumps(workflow)
    jobs = workflow["jobs"]
    if text.count("secrets.") != 1 or text.count("secrets.CLOUDFLARE_API_TOKEN") != 1 or text.count("vars.CLOUDFLARE_ACCOUNT_ID") != 1:
        found.append("the token or the account number is not written exactly once")
    if "inherit" in text or "secrets[" in text or "toJSON(secrets" in text or "toJson(secrets" in text:
        found.append("the secrets are handed on as a whole")
    if "env" in workflow or "env" in jobs["upload"] or "env" in jobs["build"] or "secrets" in json.dumps(jobs["site-tests"].get("env", {})):
        found.append("an environment is set for the whole workflow or for a whole job that could hold the token, so every step would see it")
    holders = [(name, i) for name, job in jobs.items() for i, step in enumerate(steps_of(job)) if "secrets." in json.dumps(step)]
    last = len(steps_of(jobs["upload"])) - 1
    if holders != [("upload", last)]:
        found.append(f"the token is in {holders}, expected only the last step of the upload job")
    step = steps_of(jobs["upload"])[last]
    env = step.get("env", {})
    if env.get("CLOUDFLARE_API_TOKEN") != "${{ secrets.CLOUDFLARE_API_TOKEN }}" or env.get("CLOUDFLARE_ACCOUNT_ID") != "${{ vars.CLOUDFLARE_ACCOUNT_ID }}":
        found.append("the deploy step does not name the token and the account")
    if set(env) - {"CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID", "SITE_DIR", "WRANGLER_SEND_METRICS"}:
        found.append(f"the deploy step has other environment: {sorted(set(env))}")
    if "run" not in step or step["run"].strip() != DEPLOY_COMMAND:
        found.append("the step that sees the token is not the one deploy command")
    # No other step even names the account or token, and none can leave a variable or path for the next step.
    for name, job in jobs.items():
        for i, other in enumerate(steps_of(job)):
            if (name, i) != ("upload", last) and re.search(r"cloudflare|wrangler", json.dumps(other), re.IGNORECASE):
                found.append(f"{name} step {i} names Cloudflare or wrangler")
        for text_run in run_texts(job):
            if re.search(r"GITHUB_ENV|GITHUB_PATH|GITHUB_OUTPUT|GITHUB_STATE", text_run):
                found.append(f"{name} writes a file the next step reads")
    return found


def test_only_the_upload_step_sees_the_token():
    workflow = site()
    assert token_problems(workflow) == []
    # The token and the account number are in the file once each; the last step of the only job that has the environment.
    assert planted(workflow, {
        "the token in the install step": lambda w: w["jobs"]["upload"]["steps"][2].update({"env": {"T": "${{ secrets.CLOUDFLARE_API_TOKEN }}"}}),
        "the token for the whole job": lambda w: w["jobs"]["upload"].update({"env": {"CLOUDFLARE_API_TOKEN": "${{ secrets.CLOUDFLARE_API_TOKEN }}"}}),
        "the token for the whole workflow": lambda w: w.update({"env": {"CLOUDFLARE_API_TOKEN": "${{ secrets.CLOUDFLARE_API_TOKEN }}"}}),
        "the token in the build job": lambda w: w["jobs"]["build"]["steps"][2]["env"].update({"CLOUDFLARE_API_TOKEN": "${{ secrets.CLOUDFLARE_API_TOKEN }}"}),
        "a step after the deploy": lambda w: w["jobs"]["upload"]["steps"].append({"run": "echo done"}),
        "all secrets handed on": lambda w: w["jobs"]["upload"]["steps"][5]["env"].update({"ALL": "${{ toJSON(secrets) }}"}),
        "a second use of the token": lambda w: w["jobs"]["upload"]["steps"][2].update({"run": "echo ${{ secrets.CLOUDFLARE_API_TOKEN }}"}),
        "a step that writes the next step's environment": lambda w: w["jobs"]["upload"]["steps"][2].update({"run": 'echo "X=1" >> "$GITHUB_ENV"'}),
        "the account number left out": lambda w: w["jobs"]["upload"]["steps"][5]["env"].pop("CLOUDFLARE_ACCOUNT_ID"),
        "extra environment in the deploy step": lambda w: w["jobs"]["upload"]["steps"][5]["env"].update({"NODE_OPTIONS": "--require ./x.js"}),
    }, token_problems) == 10


def permission_problems(workflow: dict) -> list[str]:
    found = []
    if workflow.get("permissions") != {}:
        found.append("the top level grants something, or nothing is said")
    expected = {"site-tests": {"contents": "read"}, "build": {"contents": "read", "attestations": "read"}, "upload": {"contents": "read"}}
    got = {name: job.get("permissions") for name, job in workflow["jobs"].items()}
    if got != expected:
        found.append(f"the jobs' permissions are {got}")
    if re.search(r"write|id-token|admin", json.dumps(workflow["jobs"]) + json.dumps(workflow.get("permissions"))):
        found.append("something is writable")
    return found


def test_deploy_job_permissions_are_read_only():
    workflow = site()
    assert permission_problems(workflow) == []
    assert planted(workflow, {
        "no top-level permissions": lambda w: w.pop("permissions"),
        "a top-level grant": lambda w: w.update({"permissions": {"contents": "read"}}),
        "a job with no permissions of its own": lambda w: w["jobs"]["build"].pop("permissions"),
        "a write on the upload": lambda w: w["jobs"]["upload"]["permissions"].update({"contents": "write"}),
        "an identity token on the upload": lambda w: w["jobs"]["upload"]["permissions"].update({"id-token": "write"}),
        "a pull request write": lambda w: w["jobs"]["site-tests"]["permissions"].update({"pull-requests": "write"}),
        "a missing read on the build": lambda w: w["jobs"]["build"]["permissions"].pop("attestations"),
    }, permission_problems) == 7


NPM_AUDIT = "npm audit --package-lock-only --audit-level=high"


def npm_audit_problems(workflow: dict) -> list[str]:
    """CI's dependency audit job also audits the deploy tool's npm lockfile (nothing else audited it): one step, in site/, reading
    only the lockfile, failing on a high finding, after the checkout, with no secret and no new action."""
    job = workflow["jobs"]["deps"]
    steps = steps_of(job)
    found = []
    audits = [i for i, step in enumerate(steps) if "npm" in step.get("run", "")]
    if len(audits) != 1:
        return [f"{len(audits)} steps run npm, expected 1"]
    step = steps[audits[0]]
    if step["run"].strip() != NPM_AUDIT or step.get("working-directory") != "site":
        found.append("the step is not the lockfile-only audit at high, in site/")
    if "env" in step or "if" in step or step.get("continue-on-error") or "secrets." in json.dumps(step):
        found.append("the step has an environment, a condition, or lets a finding pass")
    if not steps[0].get("uses", "").startswith("actions/checkout@") or audits[0] < 1:
        found.append("the audit does not come after the checkout")
    if job.get("continue-on-error") or "permissions" in job or workflow["permissions"] != {"contents": "read"}:
        found.append("the job's permissions are not the workflow's read-only ones")
    if "gate" in workflow["jobs"] and "deps" not in needs(workflow["jobs"]["gate"]):
        found.append("the gate does not wait for the dependency audit")
    return found


def test_ci_audits_the_deploy_tools_npm_packages():
    workflow = load(CI)
    assert npm_audit_problems(workflow) == []
    assert planted(workflow, {
        "no npm audit step": lambda w: w["jobs"]["deps"]["steps"].pop(),
        "an audit that reads node_modules": lambda w: w["jobs"]["deps"]["steps"][-1].update({"run": "npm audit --audit-level=high"}),
        "an audit that passes a high finding": lambda w: w["jobs"]["deps"]["steps"][-1].update({"run": "npm audit --package-lock-only --audit-level=critical"}),
        "an audit in the wrong folder": lambda w: w["jobs"]["deps"]["steps"][-1].pop("working-directory"),
        "an audit that may fail": lambda w: w["jobs"]["deps"]["steps"][-1].update({"continue-on-error": True}),
        "write rights for the job": lambda w: w["jobs"]["deps"].update({"permissions": {"contents": "write"}}),
        "the gate not waiting for it": lambda w: w["jobs"]["gate"].update({"needs": ["scan", "tests"]}),
    }, npm_audit_problems) == 7


def test_the_site_workflow_uses_only_actions_pinned_like_the_others():
    """The same commit hash for the same action in every workflow (the pin test above says one version each), and no action but
    the five the site workflow needs."""
    pins: dict[str, set[str]] = {}
    for path in all_workflows():
        for line in path.read_text(encoding="utf-8").splitlines():
            found = USES.match(line)
            if found and "@" in found["what"]:
                action, sha = found["what"].split("@")
                pins.setdefault((path.name == "site.yml", action), set()).add(sha)
    in_site = {action: shas for (is_site, action), shas in pins.items() if is_site}
    elsewhere = {action: shas for (is_site, action), shas in pins.items() if not is_site}
    assert set(in_site) == {"actions/checkout", "actions/setup-python", "actions/setup-node", "actions/upload-artifact",
                            "actions/download-artifact"}
    for action, shas in in_site.items():
        if action in elsewhere:
            assert shas == elsewhere[action], action
    assert unpinned(SITE_WORKFLOW.read_text(encoding="utf-8")) == []


def attestation_problems(workflow: dict) -> list[str]:
    found = []
    build = workflow["jobs"]["build"]
    steps = steps_of(build)
    runs = [i for i, step in enumerate(steps) if step.get("run", "").strip() == BUILD_COMMAND]
    uploads = [i for i, step in enumerate(steps) if step.get("uses", "").startswith("actions/upload-artifact@")]
    if len(runs) != 1 or len(uploads) != 1 or not runs[0] < uploads[0]:
        return ["the build does not run site_build.py once, before it hands the folder on"]
    if steps[runs[0]].get("env", {}).get("GITHUB_TOKEN") != "${{ github.token }}":
        found.append("site_build.py gets no token, so it cannot download the release or verify its attestations")
    for step in steps:
        # (the head check's own script has `||` and `;` in its condition; its behaviour is run in the test of that step)
        text = "" if step.get("name") == HEAD_CHECK_NAME else step.get("run", "")
        if "if" in step or step.get("continue-on-error") or re.search(r"\|\||[;|&]|set \+e", text):
            found.append(f"a step can pass past a failure: {step.get('name', step.get('run', step.get('uses')))}")
    if "build" not in needs(workflow["jobs"]["upload"]):
        found.append("the upload does not wait for the build")
    if build.get("continue-on-error") or "if" in steps[uploads[0]]:
        found.append("the build can fail and still hand a folder on")
    return found


def test_deploy_verifies_the_installer_attestation(tmp_path):
    workflow = site()
    assert attestation_problems(workflow) == []
    assert planted(workflow, {
        "the verifying step is not run": lambda w: w["jobs"]["build"]["steps"].pop(2),
        "a failure is passed over": lambda w: w["jobs"]["build"]["steps"][2].update({"continue-on-error": True}),
        "a failure is hidden by a pipe": lambda w: w["jobs"]["build"]["steps"][2].update({"run": BUILD_COMMAND + " || true"}),
        "the folder is handed on first": lambda w: w["jobs"]["build"]["steps"].reverse(),
        "the folder is handed on when the build failed": lambda w: w["jobs"]["build"]["steps"][3].update({"if": "always()"}),
        "no token for the verification": lambda w: w["jobs"]["build"]["steps"][2].pop("env"),
        "the head check may fail": lambda w: w["jobs"]["build"]["steps"][1].update({"continue-on-error": True}),
        "the upload does not wait": lambda w: w["jobs"]["upload"].update({"needs": ["site-tests"]}),
    }, attestation_problems) == 8
    # The build command itself refuses, with a failing exit status and no output folder, when it cannot verify (here: a release is
    # named and no token is given, so nothing can be downloaded or attested); the deploy never gets a folder to take.
    site_copy = tmp_path / "site"
    out = tmp_path / "out" / "site"
    (site_copy / "download").mkdir(parents=True)
    (site_copy / "index.html").write_text("<!doctype html><title>MU-page</title>", encoding="utf-8")
    (site_copy / "release.json").write_text(json.dumps({"tag": "v0.2.0", "sha256": "a" * 64}), encoding="utf-8")
    environment = {key: value for key, value in os.environ.items() if key not in ("GITHUB_TOKEN", "GH_TOKEN")}
    done = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "site_build.py"), "--site", str(site_copy), "--out", str(out)],
                          capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL, env=environment)
    assert done.returncode == 1 and "no GitHub token" in done.stderr, (done.returncode, done.stderr)
    assert not out.exists() and (not out.parent.exists() or list(out.parent.iterdir()) == [])
    # The real checks (digest, both attestations, the statement) are the build's own, proved in test_site.py by
    # test_a_swapped_or_malformed_release_is_refused ("an attestation for another digest").
    assert "verify_attestations" in (ROOT / "scripts" / "site_build.py").read_text(encoding="utf-8")


def git_bash() -> str:
    """Git's own bash (on this laptop and on GitHub's Windows runners it sits beside git); never the WSL one in system32."""
    found = shutil.which("git")
    candidates = [Path(found).resolve().parent.parent / "bin" / "bash.exe"] if found else []
    candidates += [Path(p) / "bash.exe" for p in (r"C:\Program Files\Git\bin", r"C:\Program Files (x86)\Git\bin")]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    elsewhere = shutil.which("bash")
    assert elsewhere and "system32" not in elsewhere.lower() and "windowsapps" not in elsewhere.lower(), "Git's bash was not found"
    return elsewhere


def head_check_outcomes(run: str, folder: Path) -> dict[str, int]:
    """Runs the head-check script with a stand-in ``gh`` that answers what the case says, and returns each case's exit status."""
    fake = folder / "bin"
    fake.mkdir(parents=True, exist_ok=True)
    (fake / "gh").write_text('#!/bin/bash\nprintf "%s\\n" "$@" > "$FAKE_ARGS"\n[ -z "$FAKE_FAIL" ] || exit 4\nprintf "%s" "$FAKE_HEAD"\n',
                             encoding="utf-8", newline="\n")
    sha, other = "a" * 40, "b" * 40
    cases = {"the same commit": {"FAKE_HEAD": sha}, "another commit": {"FAKE_HEAD": other}, "an empty answer": {"FAKE_HEAD": ""},
             "gh fails": {"FAKE_HEAD": sha, "FAKE_FAIL": "1"}}
    results = {}
    for label, extra in cases.items():
        args = folder / f"args-{len(results)}.txt"
        environment = {key: value for key, value in os.environ.items() if key not in ("GITHUB_TOKEN", "GH_TOKEN")}
        environment.update({"PATH": f"{fake}{os.pathsep}{os.environ['PATH']}", "RUN_SHA": sha, "REPOSITORY": "MU-owner/MU-repo",
                            "FAKE_ARGS": str(args), "GH_TOKEN": "MU-token-x", **extra})
        done = subprocess.run([git_bash(), "-e", "-c", run], env=environment, capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL)
        results[label] = done.returncode
        if label == "the same commit":  # what is asked of GitHub: main's own ref in this repository
            assert args.read_text(encoding="utf-8").split() == ["api", "repos/MU-owner/MU-repo/git/ref/heads/main", "--jq", ".object.sha"]
    return results


def head_check_problems(run: str, folder: Path) -> list[str]:
    outcomes = head_check_outcomes(run, folder)
    right = {"the same commit": lambda code: code == 0, "another commit": lambda code: code == 1,
             "an empty answer": lambda code: code == 1, "gh fails": lambda code: code != 0}
    assert set(right) == set(outcomes)
    return [f"{label}: exit {outcomes[label]}" for label, ok in right.items() if not ok(outcomes[label])]


def test_the_build_refuses_unless_the_commit_is_still_the_head_of_main(tmp_path):
    """Task 8 fix round (review finding 1): a re-run of an old Site run builds that commit's release.json, which may name a release
    since withdrawn. The build job asks GitHub for main's head and fails unless it is this run's commit, before it builds anything."""
    workflow = site()
    steps = steps_of(workflow["jobs"]["build"])
    head = steps[step_index(workflow["jobs"]["build"], HEAD_CHECK_NAME)]
    assert steps.index(head) == 1 and steps[2]["run"].strip() == BUILD_COMMAND  # after the checkout, before the build
    assert head["env"] == HEAD_CHECK_ENV and "if" not in head and "continue-on-error" not in head
    assert head_check_problems(head["run"], tmp_path / "real") == []  # the real script
    # The check fires on a wrong result and the no-change case above does not: each fault leaves a case with the wrong exit status.
    faults = {
        "no comparison": head["run"].replace(' || [ "$head" != "$RUN_SHA" ]', ""),
        "the failure exits 0": head["run"].replace("exit 1", "exit 0"),
        "the comparison turned round": head["run"].replace('[ "$head" != "$RUN_SHA" ]', '[ "$head" = "$RUN_SHA" ]'),
    }
    for label, run in faults.items():
        assert run != head["run"], label
        assert head_check_problems(run, tmp_path / label.replace(" ", "-")), label
    assert len(faults) == 3
    # The upload job repeats the check right before the deploy (the approval can come days after the build job's check): the
    # same script, the same behaviour, and it is the step just before the one that sees the token.
    upload = steps_of(workflow["jobs"]["upload"])
    again = upload[step_index(workflow["jobs"]["upload"], HEAD_CHECK_NAME)]
    assert again["run"] == head["run"] and again["env"] == HEAD_CHECK_ENV and "if" not in again and "continue-on-error" not in again
    assert upload.index(again) == len(upload) - 2 and upload[-1]["run"].strip() == DEPLOY_COMMAND
    assert head_check_problems(again["run"], tmp_path / "again") == []
    assert head_check_problems(again["run"].replace("exit 1", "exit 0"), tmp_path / "again-broken")  # fires on a wrong result


# ---- the deploy tool is pinned exactly, with every package's hash --------------------------------------------------------------------------

WRANGLER_AT_LEAST = (4, 59, 1)  # fixes CVE-2026-0933 in `pages deploy`
WRANGLER_FIXES_WS = (4, 171, 0)  # the first wrangler whose own dependencies carry a ws without GHSA-37g9-w4hg-h9qr (npm audit, 2026-12-05)
WS_OVERRIDE = "8.23.0"  # the first ws with the fix (GitHub's advisory database); released 2026-11-12


def lock_problems(package: dict, lock: dict) -> list[str]:
    found = []
    wanted = package.get("dependencies", {}).get("wrangler", "")
    if not re.fullmatch(r"\d+\.\d+\.\d+", wanted) or tuple(int(p) for p in wanted.split(".")) < WRANGLER_AT_LEAST:
        found.append(f"wrangler is {wanted!r}, not an exact version of at least 4.59.1")
    if set(package.get("dependencies", {})) != {"wrangler"} or package.get("devDependencies") or package.get("scripts"):
        found.append("package.json holds more than the one pinned tool, or a script")
    if lock.get("lockfileVersion") != 3:
        found.append("the lockfile is not version 3")
    packages = lock.get("packages", {})
    # `ws` (a dependency of wrangler's local simulator) below 8.23.0 has GHSA-37g9-w4hg-h9qr; wrangler fixes it from 4.171.0. Until
    # the pin moves there, the override holds it at 8.23.0 (released 2026-11-12) and the lock must carry it; from 4.171.0 it goes.
    tuple_wanted = tuple(int(p) for p in wanted.split(".")) if re.fullmatch(r"\d+\.\d+\.\d+", wanted) else (0, 0, 0)
    if tuple_wanted < WRANGLER_FIXES_WS:
        if package.get("overrides") != {"ws": WS_OVERRIDE} or packages.get("node_modules/ws", {}).get("version") != WS_OVERRIDE:
            found.append(f"wrangler {wanted} brings a vulnerable ws: package.json must override ws to {WS_OVERRIDE} and the lock must hold it")
    elif "overrides" in package:
        found.append("wrangler has moved past the ws fix: remove the override")
    if packages.get("", {}).get("dependencies") != package.get("dependencies"):
        found.append("the lockfile's root does not match package.json")
    if packages.get("node_modules/wrangler", {}).get("version") != wanted:
        found.append("the locked wrangler is not the pinned one")
    entries = {path: entry for path, entry in packages.items() if path}
    if len(entries) < 50:
        found.append(f"the lockfile lists only {len(entries)} packages")
    for path, entry in entries.items():
        if not str(entry.get("integrity", "")).startswith("sha512-") or not str(entry.get("resolved", "")).startswith("https://registry.npmjs.org/"):
            found.append(f"{path} has no sha512 hash or is not from the npm registry")
    return found


def test_wrangler_is_pinned_exactly_in_the_lockfile():
    package = json.loads((SITE_FOLDER / "package.json").read_text(encoding="utf-8"))
    lock = json.loads((SITE_FOLDER / "package-lock.json").read_text(encoding="utf-8"))
    assert lock_problems(package, lock) == []
    assert package["private"] is True
    broken = {
        "a range": lambda p, k: p["dependencies"].update({"wrangler": "^4.166.0"}),
        "too old": lambda p, k: p["dependencies"].update({"wrangler": "4.59.0"}),
        "another package": lambda p, k: p["dependencies"].update({"left-pad": "1.3.0"}),
        "a script": lambda p, k: p.update({"scripts": {"postinstall": "node x.js"}}),
        "a lock for another version": lambda p, k: k["packages"]["node_modules/wrangler"].update({"version": "4.166.1"}),
        "a package without its hash": lambda p, k: k["packages"]["node_modules/ws"].pop("integrity"),
        "a package from another place": lambda p, k: k["packages"]["node_modules/ws"].update({"resolved": "https://example.invalid/ws.tgz"}),
        "an empty lock": lambda p, k: k.update({"packages": {}}),
        "no ws override while wrangler is below the fix": lambda p, k: p.pop("overrides"),
        "another ws override": lambda p, k: p["overrides"].update({"ws": "8.22.2"}),
        "the old ws in the lock": lambda p, k: k["packages"]["node_modules/ws"].update({"version": "8.21.0"}),
        "the override left after wrangler moved past the fix": lambda p, k: (
            p["dependencies"].update({"wrangler": "4.171.0"}), k["packages"]["node_modules/wrangler"].update({"version": "4.171.0"})),
    }
    for label, change in broken.items():
        bad_package, bad_lock = copy.deepcopy(package), copy.deepcopy(lock)
        change(bad_package, bad_lock)
        assert lock_problems(bad_package, bad_lock), label
    assert len(broken) == 12
    assert package["overrides"] == {"ws": WS_OVERRIDE}  # present today: wrangler 4.166.0 is below the fix
    assert len([p for p in lock["packages"] if p]) >= 50  # the check above counts what it read
