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
SHIP = WORKFLOWS / "ship.yml"
SITE_WORKFLOW = WORKFLOWS / "site.yml"
SITE_FOLDER = ROOT / "site"
GUARD_PATH = "scripts/release_guard.py"
REUSABLE = "./.github/workflows/build-installer.yml"
# The folder the first release job fills and keeps as the one artifact: the guard and, beside it, the release notes.
KEPT_FOLDER = "${{ runner.temp }}/release-guard"
NOTES_FILE = KEPT_FOLDER + "/release-notes.md"
RELEASE_JOBS = ["authorize", "build", "inspect", "attest", "draft", "publish", "site"]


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
    assert {path.name for path in found} >= {"ci.yml", "build-installer.yml", "release.yml", "ship.yml", "site.yml"}
    return found


# ---- the workflow starts by hand, on main, with the guard first -------------------------------------------------------------------

def test_the_release_workflow_starts_only_by_hand_and_authorize_comes_first():
    workflow = load(RELEASE)
    assert list(triggers(workflow)) == ["workflow_dispatch"]  # no push, tag, schedule or pull request can start a release
    inputs = triggers(workflow)["workflow_dispatch"]["inputs"]
    # The tag's name and the commit it is to name: `ship` gives both, and so does a person starting it by hand.
    assert list(inputs) == ["tag", "source"]
    assert all(inputs[name]["required"] is True and inputs[name]["type"] == "string" for name in inputs)
    jobs = workflow["jobs"]
    assert list(jobs) == RELEASE_JOBS
    assert needs(jobs["authorize"]) == set()
    assert needs(jobs["build"]) == {"authorize"}
    assert needs(jobs["inspect"]) == {"authorize", "build"}
    assert needs(jobs["attest"]) == {"authorize", "build", "inspect"}
    assert needs(jobs["draft"]) == {"authorize", "build", "inspect", "attest"}
    assert needs(jobs["publish"]) == {"authorize", "build", "inspect", "attest", "draft"}
    assert needs(jobs["site"]) == {"authorize", "publish"}
    # Only `publish` can be skipped (by the switch and by a tag that was already there); `site` follows it. No job can be skipped
    # past the guard: every job after the first needs it, and none names a status function.
    assert [name for name, job in jobs.items() if "if" in job] == ["publish"]
    authorize = jobs["authorize"]
    checkouts = [step for step in steps_of(authorize) if step.get("uses", "").startswith("actions/checkout@")]
    assert len(checkouts) == 1
    # The workflow's own commit (main's, when started on main), with all history so the guard can tell what is on main.
    assert checkouts[0]["with"] == {"ref": "${{ github.sha }}", "fetch-depth": 0, "persist-credentials": False}
    (guard_step,) = [step for step in steps_of(authorize) if "authorize" in step.get("run", "")]
    assert guard_step["run"] == f"python {GUARD_PATH} authorize"
    assert guard_step["env"] == {"TAG": "${{ inputs.tag }}", "SOURCE": "${{ inputs.source }}", "GITHUB_TOKEN": "${{ github.token }}",
                                 "NOTES_FILE": NOTES_FILE}
    assert guard_step["id"] == "guard" and "${{" not in guard_step["run"]
    # The tag's text is typed by a person: it reaches code only as an environment variable, and only the guard reads it. The same
    # goes for the commit (typed by a person or given by `ship`).
    assert count_in(jobs, "inputs.tag") == 1 and count_in(jobs, "inputs.source") == 1
    assert count_in(workflow["concurrency"], "inputs.tag") == 1 and count_in(workflow["concurrency"], "inputs.source") == 0
    # The run is titled by its tag, which is how `ship` and a person find out that a release for it is already running.
    assert workflow["run-name"] == "Release ${{ inputs.tag }}"
    assert "github.event.inputs" not in RELEASE.read_text(encoding="utf-8")
    assert "github.ref_name" not in RELEASE.read_text(encoding="utf-8")


def test_later_jobs_get_the_peeled_sha_not_the_tag():
    jobs = jobs_of(RELEASE)
    outputs = jobs["authorize"]["outputs"]
    assert outputs == {"tag": "${{ steps.guard.outputs.tag }}", "source": "${{ steps.guard.outputs.source }}",
                       "version": "${{ steps.guard.outputs.version }}", "tag-existed": "${{ steps.guard.outputs.tag-existed }}",
                       "guard-sha256": "${{ steps.fingerprint.outputs.sha256 }}",
                       "notes-sha256": "${{ steps.fingerprint.outputs.notes-sha256 }}"}
    assert jobs["build"]["uses"] == REUSABLE
    # The commit, never the tag's name; and the release always runs the step back and always needs a published release to upgrade
    # from (a literal true each, not an expression).
    assert jobs["build"]["with"] == {"source": "${{ needs.authorize.outputs.source }}", "step_back": True, "require_previous": True}
    # No later job fetches or names anything by the tag: no checkout, no ref, only the guard's own outputs.
    text = RELEASE.read_text(encoding="utf-8")
    assert "refs/tags" not in text and "git fetch" not in text and "git checkout" not in text
    later = {name: job for name, job in jobs.items() if name != "authorize"}
    assert len(later) == 6 and all(count_in(job, "inputs.") == 0 for job in later.values())
    # What each later job takes from the guard is a named output of the first job (never a re-reading of the input).
    used = set(re.findall(r"needs\.authorize\.outputs\.([a-z0-9-]+)", json.dumps(later)))
    assert used == {"source", "tag", "version", "tag-existed", "guard-sha256", "notes-sha256"}, used
    # The first job's source output is the guard's: a full commit hash (the unit tests prove the guard checks it).
    for name in ("attest", "draft", "publish"):
        source_uses = re.findall(r"\$\{\{\s*([^}]*source[^}]*)\}\}", json.dumps(jobs[name]))
        assert source_uses and all(use.strip() == "needs.authorize.outputs.source" for use in source_uses), (name, source_uses)


# ---- permissions -------------------------------------------------------------------------------------------------------------------

def test_jobs_hold_only_their_own_permissions():
    workflow = load(RELEASE)
    jobs = workflow["jobs"]
    assert workflow["permissions"] == {}  # the top level grants nothing
    # The build reads the published release's attestations (`gh attestation verify`), and nothing more than that is new.
    expected = {"authorize": {"contents": "read", "actions": "read"}, "build": {"contents": "read", "attestations": "read"}, "inspect": {},
                "attest": {"id-token": "write", "attestations": "write"}, "draft": {"contents": "write"},
                # publish writes the release (and reads the run's earlier attempts and the statements); site only starts a workflow
                "publish": {"contents": "write", "attestations": "read", "actions": "read"}, "site": {"actions": "write"}}
    assert {name: job["permissions"] for name, job in jobs.items()} == expected  # every job says its own, none is left to a default
    writers = {name for name, job in jobs.items() if "write" in json.dumps(job["permissions"])}
    assert writers == {"attest", "draft", "publish", "site"}
    # The jobs that sign and publish have no checkout and no copy of the repository's code: they run the guard file the first
    # job kept, after checking its digest.
    for name in ("attest", "draft", "inspect", "publish", "site"):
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
    # The write token is handed to the draft job's own steps only (the tag, the draft and its clean-up), as environment of the step
    # that runs the guard.
    draft = jobs["draft"]
    holders = [step["name"] for step in steps_of(draft) if "github.token" in json.dumps(step)]
    assert len(holders) == 3 and all(("draft" in name.lower() or "tag" in name.lower()) for name in holders), holders
    assert all(step["run"].startswith('python3 "$GUARD" ') for step in steps_of(draft) if "github.token" in json.dumps(step))
    # Everywhere else it is in one step of one job: the first job's read-only guard run, the publish step (as `GITHUB_TOKEN` and, for
    # gh, `GH_TOKEN`: the same token twice), and the site job's one start.
    holders_elsewhere = {name: [s.get("name") for s in steps_of(job) if "github.token" in json.dumps(s)] for name, job in jobs.items()
                         if name not in ("draft", "build")}
    assert {n: len(h) for n, h in holders_elsewhere.items() if h} == {"authorize": 1, "publish": 1, "site": 1}, holders_elsewhere
    assert count_in(jobs["publish"], "github.token") == 2 and count_in(jobs["site"], "github.token") == 1
    assert count_in({n: j for n, j in jobs.items() if n not in ("draft", "publish", "site")}, "github.token") == 1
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
    # `publish` holds the write token and `site` the right to start workflows: neither hands them to an action.
    assert receivers(jobs["publish"], set()) == [] and receivers(jobs["site"], set()) == []
    counted = sum(1 for name in ("draft", "attest", "publish", "site") for step in steps_of(jobs[name]) if "uses" in step)
    assert counted == 8  # draft: two downloads; attest: two downloads and the two attestations; publish and site: one download each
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
    for name in ("draft", "attest", "publish", "site"):
        assert not [s for s in steps_of(jobs[name]) if s.get("uses", "").startswith("actions/setup-python@")], name
        runs = [t for t in run_texts(jobs[name]) if "release_guard" not in t and "$GUARD" in t and "sha256sum" not in t]
        assert runs and all(t.startswith('python3 "$GUARD" ') for t in runs), (name, runs)
        assert not [t for t in run_texts(jobs[name]) if re.search(r"(?<![\w-])python(?!3)\b", t)], name


def test_attest_draft_and_publish_run_in_the_release_environment():
    jobs = jobs_of(RELEASE)
    assert jobs["attest"]["environment"] == "release" and jobs["draft"]["environment"] == "release"
    assert jobs["publish"]["environment"] == "release"
    others = [(path.name, name) for path in all_workflows() for name, job in load(path)["jobs"].items()
              if "environment" in job and not (path == RELEASE and name in ("attest", "draft", "publish"))
              and not (path == SITE_WORKFLOW and name == "upload")]
    assert others == []  # the release environment guards exactly the three jobs that sign, write and publish; `site` the one upload
    for name in ("authorize", "inspect", "build", "site"):
        assert "environment" not in jobs[name], name
    # The draft job makes a draft and a pre-release and publishes nothing: only the one `publish` job does, through the guard's
    # one call (no `gh release` anywhere, and the call that says "never the latest" is the guard's, in one place).
    text = RELEASE.read_text(encoding="utf-8")
    assert "gh release" not in text and "make_latest" not in text and "publish" not in " ".join(run_texts(jobs["draft"])).lower()
    assert [name for name, job in jobs.items() if any('"$GUARD" publish' in t for t in run_texts(job))] == ["publish"]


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
             "github.workflow": "workflow", "vars.SITE_DEPLOY": "site_deploy", "vars.RELEASE_ON_MERGE": "release_on_merge",
             "needs.authorize.outputs.tag-existed": "tag_existed", "github.repository": "repository",
             "github.event.workflow_run.event": "run_event", "github.event.workflow_run.conclusion": "run_conclusion",
             "github.event.workflow_run.head_branch": "run_branch",
             "github.event.workflow_run.head_repository.full_name": "run_head_repository"}
    python = re.sub(r"startsWith\(\s*github\.ref\s*,\s*('[^']*')\s*\)", r"ref.startswith(\1)", text)
    for source, name in sorted(names.items(), key=lambda pair: -len(pair[0])):  # the longest first: no name eats part of another
        python = python.replace(source, name)
    python = python.replace("&&", " and ").replace("||", " or ").replace("!", " not ").replace(" not =", " !=")
    assert re.fullmatch(r"[\w\s.'()=!/,-]+", python), python
    return eval(python, {"__builtins__": {}}, {"event_name": "", "ref": "", "base_ref": "", "run_id": "0", "workflow": "CI",
                                                           "site_deploy": "", "release_on_merge": "", "tag_existed": "",
                                                           "repository": "MU-owner/MU-repo", "run_event": "", "run_conclusion": "",
                                                           "run_branch": "", "run_head_repository": "", **context})  # noqa: S307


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
    # One artifact holds the guard and, beside it, the release notes (the folder the guard wrote the notes into and the digest step
    # copied the guard into), so both sit at the artifact's root and a later job finds the guard where it looked before.
    assert keep["uses"].startswith("actions/upload-artifact@") and keep["with"]["path"] == KEPT_FOLDER
    assert keep["with"]["name"] == "release-guard" and keep["with"]["if-no-files-found"] == "error" and keep["with"]["retention-days"] == 7
    assert steps_of(authorize)[step_index(authorize, "Check the tag")]["env"]["NOTES_FILE"] == NOTES_FILE
    assert "release_guard.py" in fingerprint["run"] and 'cp scripts/release_guard.py "$RUNNER_TEMP/release-guard/release_guard.py"' in fingerprint["run"]
    assert "notes-sha256=" in fingerprint["run"] and "release-notes.md" in fingerprint["run"]
    # The digest is taken after the guard ran and before it is kept: the file kept is the file that ran.
    assert step_index(authorize, "Check the tag") < step_index(authorize, "Take the guard's digest") < step_index(authorize, "Keep the guard")
    for name in ("inspect", "attest", "draft", "publish", "site"):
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
        # The gate's name is an expression (a branch's own push run calls it something else, below); the guard looks for main's push
        # run, so the name read here is the one that run gets.
        name = evaluate(job["name"], event_name="push", ref="refs/heads/main") if "${{" in job["name"] else job["name"]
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
    # The draft's text is the notes the first job wrote, checked against the digest it gave before they are used, and the draft's id
    # goes on to the job that publishes it.
    notes_check = steps[step_index(draft, "Check the notes are the file the first job wrote")]
    assert notes_check["env"] == {"NOTES": "${{ runner.temp }}/guard/release-notes.md",
                                  "NOTES_SHA256": "${{ needs.authorize.outputs.notes-sha256 }}"}
    assert "sha256sum --check --strict" in notes_check["run"]
    assert make["env"]["NOTES_FILE"] == notes_check["env"]["NOTES"]
    assert steps.index(notes_check) < steps.index(make) and steps.index(notes_check) > step_index(draft, "Check the guard is the file")
    assert draft["outputs"] == {"draft-id": "${{ steps.draft.outputs.draft-id }}",
                                "draft-attempt": "${{ steps.draft.outputs.draft-attempt }}"} and make["id"] == "draft"
    assert draft["name"] == guard().DRAFT_JOB_NAME  # the name the guard looks for in other runs and earlier attempts
    assert "bundles" not in json.dumps(draft).lower()  # the installer and its sidecar are the draft's two files
    attest = jobs["attest"]
    assert [s["uses"].split("@")[0] for s in steps_of(attest) if "uses" in s].count("actions/attest") == 2


# ---- the one-click release: ship.yml, and the jobs after the draft ------------------------------------------------------------------
#
# Each rule is a function that returns what is wrong with a parsed workflow; a test shows it returns nothing for the real file and
# something for each planted fault, and counts the faults (a check that stopped looking would fail the test, not pass it).

WAKING_FACTS = {"RUN_EVENT": "${{ github.event.workflow_run.event }}", "RUN_CONCLUSION": "${{ github.event.workflow_run.conclusion }}",
                "RUN_STATUS": "${{ github.event.workflow_run.status }}", "RUN_BRANCH": "${{ github.event.workflow_run.head_branch }}",
                "RUN_SHA": "${{ github.event.workflow_run.head_sha }}",
                "RUN_HEAD_REPOSITORY": "${{ github.event.workflow_run.head_repository.full_name }}",
                "RUN_REPOSITORY": "${{ github.event.workflow_run.repository.full_name }}",
                "RUN_WORKFLOW_PATH": "${{ github.event.workflow_run.path }}"}
SHIP_ENV = {"GITHUB_TOKEN": "${{ github.token }}", "RELEASE_ON_MERGE": "${{ vars.RELEASE_ON_MERGE }}", **WAKING_FACTS}
SHIP_COMMAND = "python3 scripts/release_guard.py ship"
SHIP_CHECKOUT = {"ref": "main", "fetch-depth": 0, "persist-credentials": False}
# The facts the job's own condition may save a start on; the guard checks every one of them again.
SHIP_RIGHT = {"release_on_merge": "on", "run_event": "push", "run_conclusion": "success", "run_branch": "main",
              "run_head_repository": "MU-owner/MU-repo"}
SHIP_WRONG = {"release_on_merge": "off", "run_event": "pull_request", "run_conclusion": "failure", "run_branch": "side",
              "run_head_repository": "MU-fork/MU-repo"}


def ship() -> dict:
    return load(SHIP)


def ship_problems(workflow: dict) -> list[str]:
    found = []
    if triggers(workflow) != {"workflow_run": {"workflows": ["CI"], "types": ["completed"]}}:
        found.append(f"it wakes on {triggers(workflow)}")
    if workflow.get("permissions") != {}:
        found.append("the top level grants something, or says nothing")
    jobs = workflow["jobs"]
    if list(jobs) != ["ship"]:
        return found + [f"the jobs are {list(jobs)}"]
    job = jobs["ship"]
    if job.get("permissions") != {"actions": "write", "contents": "read"}:
        found.append(f"the job's rights are {job.get('permissions')}")
    if "environment" in job or "continue-on-error" in job or "uses" in job or "needs" in job or "env" in job or "concurrency" in job:
        found.append("the job has an environment, lets a failure pass, calls another workflow, waits, shares an environment or a group")
    steps = steps_of(job)
    if len(steps) != 2:
        return found + [f"the job has {len(steps)} steps, expected the checkout and the guard"]
    checkout, run = steps
    if not checkout.get("uses", "").startswith("actions/checkout@") or checkout.get("with") != SHIP_CHECKOUT:
        found.append("the first step is not the checkout of main, with full history and no kept credentials")
    if run.get("run", "").strip() != SHIP_COMMAND or run.get("env") != SHIP_ENV or "if" in run or run.get("continue-on-error"):
        found.append("the second step is not the guard's `ship`, with the token, the switch and the run's facts as environment")
    if [s for s in steps if "uses" in s and not s["uses"].startswith("actions/checkout@")] or "setup-python" in json.dumps(steps):
        found.append("an action other than the checkout is used (it would be handed the token that starts workflows)")
    if "${{" in run.get("run", ""):
        found.append("text from the event is in the command line")
    if "github.event" in json.dumps([checkout, run.get("run"), job.get("name")]):
        found.append("the event's text is used outside the step's environment and the job's condition")
    if "secrets." in json.dumps(workflow):
        found.append("a secret is named")
    return found


def test_ship_wakes_on_ci_and_holds_only_the_right_to_start_workflows():
    workflow = ship()
    assert ship_problems(workflow) == []
    assert planted(workflow, {
        "a push trigger": lambda w: triggers(w).update({"push": {"branches": ["main"]}}),
        "a pull request trigger": lambda w: triggers(w).update({"pull_request": None}),
        "another workflow named": lambda w: triggers(w)["workflow_run"].update({"workflows": ["CI", "Site"]}),
        "a type that wakes before CI ends": lambda w: triggers(w)["workflow_run"].update({"types": ["completed", "requested"]}),
        "a start by hand": lambda w: triggers(w).update({"workflow_dispatch": None}),
        "write to the contents": lambda w: w["jobs"]["ship"]["permissions"].update({"contents": "write"}),
        "a right to write releases and tags beside it": lambda w: w["jobs"]["ship"]["permissions"].update({"id-token": "write"}),
        "no read of the contents": lambda w: w["jobs"]["ship"]["permissions"].pop("contents"),
        "rights at the top": lambda w: w.update({"permissions": {"actions": "write"}}),
        "no top-level permissions": lambda w: w.pop("permissions"),
        "a second job": lambda w: w["jobs"].update({"extra": {"runs-on": "ubuntu-24.04", "steps": [{"run": "true"}]}}),
        "an environment": lambda w: w["jobs"]["ship"].update({"environment": "release"}),
        "a failure that passes": lambda w: w["jobs"]["ship"]["steps"][1].update({"continue-on-error": True}),
        "setup-python (it receives the token)": lambda w: w["jobs"]["ship"]["steps"].insert(1, {"uses": "actions/setup-python@" + "0" * 40}),
        "a step that builds": lambda w: w["jobs"]["ship"]["steps"].append({"run": "python scripts/check.py"}),
        "the event's text in the command": lambda w: w["jobs"]["ship"]["steps"][1].update(
            {"run": SHIP_COMMAND + " ${{ github.event.workflow_run.head_branch }}"}),
        "another command": lambda w: w["jobs"]["ship"]["steps"][1].update({"run": "python3 scripts/release_guard.py authorize"}),
        "the token left out": lambda w: w["jobs"]["ship"]["steps"][1]["env"].pop("GITHUB_TOKEN"),
        "the switch left out": lambda w: w["jobs"]["ship"]["steps"][1]["env"].pop("RELEASE_ON_MERGE"),
        "a fact left out": lambda w: w["jobs"]["ship"]["steps"][1]["env"].pop("RUN_HEAD_REPOSITORY"),
        "a fact taken from another field": lambda w: w["jobs"]["ship"]["steps"][1]["env"].update({"RUN_BRANCH": "${{ github.ref_name }}"}),
        "a secret": lambda w: w["jobs"]["ship"]["steps"][1]["env"].update({"X": "${{ secrets.X }}"}),
    }, ship_problems) == 22
    # It builds nothing, tags nothing and publishes nothing: it can only start the release workflow.
    text = SHIP.read_text(encoding="utf-8")
    assert "make-tag" not in text and "publish" not in " ".join(run_texts(workflow["jobs"]["ship"])) and "gh release" not in text
    assert workflow["jobs"]["ship"]["timeout-minutes"] == 10 and workflow["jobs"]["ship"]["runs-on"] == "ubuntu-24.04"


def waking_commit_problems(workflow: dict) -> list[str]:
    """The commit that woke the workflow is a value for the guard to judge, and never something that is checked out."""
    found = []
    text = json.dumps(workflow)
    for job in workflow["jobs"].values():
        for step in steps_of(job):
            if step.get("uses", "").startswith("actions/checkout@") and step.get("with") != SHIP_CHECKOUT:
                found.append(f"a checkout that is not main's own: {step.get('with')}")
            if "run" in step and "${{" in step["run"]:
                found.append("event text is in a command line")
    if text.count("workflow_run.head_sha") != 1 or workflow["jobs"]["ship"]["steps"][-1]["env"].get("RUN_SHA") != WAKING_FACTS["RUN_SHA"]:
        found.append("the waking commit is used anywhere but the guard's one environment variable")
    if len([s for job in workflow["jobs"].values() for s in steps_of(job) if s.get("uses", "").startswith("actions/checkout@")]) != 1:
        found.append("there is not exactly one checkout")
    if re.search(r"head_sha|pull_request|refs/pull", " ".join(job.get("if", "") for job in workflow["jobs"].values())):
        found.append("the condition reads the commit or a pull request")
    return found


def test_ship_never_checks_out_the_commit_that_woke_it():
    """`workflow_run` also wakes for a pull request, a fork's included, with this repository's rights. The commit it names is a
    stranger's until the guard has judged it, so nothing here fetches or runs it: main is checked out by name, and the commit is
    read as text."""
    workflow = ship()
    assert waking_commit_problems(workflow) == []
    (checkout,) = [s for s in steps_of(workflow["jobs"]["ship"]) if s.get("uses", "").startswith("actions/checkout@")]
    assert checkout["with"] == SHIP_CHECKOUT and "workflow_run" not in json.dumps(checkout)
    assert planted(workflow, {
        "the waking commit checked out": lambda w: w["jobs"]["ship"]["steps"][0]["with"].update({"ref": "${{ github.event.workflow_run.head_sha }}"}),
        "the waking branch checked out": lambda w: w["jobs"]["ship"]["steps"][0]["with"].update({"ref": "${{ github.event.workflow_run.head_branch }}"}),
        "the run's own commit checked out": lambda w: w["jobs"]["ship"]["steps"][0]["with"].update({"ref": "${{ github.sha }}"}),
        "the head repository checked out": lambda w: w["jobs"]["ship"]["steps"][0]["with"].update(
            {"repository": "${{ github.event.workflow_run.head_repository.full_name }}"}),
        "a shallow checkout": lambda w: w["jobs"]["ship"]["steps"][0]["with"].update({"fetch-depth": 1}),
        "credentials kept": lambda w: w["jobs"]["ship"]["steps"][0]["with"].update({"persist-credentials": True}),
        "a second checkout of the waking commit": lambda w: w["jobs"]["ship"]["steps"].insert(
            1, {"uses": "actions/checkout@" + "0" * 40, "with": {"ref": "${{ github.event.workflow_run.head_sha }}"}}),
        "the commit in the command line": lambda w: w["jobs"]["ship"]["steps"][-1].update(
            {"run": SHIP_COMMAND + " ${{ github.event.workflow_run.head_sha }}"}),
        "the commit in the condition": lambda w: w["jobs"]["ship"].update({"if": "github.event.workflow_run.head_sha != ''"}),
        "the commit twice": lambda w: w["jobs"]["ship"]["steps"][-1]["env"].update({"ALSO": "${{ github.event.workflow_run.head_sha }}"}),
        "the commit not handed on": lambda w: w["jobs"]["ship"]["steps"][-1]["env"].pop("RUN_SHA"),
        "no checkout at all": lambda w: w["jobs"]["ship"]["steps"].pop(0),
    }, waking_commit_problems) == 12


def ship_condition_problems(workflow: dict) -> list[str]:
    condition = workflow["jobs"]["ship"].get("if", "")
    if not condition:
        return ["the job has no condition"]
    if any(status in condition for status in STATUS_FUNCTIONS):
        return ["the condition names a status function"]
    found = []
    # The condition is a saving (the guard decides again from the same facts): each fact, wrong alone, stops the job; all right runs it.
    if bool(evaluate(condition, **SHIP_RIGHT)) is not True:
        found.append("the right facts do not run the job")
    for name, wrong in SHIP_WRONG.items():
        if bool(evaluate(condition, **{**SHIP_RIGHT, name: wrong})):
            found.append(f"the job runs with {name} {wrong!r}")
    for value in ("", "true", "1", "yes", "on "):
        if bool(evaluate(condition, **{**SHIP_RIGHT, "release_on_merge": value})):
            found.append(f"the job runs with the switch {value!r}")
    return found


def publish_condition_problems(workflow: dict) -> list[str]:
    condition = workflow["jobs"]["publish"].get("if", "")
    if not condition:
        return ["the job has no condition"]
    if any(status in condition for status in STATUS_FUNCTIONS):
        return ["the condition names a status function, so a failed job could be skipped past"]
    found = []
    for switch, existed, expected in (("on", "false", True), ("on", "true", False), ("on", "", False), ("on", "maybe", False),
                                      ("", "false", False), ("off", "false", False), ("true", "false", False), ("1", "false", False),
                                      ("yes", "false", False), ("on ", "false", False), ("off", "true", False)):
        if bool(evaluate(condition, release_on_merge=switch, tag_existed=existed)) is not expected:
            found.append(f"switch {switch!r} and tag-existed {existed!r} give {not expected}")
    return found


def switch_problems(workflow: dict, release: dict) -> list[str]:
    found = ship_condition_problems(workflow) + publish_condition_problems(release)
    # Nothing but those two jobs reads the switch: the draft is made whether it is on or not.
    others = {name: job for name, job in release["jobs"].items() if name != "publish"}
    if count_in(others, "RELEASE_ON_MERGE"):
        found.append("a release job other than publish reads the switch")
    for other in (CI, SITE_WORKFLOW, BUILD):
        if "RELEASE_ON_MERGE" in other.read_text(encoding="utf-8"):
            found.append(f"{other.name} reads the switch")
    return found


def test_ship_and_publish_are_off_unless_the_switch_is_on():
    """Anything but `on` (or no variable at all): `ship` does nothing and a release started by hand stops at the draft. GitHub
    compares strings without regard to case, so the job conditions also pass for `ON`; the guard checks the exact word again and
    refuses there (its tests prove it), so a differently-cased value never publishes."""
    workflow, release = ship(), load(RELEASE)
    assert switch_problems(workflow, release) == []
    assert when(workflow["jobs"]["ship"], **SHIP_RIGHT) is True and when(workflow["jobs"]["ship"], **{**SHIP_RIGHT, "release_on_merge": ""}) is False
    assert when(release["jobs"]["publish"], release_on_merge="on", tag_existed="false") is True
    assert when(release["jobs"]["publish"], release_on_merge="", tag_existed="false") is False  # no variable: today's state

    def both(change_ship=None, change_release=None):
        broken_ship, broken_release = copy.deepcopy(workflow), copy.deepcopy(release)
        (change_ship or (lambda w: None))(broken_ship)
        (change_release or (lambda w: None))(broken_release)
        return switch_problems(broken_ship, broken_release)

    faults = {
        "no condition on ship": both(lambda w: w["jobs"]["ship"].pop("if")),
        "no condition on publish": both(change_release=lambda w: w["jobs"]["publish"].pop("if")),
        "ship waits for off": both(lambda w: w["jobs"]["ship"].update({"if": w["jobs"]["ship"]["if"].replace("'on'", "'off'")})),
        "publish waits for off": both(change_release=lambda w: w["jobs"]["publish"].update({"if": w["jobs"]["publish"]["if"].replace("'on'", "'off'")})),
        "ship: or instead of and": both(lambda w: w["jobs"]["ship"].update({"if": w["jobs"]["ship"]["if"].replace("&&", "||", 1)})),
        "publish: or instead of and": both(change_release=lambda w: w["jobs"]["publish"].update({"if": w["jobs"]["publish"]["if"].replace("&&", "||")})),
        "ship: always() in front": both(lambda w: w["jobs"]["ship"].update({"if": "always() && " + w["jobs"]["ship"]["if"]})),
        "publish: always() in front": both(change_release=lambda w: w["jobs"]["publish"].update({"if": "always() && " + w["jobs"]["publish"]["if"]})),
        "publish: failure() in it": both(change_release=lambda w: w["jobs"]["publish"].update({"if": w["jobs"]["publish"]["if"] + " && !failure()"})),
        "ship: a fact left out": both(lambda w: w["jobs"]["ship"].update({"if": "vars.RELEASE_ON_MERGE == 'on'"})),
        "ship: the repository left out": both(lambda w: w["jobs"]["ship"].update(
            {"if": w["jobs"]["ship"]["if"].replace(" && github.event.workflow_run.head_repository.full_name == github.repository", "")})),
        "the draft job reads the switch": both(change_release=lambda w: w["jobs"]["draft"]["steps"][0].update({"if": "vars.RELEASE_ON_MERGE == 'on'"})),
    }
    for label, problems in faults.items():
        assert problems, f"the check did not notice: {label}"
    assert len(faults) == 12
    # The condition is a saving only: the guard's `ship` and `publish` check the switch and every fact again from their environment.
    assert "RELEASE_ON_MERGE" in workflow["jobs"]["ship"]["steps"][-1]["env"]
    assert "RELEASE_ON_MERGE" in release["jobs"]["publish"]["steps"][-1]["env"]


def tag_order_problems(workflow: dict) -> list[str]:
    found = []
    jobs = workflow["jobs"]
    makers = [(name, i) for name, job in jobs.items() for i, step in enumerate(job.get("steps", [])) if "make-tag" in step.get("run", "")]
    if len(makers) != 1 or makers[0][0] != "draft":
        found.append(f"the tag is made at {makers}, expected exactly one step, in the draft job")
    else:
        draft = jobs["draft"]
        steps = steps_of(draft)
        at = makers[0][1]
        if not {"authorize", "build", "inspect", "attest"} <= needs(draft):
            found.append("the draft job does not wait for the build, the inspection and the statements")
        for fragment in ("Check the guard is the file", "Check the notes are the file", "Check the installer is the file"):
            if step_index(draft, fragment) > at:
                found.append(f"the tag is made before: {fragment}")
        drafts = [i for i, step in enumerate(steps) if '"$GUARD" draft' in step.get("run", "")]
        if len(drafts) != 1 or drafts[0] < at:
            found.append("the draft is not made after the tag")
        if "if" in steps[at] or steps[at].get("continue-on-error"):
            found.append("the tag step can be skipped past or let fail")
        if steps[at].get("env", {}).get("GITHUB_TOKEN") != "${{ github.token }}" or steps[at].get("env", {}).get("SOURCE") != "${{ needs.authorize.outputs.source }}":
            found.append("the tag step does not take the commit from the guard's output")
        attest = jobs["attest"]
        if "check-bundles" not in steps_of(attest)[-1].get("run", "") or "attest" not in needs(draft):
            found.append("the statements are not checked before the draft job")
    if re.search(r"git tag|git push|git/refs|gh api|gh release|refs/tags/", json.dumps(workflow)):
        found.append("a tag or a release is made by a command of the workflow's own")
    return found


def test_the_tag_is_made_only_after_the_statements():
    """A tag can never be moved or deleted, so it is made last: after the build, the inspection and both signed statements, by the
    draft job, with the guard, just before the draft."""
    workflow = load(RELEASE)
    assert tag_order_problems(workflow) == []
    jobs = workflow["jobs"]
    draft = jobs["draft"]
    assert [i for i, s in enumerate(steps_of(draft)) if "make-tag" in s.get("run", "")] == [step_index(draft, "Make the version tag")]
    assert "make-tag" not in SHIP.read_text(encoding="utf-8") and "make-tag" not in SITE_WORKFLOW.read_text(encoding="utf-8")

    def move_tag_before_installer(w):
        steps = w["jobs"]["draft"]["steps"]
        steps.insert(step_index(w["jobs"]["draft"], "Check the installer is the file"), steps.pop(step_index(w["jobs"]["draft"], "Make the version tag")))

    def move_tag_after_draft(w):
        steps = w["jobs"]["draft"]["steps"]
        steps.insert(step_index(w["jobs"]["draft"], "Make the draft release") + 1, steps.pop(step_index(w["jobs"]["draft"], "Make the version tag")))

    def tag_in_authorize(w):
        w["jobs"]["authorize"]["steps"].append({"name": "Make the tag early", "run": "python scripts/release_guard.py make-tag"})

    def tag_in_attest(w):
        w["jobs"]["attest"]["steps"].insert(0, w["jobs"]["draft"]["steps"].pop(step_index(w["jobs"]["draft"], "Make the version tag")))

    assert planted(workflow, {
        "the tag before the installer is checked": move_tag_before_installer,
        "the tag after the draft": move_tag_after_draft,
        "the tag made in the first job": tag_in_authorize,
        "the tag made in the attest job": tag_in_attest,
        "the draft job not waiting for the statements": lambda w: w["jobs"]["draft"].update({"needs": ["authorize", "build", "inspect"]}),
        "the draft job not waiting for the build": lambda w: w["jobs"]["draft"].update({"needs": ["authorize", "inspect", "attest"]}),
        "the tag step that can be skipped": lambda w: w["jobs"]["draft"]["steps"][step_index(w["jobs"]["draft"], "Make the version tag")].update({"if": "always()"}),
        "the tag step that can fail": lambda w: w["jobs"]["draft"]["steps"][step_index(w["jobs"]["draft"], "Make the version tag")].update({"continue-on-error": True}),
        "the tag of another commit": lambda w: w["jobs"]["draft"]["steps"][step_index(w["jobs"]["draft"], "Make the version tag")]["env"].update({"SOURCE": "${{ github.sha }}"}),
        "the tag made by git": lambda w: w["jobs"]["draft"]["steps"].insert(0, {"run": 'git tag "$TAG" && git push origin "$TAG"'}),
        "the tag made by the API in a shell": lambda w: w["jobs"]["draft"]["steps"].insert(0, {"run": 'gh api repos/x/y/git/refs -f ref="refs/tags/$TAG"'}),
        "the statements checked last in nothing": lambda w: w["jobs"]["attest"]["steps"].pop(),
        "the tag made twice": lambda w: w["jobs"]["draft"]["steps"].append(copy.deepcopy(w["jobs"]["draft"]["steps"][step_index(w["jobs"]["draft"], "Make the version tag")])),
    }, tag_order_problems) == 13


def existed_problems(workflow: dict) -> list[str]:
    found = []
    jobs = workflow["jobs"]
    if jobs["authorize"]["outputs"].get("tag-existed") != "${{ steps.guard.outputs.tag-existed }}":
        found.append("the first job does not hand on whether the tag was there when the run began")
    found += publish_condition_problems(workflow)
    publish = jobs["publish"]
    if "needs.authorize.outputs.tag-existed" not in publish.get("if", ""):
        found.append("publish does not look at whether the tag was there")
    if steps_of(publish)[-1].get("env", {}).get("TAG_EXISTED") != "${{ needs.authorize.outputs.tag-existed }}":
        found.append("the guard is not told whether the tag was there (it refuses again itself)")
    # Everything up to the draft is the same whichever it was: a run that found the tag made its draft and stops there.
    if count_in({n: j for n, j in jobs.items() if n not in ("authorize", "publish")}, "tag-existed") != 0:  # only the first job's output
        found.append("another job decides on whether the tag was there")
    return found


def test_a_run_that_found_the_tag_already_there_ends_at_a_draft():
    """A version that was pulled back keeps its tag (nothing can move or delete one). A re-run of all jobs, a start by hand, or a
    run that begins after the tag exists asks `authorize` again, which says the tag is there, and `publish` is skipped: the run
    ends at a draft, and making it public is a person's click."""
    workflow = load(RELEASE)
    assert existed_problems(workflow) == []
    publish = workflow["jobs"]["publish"]
    for existed, expected in (("false", True), ("true", False), ("", False)):
        assert when(publish, release_on_merge="on", tag_existed=existed) is expected, existed
    assert planted(workflow, {
        "publish ignores the tag": lambda w: w["jobs"]["publish"].update({"if": "vars.RELEASE_ON_MERGE == 'on'"}),
        "publish runs when the tag was there": lambda w: w["jobs"]["publish"].update(
            {"if": "vars.RELEASE_ON_MERGE == 'on' && needs.authorize.outputs.tag-existed == 'true'"}),
        "publish runs unless it is exactly true": lambda w: w["jobs"]["publish"].update(
            {"if": "vars.RELEASE_ON_MERGE == 'on' && needs.authorize.outputs.tag-existed != 'true'"}),
        "publish runs on either": lambda w: w["jobs"]["publish"].update(
            {"if": "vars.RELEASE_ON_MERGE == 'on' || needs.authorize.outputs.tag-existed == 'false'"}),
        "the first job does not say": lambda w: w["jobs"]["authorize"]["outputs"].pop("tag-existed"),
        "the output comes from another step": lambda w: w["jobs"]["authorize"]["outputs"].update({"tag-existed": "${{ steps.fingerprint.outputs.tag-existed }}"}),
        "the guard is not told": lambda w: w["jobs"]["publish"]["steps"][-1]["env"].pop("TAG_EXISTED"),
        "the draft job decides too": lambda w: w["jobs"]["draft"]["steps"][0].update({"if": "needs.authorize.outputs.tag-existed == 'false'"}),
    }, existed_problems) == 8


def publish_problems(workflow: dict) -> list[str]:
    found = []
    publish = workflow["jobs"]["publish"]
    if publish.get("permissions") != {"contents": "write", "attestations": "read", "actions": "read"}:
        found.append(f"the rights are {publish.get('permissions')}")
    if publish.get("environment") != "release":
        found.append("the job is not in the release environment")
    if needs(publish) != {"authorize", "build", "inspect", "attest", "draft"}:
        found.append(f"the job waits for {sorted(needs(publish))}")
    if publish.get("name") != guard().PUBLISH_JOB_NAME:
        found.append("the job's name is not the one the guard looks for in earlier attempts")
    if publish.get("runs-on") != "ubuntu-24.04" or "continue-on-error" in publish or "uses" in publish or "env" in publish:
        found.append("the job runs elsewhere, may fail, calls a workflow or has an environment of its own for every step")
    steps = steps_of(publish)
    if len(steps) != 3:
        return found + [f"the job has {len(steps)} steps, expected the guard's download, its digest check and the publish"]
    fetch, check, run = steps
    if [s for s in steps if s.get("uses", "").startswith("actions/checkout@") or "setup-python" in s.get("uses", "")]:
        found.append("a checkout or a Python download in the job that writes")
    if not fetch.get("uses", "").startswith("actions/download-artifact@") or fetch.get("with") != {
            "name": "release-guard", "path": "${{ runner.temp }}/guard"}:
        found.append("the first step is not the download of the guard")
    if check.get("env") != {"GUARD": "${{ runner.temp }}/guard/release_guard.py", "GUARD_SHA256": "${{ needs.authorize.outputs.guard-sha256 }}"} or (
            check.get("run", "").strip() != 'echo "$GUARD_SHA256  $GUARD" | sha256sum --check --strict -') or "if" in check or check.get("continue-on-error"):
        found.append("the second step is not the guard's digest check")
    expected = {"GUARD": "${{ runner.temp }}/guard/release_guard.py", "GITHUB_TOKEN": "${{ github.token }}", "GH_TOKEN": "${{ github.token }}",
                "RELEASE_ON_MERGE": "${{ vars.RELEASE_ON_MERGE }}", "TAG_EXISTED": "${{ needs.authorize.outputs.tag-existed }}",
                "RELEASE_ID": "${{ needs.draft.outputs.draft-id }}", "DRAFT_ATTEMPT": "${{ needs.draft.outputs.draft-attempt }}",
                "TAG": "${{ needs.authorize.outputs.tag }}",
                "SOURCE": "${{ needs.authorize.outputs.source }}", "VERSION": "${{ needs.authorize.outputs.version }}",
                "EXPECTED_SHA256": "${{ needs.build.outputs.sha256 }}", "WORK_DIR": "${{ runner.temp }}/published"}
    if run.get("run", "").strip() != 'python3 "$GUARD" publish' or run.get("env") != expected or "if" in run or run.get("continue-on-error"):
        found.append("the last step is not the guard's `publish`, with every fact from the earlier jobs' outputs and the token (and gh's, in this one step)")
    if json.dumps(steps[:2]).count("github.token") != 0:
        found.append("the token is in a step that is not the publish")
    return found


def test_publish_has_no_checkout_and_checks_the_guard_first():
    workflow = load(RELEASE)
    assert publish_problems(workflow) == []
    steps = steps_of(workflow["jobs"]["publish"])
    assert steps[0]["uses"].startswith("actions/download-artifact@") and "sha256sum" in steps[1]["run"]
    assert guard().PUBLISH_JOB_NAME == workflow["jobs"]["publish"]["name"]
    assert planted(workflow, {
        "a checkout": lambda w: w["jobs"]["publish"]["steps"].insert(0, {"uses": "actions/checkout@" + "0" * 40}),
        "a Python download": lambda w: w["jobs"]["publish"]["steps"].insert(0, {"uses": "actions/setup-python@" + "0" * 40}),
        "the guard run before its digest is checked": lambda w: w["jobs"]["publish"]["steps"].insert(1, w["jobs"]["publish"]["steps"].pop(2)),
        "no digest check": lambda w: w["jobs"]["publish"]["steps"].pop(1),
        "a digest check that may fail": lambda w: w["jobs"]["publish"]["steps"][1].update({"continue-on-error": True}),
        "a digest check that can be skipped": lambda w: w["jobs"]["publish"]["steps"][1].update({"if": "always()"}),
        "the digest of nothing": lambda w: w["jobs"]["publish"]["steps"][1]["env"].pop("GUARD_SHA256"),
        "a digest check that checks nothing": lambda w: w["jobs"]["publish"]["steps"][1].update({"run": "true"}),
        "no environment": lambda w: w["jobs"]["publish"].pop("environment"),
        "another environment": lambda w: w["jobs"]["publish"].update({"environment": "site"}),
        "no write right": lambda w: w["jobs"]["publish"]["permissions"].pop("contents"),
        "a right to sign": lambda w: w["jobs"]["publish"]["permissions"].update({"id-token": "write"}),
        "a right to write statements": lambda w: w["jobs"]["publish"]["permissions"].update({"attestations": "write"}),
        "no right to read the earlier attempts": lambda w: w["jobs"]["publish"]["permissions"].pop("actions"),
        "not waiting for the draft": lambda w: w["jobs"]["publish"].update({"needs": ["authorize", "build", "inspect", "attest"]}),
        "not waiting for the statements": lambda w: w["jobs"]["publish"].update({"needs": ["authorize", "build", "inspect", "draft"]}),
        "a name the guard does not look for": lambda w: w["jobs"]["publish"].update({"name": "Publish"}),
        "the token for the whole job": lambda w: w["jobs"]["publish"].update({"env": {"GITHUB_TOKEN": "${{ github.token }}"}}),
        "gh's token left out": lambda w: w["jobs"]["publish"]["steps"][-1]["env"].pop("GH_TOKEN"),
        "the draft's id left out": lambda w: w["jobs"]["publish"]["steps"][-1]["env"].pop("RELEASE_ID"),
        "this attempt given as the draft's": lambda w: w["jobs"]["publish"]["steps"][-1]["env"].update({"DRAFT_ATTEMPT": "${{ github.run_attempt }}"}),
        "the tag from the input": lambda w: w["jobs"]["publish"]["steps"][-1]["env"].update({"TAG": "${{ inputs.tag }}"}),
        "another command": lambda w: w["jobs"]["publish"]["steps"][-1].update({"run": 'python3 "$GUARD" draft'}),
        "gh release publish in a shell": lambda w: w["jobs"]["publish"]["steps"][-1].update({"run": 'gh release edit "$TAG" --draft=false'}),
        "a failure that passes": lambda w: w["jobs"]["publish"]["steps"][-1].update({"continue-on-error": True}),
        "a step after it": lambda w: w["jobs"]["publish"]["steps"].append({"run": "echo done"}),
    }, publish_problems) == 26
    # The one place that says a release is public is the guard's one call, not a command of the workflow.
    assert "gh release" not in RELEASE.read_text(encoding="utf-8") and "--draft=false" not in RELEASE.read_text(encoding="utf-8")


def site_job_problems(workflow: dict) -> list[str]:
    found = []
    jobs = workflow["jobs"]
    site = jobs["site"]
    if list(jobs)[-1] != "site":
        found.append("the site is not the last job")
    if needs(site) != {"authorize", "publish"}:
        found.append(f"the job waits for {sorted(needs(site))}")
    if "if" in site or any("if" in step for step in steps_of(site)):
        found.append("a condition on the site job (it is skipped with publish: nothing else decides)")
    if site.get("permissions") != {"actions": "write"} or "environment" in site or "continue-on-error" in site or "env" in site:
        found.append("the rights are not the right to start a workflow alone")
    steps = steps_of(site)
    if len(steps) != 3:
        return found + [f"the job has {len(steps)} steps"]
    fetch, check, start = steps
    if [s for s in steps if s.get("uses", "").startswith("actions/checkout@")]:
        found.append("a checkout")
    if not fetch.get("uses", "").startswith("actions/download-artifact@") or fetch.get("with") != {
            "name": "release-guard", "path": "${{ runner.temp }}/guard"}:
        found.append("the first step is not the download of the guard")
    if check.get("env") != {"GUARD": "${{ runner.temp }}/guard/release_guard.py", "GUARD_SHA256": "${{ needs.authorize.outputs.guard-sha256 }}"} or (
            "sha256sum --check --strict" not in check.get("run", "")):
        found.append("the second step is not the guard's digest check")
    if start.get("run", "").strip() != 'python3 "$GUARD" start-site' or start.get("env") != {
            "GUARD": "${{ runner.temp }}/guard/release_guard.py", "GITHUB_TOKEN": "${{ github.token }}"} or start.get("continue-on-error"):
        found.append("the last step is not the guard's `start-site` with the token alone")
    # The site is started here and nowhere else in this file, and by no command of the workflow's own.
    if sum('"$GUARD" start-site' in t for job in jobs.values() for t in run_texts(job)) != 1:
        found.append("the site is started more than once, or not at all")
    if re.search(r"gh workflow|workflows/site|dispatches|curl", json.dumps(workflow)):
        found.append("a workflow is started by a command of the workflow's own")
    return found


def test_the_site_is_started_only_after_publish():
    """The download page is rebuilt only when a release was just made public: `site` needs `publish`, so a skipped `publish` (the
    switch off, or the tag already there) or a failed one skips it too, and it holds the right to start a workflow and nothing else."""
    workflow = load(RELEASE)
    assert site_job_problems(workflow) == []
    assert planted(workflow, {
        "not waiting for publish": lambda w: w["jobs"]["site"].update({"needs": ["authorize"]}),
        "waiting for the draft instead": lambda w: w["jobs"]["site"].update({"needs": ["authorize", "draft"]}),
        "not waiting for the first job": lambda w: w["jobs"]["site"].update({"needs": ["publish"]}),
        "a condition that starts it whatever happened": lambda w: w["jobs"]["site"].update({"if": "always()"}),
        "write to the contents": lambda w: w["jobs"]["site"]["permissions"].update({"contents": "write"}),
        "a read of the contents": lambda w: w["jobs"]["site"]["permissions"].update({"contents": "read"}),
        "no right to start a workflow": lambda w: w["jobs"]["site"].update({"permissions": {}}),
        "the release environment": lambda w: w["jobs"]["site"].update({"environment": "release"}),
        "a checkout": lambda w: w["jobs"]["site"]["steps"].insert(0, {"uses": "actions/checkout@" + "0" * 40}),
        "no digest check": lambda w: w["jobs"]["site"]["steps"].pop(1),
        "the guard not fetched": lambda w: w["jobs"]["site"]["steps"].pop(0),
        "another command": lambda w: w["jobs"]["site"]["steps"][-1].update({"run": 'python3 "$GUARD" publish'}),
        "the site started by gh in a shell": lambda w: w["jobs"]["site"]["steps"][-1].update({"run": "gh workflow run site.yml"}),
        "the site started by curl": lambda w: w["jobs"]["site"]["steps"][-1].update({"run": 'curl -X POST "$URL/workflows/site.yml/dispatches"'}),
        "a second start": lambda w: w["jobs"]["authorize"]["steps"].append({"run": 'python3 "$GUARD" start-site'}),
        "a job after it": lambda w: w["jobs"].update({"after": {"runs-on": "ubuntu-24.04", "needs": "site", "steps": [{"run": "true"}]}}),
        "the site job running another guard command": lambda w: w["jobs"]["site"]["steps"][-1]["env"].update({"RELEASE_ON_MERGE": "on"}),
    }, site_job_problems) == 17


def gate_name_problems(workflow: dict) -> list[str]:
    """The gate's name for each kind of run. Only a run that tests the installer may be called `CI gate`, the one check the branch
    rule asks for; a branch's own push run (which skips the installer) is `Branch checks`, so it cannot satisfy the rule while the
    pull request's run is still testing."""
    name = workflow["jobs"]["gate"]["name"]
    installer = workflow["jobs"]["installer"]["if"]
    rows = [
        # (event, ref, base_ref, name)
        ("push", "refs/heads/feature", "", "Branch checks"),  # an ordinary branch's push run: it skips the installer
        ("push", "refs/heads/release/1", "", "Branch checks"),
        ("push", "refs/heads/main", "", "CI gate"),  # main's own push run: the one the release looks for
        ("push", "refs/tags/v0.2.0", "", "CI gate"),
        ("pull_request", "refs/pull/4/merge", "main", "CI gate"),  # the pull request's run, which tests the installer
        ("pull_request", "refs/pull/4/merge", "feature", "Branch checks"),  # it skips the installer, and its base can be changed to main later
        ("workflow_dispatch", "refs/heads/feature", "", "CI gate"),
        ("workflow_dispatch", "refs/heads/main", "", "CI gate"),
    ]
    found = []
    for event, ref, base, expected in rows:
        got = evaluate(name, event_name=event, ref=ref, base_ref=base) if "${{" in name else name  # a plain name is every run's
        if got != expected:
            found.append(f"{event} on {ref} (into {base or 'nothing'}) is called {got!r}, expected {expected!r}")
        # A pull request's check stays on its commit, so one that skipped the installer is never `CI gate`.
        if event == "pull_request" and got == "CI gate" and not evaluate(installer, event_name=event, ref=ref, base_ref=base):
            found.append(f"{event} on {ref} (into {base}) is called {got!r} without testing the installer")
        # Every run that tests the installer on a branch the rule guards is `CI gate`: the name never hides a tested one.
        if bool(evaluate(installer, event_name=event, ref=ref, base_ref=base)) and got != "CI gate":
            found.append(f"{event} on {ref} tests the installer but is called {got!r}")
    return found


def test_only_a_run_that_tests_the_installer_is_called_ci_gate():
    """Seen on a pull request of a throwaway copy of this repository: a branch's own push run has a gate of the same name, passes it with the
    installer skipped, and the branch rule (which asks for `CI gate` on the commit) was met while the pull request's run was still
    testing the installer. Now the push run of an ordinary branch calls its gate `Branch checks`."""
    workflow = load(CI)
    assert gate_name_problems(workflow) == []
    # What is pinned: the name is the expression, and these are the names it gives (the guard and the gate script still find the
    # gate by its job id and, on main's push run, by the name `CI gate`).
    assert "${{" in workflow["jobs"]["gate"]["name"] and "gate" in workflow["jobs"]
    seen = {evaluate(workflow["jobs"]["gate"]["name"], event_name=event, ref=ref) for event, ref in (
        ("push", "refs/heads/feature"), ("push", "refs/heads/main"), ("push", "refs/tags/v1.0.0"), ("pull_request", "refs/pull/1/merge"),
        ("workflow_dispatch", "refs/heads/feature"))}
    assert seen == {"Branch checks", "CI gate"}
    assert planted(workflow, {
        "the old name for every run": lambda w: w["jobs"]["gate"].update({"name": "CI gate"}),
        "the new name for every run": lambda w: w["jobs"]["gate"].update({"name": "Branch checks"}),
        "main's push run called the new name": lambda w: w["jobs"]["gate"].update(
            {"name": "${{ github.event_name == 'push' && 'Branch checks' || 'CI gate' }}"}),
        "a tag's push run called the new name": lambda w: w["jobs"]["gate"].update(
            {"name": "${{ github.event_name == 'push' && github.ref != 'refs/heads/main' && 'Branch checks' || 'CI gate' }}"}),
        "the pull request's run called the new name": lambda w: w["jobs"]["gate"].update(
            {"name": "${{ github.ref != 'refs/heads/main' && !startsWith(github.ref, 'refs/tags/') && 'Branch checks' || 'CI gate' }}"}),
        "a branch's push run left with the old name": lambda w: w["jobs"]["gate"].update(
            {"name": "${{ github.event_name == 'push' && github.ref == 'refs/heads/other' && 'Branch checks' || 'CI gate' }}"}),
        "a start by hand called the new name": lambda w: w["jobs"]["gate"].update(
            {"name": "${{ github.event_name != 'pull_request' && github.ref != 'refs/heads/main' && 'Branch checks' || 'CI gate' }}"}),
        "a pull request into another branch called the old name": lambda w: w["jobs"]["gate"].update(
            {"name": "${{ github.event_name == 'push' && github.ref != 'refs/heads/main' && !startsWith(github.ref, 'refs/tags/') && 'Branch checks' || 'CI gate' }}"}),
        "the installer runs on branch pushes too": lambda w: w["jobs"]["installer"].update({"if": "github.event_name != ''"}),
    }, gate_name_problems) == 9
    # Everything else about the gate is as it was: it still waits for every job, runs always, and its script is the one decision.
    gate = workflow["jobs"]["gate"]
    assert gate["if"] == "always()" and sorted(gate["needs"]) == sorted(name for name in workflow["jobs"] if name != "gate")
    assert "scripts/ci_gate.py" in json.dumps(gate["steps"])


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
HEAD_CHECK_ENV = {"GH_TOKEN": "${{ github.token }}", "RUN_SHA": "${{ github.sha }}", "REPOSITORY": "${{ github.repository }}",
                  "RUN_ATTEMPT": "${{ github.run_attempt }}"}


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


RERUN_CASES = {  # the attempt number a run reports: only the first attempt may go on (None: the variable is not there at all)
    "a second attempt": "2", "a later attempt": "10", "an empty attempt": "", "attempt zero": "0", "a padded attempt": "01",
    "an attempt with a space": "1 ", "no attempt at all": None}


def head_check_outcomes(run: str, folder: Path, asked: dict | None = None) -> dict[str, int]:
    """Runs the head-check script with a stand-in ``gh`` that answers what the case says, and returns each case's exit status.
    ``asked``, when given, is filled with whether the case asked GitHub anything."""
    fake = folder / "bin"
    fake.mkdir(parents=True, exist_ok=True)
    (fake / "gh").write_text('#!/bin/bash\nprintf "%s\\n" "$@" > "$FAKE_ARGS"\n[ -z "$FAKE_FAIL" ] || exit 4\nprintf "%s" "$FAKE_HEAD"\n',
                             encoding="utf-8", newline="\n")
    sha, other = "a" * 40, "b" * 40
    cases = {"the same commit": {"FAKE_HEAD": sha}, "another commit": {"FAKE_HEAD": other}, "an empty answer": {"FAKE_HEAD": ""},
             "gh fails": {"FAKE_HEAD": sha, "FAKE_FAIL": "1"}}
    # A re-run: main has not moved, so the commit check alone would pass; only the attempt number tells it from the first run.
    cases.update({label: {"FAKE_HEAD": sha, "RUN_ATTEMPT": attempt} for label, attempt in RERUN_CASES.items()})
    results = {}
    for label, extra in cases.items():
        args = folder / f"args-{len(results)}.txt"
        environment = {key: value for key, value in os.environ.items() if key not in ("GITHUB_TOKEN", "GH_TOKEN", "RUN_ATTEMPT")}
        environment.update({"PATH": f"{fake}{os.pathsep}{os.environ['PATH']}", "RUN_SHA": sha, "REPOSITORY": "MU-owner/MU-repo",
                            "RUN_ATTEMPT": "1", "FAKE_ARGS": str(args), "GH_TOKEN": "MU-token-x", **extra})
        environment = {key: value for key, value in environment.items() if value is not None}
        done = subprocess.run([git_bash(), "-e", "-c", run], env=environment, capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL)
        results[label] = done.returncode
        if asked is not None:
            asked[label] = args.exists()
        if label == "the same commit" and (done.returncode == 0 or args.exists()):  # what is asked of GitHub: main's own ref in this repository
            assert args.read_text(encoding="utf-8").split() == ["api", "repos/MU-owner/MU-repo/git/ref/heads/main", "--jq", ".object.sha"]
    return results


def head_check_problems(run: str, folder: Path) -> list[str]:
    asked: dict[str, bool] = {}
    outcomes = head_check_outcomes(run, folder, asked)
    right = {"the same commit": lambda code: code == 0, "another commit": lambda code: code == 1,
             "an empty answer": lambda code: code == 1, "gh fails": lambda code: code != 0}
    right.update({label: (lambda code: code == 1) for label in RERUN_CASES})
    assert set(right) == set(outcomes)
    found = [f"{label}: exit {outcomes[label]}" for label, ok in right.items() if not ok(outcomes[label])]
    # A re-run is refused before GitHub is asked anything: it needs no answer to be wrong.
    return found + [f"{label}: GitHub was asked" for label in RERUN_CASES if asked[label]]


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


def head_check_copies(workflow: dict) -> dict[str, dict]:
    """The head check as each of the two jobs holds it, by job name (a job with none or two is left out of the answer)."""
    copies = {}
    for name in ("build", "upload"):
        found = [step for step in steps_of(workflow["jobs"][name]) if step.get("name") == HEAD_CHECK_NAME]
        if len(found) == 1:
            copies[name] = found[0]
    return copies


def rerun_problems(workflow: dict, folder_for) -> list[str]:
    """What lets an old run through. Both copies of the head check must be the same script, given the attempt through the
    environment, and the script must refuse every attempt but the first, before it asks GitHub anything."""
    found = []
    copies = head_check_copies(workflow)
    if sorted(copies) != ["build", "upload"]:
        return [f"the head check is in {sorted(copies)}, expected the build and upload jobs once each"]
    for name, step in copies.items():
        if step.get("env") != HEAD_CHECK_ENV:
            found.append(f"the {name} copy does not get the attempt, the commit and the token through the environment")
        if "${{" in step.get("run", ""):
            found.append(f"the {name} copy reads an expression in its own text")
    if copies["build"].get("run") != copies["upload"].get("run"):
        found.append("the two copies of the head check differ")
    else:  # the same script twice: one run of the cases proves both
        found += head_check_problems(copies["build"].get("run", ""), folder_for())
    return found


def test_a_rerun_of_an_old_site_run_is_refused(tmp_path):
    """A withdrawal no longer moves main, so the head check alone no longer stops an old run from putting the withdrawn version
    back: both copies also refuse every attempt after the first (and any attempt that is not exactly 1), before asking GitHub."""
    workflow = site()
    count = iter(range(1000))
    folder = lambda: tmp_path / f"cases-{next(count)}"
    assert rerun_problems(workflow, folder) == []
    real = head_check_copies(workflow)["build"]["run"]
    assert "start a new run" in real and "::error::" in real and "RUN_ATTEMPT" in real
    block_end = real.index("fi\n") + len("fi\n")  # the attempt check is the first thing the script does
    assert 'RUN_ATTEMPT" != "1"' in real[:block_end] and "gh api" not in real[:block_end]

    def both(change):
        def apply(w):
            for step in head_check_copies(w).values():
                step["run"] = change(step["run"])
        return apply

    def one(job, change):
        return lambda w: head_check_copies(w)[job].update(run=change(head_check_copies(w)[job]["run"]))

    without_check = lambda run: run[run.index("fi\n") + len("fi\n"):]
    never_true = lambda run: run.replace('"$RUN_ATTEMPT" != "1"', '"1" != "1"')
    faults = {
        "no attempt check in the build copy": one("build", without_check),
        "no attempt check in the upload copy": one("upload", without_check),
        "an attempt check that never fires in the upload copy": one("upload", never_true),
        "no attempt check in either copy": both(without_check),
        "an attempt check that never fires": both(never_true),
        "the check turned round": both(lambda run: run.replace('"$RUN_ATTEMPT" != "1"', '"$RUN_ATTEMPT" = "1"')),
        "a few attempts let through": both(lambda run: run.replace('"$RUN_ATTEMPT" != "1"', '"${RUN_ATTEMPT:-9}" -gt 3')),
        "an empty attempt let through": both(lambda run: run.replace('"$RUN_ATTEMPT" != "1"', '-n "$RUN_ATTEMPT" ] && [ "$RUN_ATTEMPT" != "1"')),
        "the attempt checked after GitHub is asked": both(lambda run: run[run.index("fi\n") + len("fi\n"):] + run[:run.index("fi\n") + len("fi\n")]),
        "the refusal exits 0": both(lambda run: run.replace("exit 1", "exit 0")),
        "the attempt read from an expression in the text": both(lambda run: run.replace('"$RUN_ATTEMPT"', '"${{ github.run_attempt }}"')),
        "no attempt in the build copy's environment": lambda w: head_check_copies(w)["build"]["env"].pop("RUN_ATTEMPT"),
        "no attempt in the upload copy's environment": lambda w: head_check_copies(w)["upload"]["env"].pop("RUN_ATTEMPT"),
        "a fixed attempt in the upload copy's environment": lambda w: head_check_copies(w)["upload"]["env"].update(RUN_ATTEMPT="1"),
        "a head check left out of the upload job": lambda w: w["jobs"]["upload"]["steps"].pop(
            [s.get("name") for s in w["jobs"]["upload"]["steps"]].index(HEAD_CHECK_NAME)),
    }
    assert planted(workflow, faults, lambda w: rerun_problems(w, folder)) == 15
    # A fault in one copy alone is caught as a difference between the copies, with no run of the script at all.
    broken = copy.deepcopy(workflow)
    one("upload", without_check)(broken)
    assert rerun_problems(broken, lambda: pytest.fail("the script was run for copies that differ")) == ["the two copies of the head check differ"]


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
