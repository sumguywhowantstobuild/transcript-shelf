"""The release guard: what the release workflow (.github/workflows/release.yml) checks before it builds, signs or drafts.

The workflow runs this file from ``main``'s own checkout in its first job, and again, as one downloaded file whose digest it
checks first, in the jobs that hold rights (which have no checkout of the repository). It uses only Python's own library.

    python scripts/release_guard.py <command>      every input comes from an environment variable, never from the
                                                   command line, so a person's text is never part of a command

    authorize               the run is main's own, the tag is a plain release tag whose commit is on main (full history),
                            the tag and the app's version at that commit agree, and every job of ci.yml's push run for that
                            commit succeeded on the run's latest attempt
    check-installer         the downloaded folder holds exactly the installer and its .sha256, with the digest the build output
    check-embedded-version  the installer's own version strings say the tag's version
    write-binding           the statement that binds tag, commit and installer digest (what the second attestation signs)
    check-bundles           both attestation bundles name this installer, and the second names this tag, commit and digest
    draft                   one draft release for the tag with the installer and its sidecar, each downloaded again and
                            compared; any failure deletes only the draft this run made
    discard-draft           deletes the draft this run recorded, only while it is still a draft (the job's clean-up)
    verify                  the tag's commit read from GitHub through ``gh api`` and equal to SOURCE, then ``gh attestation
                            verify`` for both statements on a downloaded installer, then the statement's content: a person
                            runs it before publishing (with gh's own sign-in, no token), and the site's deploy runs the
                            same function

Exit status: 0 done, 1 refused (the reason on stderr), 2 not understood. No message holds a secret: the token is only ever in a
request header, and is masked in any message that would hold it.
"""

import ast
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote, urlsplit

# The names GitHub's API lists ci.yml's jobs under: a job's own name, and for a job that calls a reusable workflow, its name
# and the called job's, joined by " / " (tests/test_workflows.py derives this list from the workflow files).
CI_JOBS = (
    "Secret scan",
    "Tests",
    "Engine requirements install",
    "Installer / Build and smoke test (windows)",
    "Dependency audit",
    "CI gate",
)
CI_WORKFLOW_FILE = "ci.yml"
VERSION_FILE = "src/transcript_shelf/_version.py"

# The type of the signed statement that binds the tag, the commit and the installer. A name, not an address anything fetches;
# it carries the project's own address (the one the app's version check asks), so a rename changes both together.
BINDING_PREDICATE_TYPE = "https://github.com/sumguywhowantstobuild/transcript-shelf/release-binding/v1"
PROVENANCE_TYPE = "https://slsa.dev/provenance/v1"
STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
OIDC_ISSUER = "https://token.actions.githubusercontent.com"
MAIN = "refs/heads/main"

_HEX40 = re.compile(r"[0-9a-f]{40}", re.ASCII)
_HEX64 = re.compile(r"[0-9a-f]{64}", re.ASCII)
_TAG = re.compile(r"v(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})", re.ASCII)
_VERSION = re.compile(r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})", re.ASCII)
_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", re.ASCII)
_ASSET_NAME = re.compile(r"[A-Za-z0-9_.-]{1,120}", re.ASCII)
_OUTPUT_NAME = re.compile(r"[a-z][a-z0-9-]*", re.ASCII)


class Refused(Exception):
    """A check said no. The message is plain words and names what was found."""


class ApiError(Refused):
    """GitHub answered with a status the guard does not accept. ``status`` is that status."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


class Reply(NamedTuple):
    status: int
    headers: dict
    body: bytes


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _show(value: object) -> str:
    """A value for a message: short, with control characters escaped."""
    return json.dumps(value[:60]) if isinstance(value, str) else type(value).__name__


def _is_object(value: object) -> bool:
    return isinstance(value, dict)


# ---------------------------------------------------------------------------------------------------------------------
# Shapes. Each allows what a real value looks like today and refuses everything else.

def parse_tag(tag: object) -> str:
    """The version of a release tag ``v<major>.<minor>.<patch>`` (plain numbers, no suffix); Refused for anything else."""
    if not isinstance(tag, str) or len(tag) > 40 or _TAG.fullmatch(tag) is None:
        raise Refused(f"the release tag must be v<major>.<minor>.<patch> with plain numbers (got {_show(tag)})")
    return tag[1:]


def check_repository(repository: object) -> str:
    """``owner/name``, each part made of letters, digits, ``_``, ``.`` and ``-``, and neither ``.`` nor ``..``."""
    ok = (isinstance(repository, str) and len(repository) <= 201 and _REPOSITORY.fullmatch(repository) is not None
          and all(part not in (".", "..") for part in repository.split("/")))
    if not ok:
        raise Refused(f"the repository must be owner/name (got {_show(repository)})")
    return repository


def app_version(text: str) -> str:
    """The version ``_version.py`` assigns to ``__version__``, found without running the module. Exactly one top-level
    assignment must exist, of a plain string of three numbers."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        raise Refused("the app's version file could not be read") from None
    values = [node.value for node in tree.body
              if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__version__" for t in node.targets)]
    found = values[0].value if len(values) == 1 and isinstance(values[0], ast.Constant) else None
    if not isinstance(found, str) or _VERSION.fullmatch(found) is None:
        raise Refused("the app's version file has no plain x.y.z version assigned once to __version__")
    return found


def installer_name(version: str) -> str:
    return f"TranscriptShelf-Setup-{version}.exe"


def check_version(tag_version: str, code_version: str) -> None:
    if tag_version != code_version:
        raise Refused(f"the tag says version {tag_version} but the app says {code_version}")


def check_installer_version(version: str, file_name: object, product_version: object, file_version: object) -> None:
    """The built installer's file name and its two embedded version strings all say the tag's version. Inno Setup pads both
    strings with spaces to a fixed width, so trailing spaces (and NULs) are trimmed; nothing else is."""
    if file_name != installer_name(version):
        raise Refused(f"the installer's name is {_show(file_name)}, not the name for version {version}")
    for label, value in (("ProductVersion", product_version), ("FileVersion", file_version)):
        trimmed = value.rstrip(" \x00") if isinstance(value, str) else None
        if trimmed != version:
            raise Refused(f"the installer's {label} is {_show(trimmed if trimmed is not None else value)}, not version {version}")


def _check_facts(tag: object, source: object, version: object, repository: object, name: object, sha256: object) -> None:
    parsed = parse_tag(tag)
    check_repository(repository)
    if parsed != version:
        raise Refused(f"the tag says version {parsed}, not {_show(version)}")
    if not isinstance(source, str) or _HEX40.fullmatch(source) is None:
        raise Refused("the source is not a full commit hash")
    if not isinstance(sha256, str) or _HEX64.fullmatch(sha256) is None:
        raise Refused("the digest is not 64 lowercase hex digits")
    if name != installer_name(parsed):
        raise Refused(f"the installer's name is {_show(name)}, not the name for version {parsed}")


# ---------------------------------------------------------------------------------------------------------------------
# git: the checkout.

class Git:
    """git in ``cwd``: ``out(...)`` is the output (Refused on failure); ``test(...)`` is True for exit 0 and False for 1."""

    def __init__(self, cwd: str | Path) -> None:
        self._cwd = str(cwd)

    def _run(self, args: tuple[str, ...]) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *args], cwd=self._cwd, capture_output=True, text=True, encoding="utf-8",
                              stdin=subprocess.DEVNULL, timeout=300)

    @staticmethod
    def _failure(args: tuple[str, ...], done: subprocess.CompletedProcess) -> Refused:
        last = done.stderr.strip().splitlines()[-1:] or [""]
        return Refused(f"git {args[0]} failed" + (f": {last[0][:200]}" if last[0] else ""))

    def out(self, *args: str) -> str:
        done = self._run(args)
        if done.returncode != 0:
            raise self._failure(args, done)
        return done.stdout.strip()

    def test(self, *args: str) -> bool:
        done = self._run(args)
        if done.returncode == 0:
            return True
        if done.returncode == 1:
            return False
        raise self._failure(args, done)


def _peel_tag_git(git: Git, tag: str) -> str:
    if not git.test("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}"):
        raise Refused(f"the tag {tag} was not found in the checkout")
    commit = git.out("rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
    if _HEX40.fullmatch(commit) is None:
        raise Refused(f"the tag {tag} does not name a commit")
    return commit


# ---------------------------------------------------------------------------------------------------------------------
# GitHub's REST API.

class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect is the answer itself, never followed here: the caller decides, and never sends the token on."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _urllib_transport(method: str, url: str, headers: dict, body: bytes | None) -> Reply:
    if urlsplit(url).scheme != "https":
        raise Refused("only https addresses are used")
    opener = urllib.request.build_opener(_NoRedirects)
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        response = opener.open(request, timeout=300)
    except urllib.error.HTTPError as error:  # includes the redirect answers, which are not followed
        with error:
            return Reply(error.code, {name.lower(): value for name, value in error.headers.items()}, error.read())
    except (urllib.error.URLError, OSError) as error:
        raise Refused(f"{method} {urlsplit(url).path} could not reach GitHub ({type(error).__name__})") from None
    with response:
        return Reply(response.status, {name.lower(): value for name, value in response.headers.items()}, response.read())


class Api:
    """The calls the guard makes. ``transport(method, url, headers, body)`` returns a ``Reply`` and never follows a redirect;
    tests give their own, so nothing here needs GitHub."""

    def __init__(self, token: object, repository: object, transport=None) -> None:
        if not isinstance(token, str) or token == "":
            raise Refused("no GitHub token was given")
        self._token = token
        self.repository = check_repository(repository)
        self._transport = transport or _urllib_transport
        self._base = f"https://api.github.com/repos/{self.repository}/"

    def _headers(self, extra: dict | None = None) -> dict:
        headers = {"authorization": f"Bearer {self._token}", "accept": "application/vnd.github+json",
                   "x-github-api-version": "2022-11-28", "user-agent": "release-guard"}
        headers.update(extra or {})
        return headers

    def _call(self, method: str, url: str, *, body: bytes | None = None, extra: dict | None = None,
              expect: tuple[int, ...] = (200, 201, 204)) -> Reply:
        reply = self._transport(method, url, self._headers(extra), body)
        if reply.status not in expect:
            detail = ""
            try:
                detail = str(json.loads(reply.body).get("message", ""))[:120]
            except (ValueError, AttributeError):
                pass  # no JSON body
            raise ApiError(f"{method} {urlsplit(url).path} answered {reply.status}" + (f" ({detail})" if detail else ""), reply.status)
        return reply

    @staticmethod
    def _json(reply: Reply, what: str):
        try:
            return json.loads(reply.body)
        except ValueError:
            raise Refused(f"{what}: GitHub's answer is not JSON") from None

    @staticmethod
    def _integer(value: object, what: str) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise Refused(f"{what} is not an id")
        return value

    def get(self, path: str):
        return self._json(self._call("GET", self._base + path), path)

    def list(self, path: str, key: str | None = None) -> list:
        """Every item of a list: an object's ``key`` (with its ``total_count``), or a bare array. Read until a short page or
        the stated total; a list that ends short of its total, or runs past 30 pages, is refused (never a partial one)."""
        separator = "&" if "?" in path else "?"
        items: list = []
        total = None
        for page in range(1, 31):
            data = self.get(f"{path}{separator}per_page=100&page={page}")
            part = (data.get(key) if _is_object(data) else None) if key else data
            if not isinstance(part, list):
                raise Refused(f"{path}: the answer holds no list")
            if key and _is_object(data) and isinstance(data.get("total_count"), int):
                total = data["total_count"]
            items.extend(part)
            if len(part) < 100 or (total is not None and len(items) >= total):
                break
        else:
            raise Refused(f"{path}: more than 30 pages")
        if total is not None and len(items) < total:
            raise Refused(f"{path}: incomplete: {len(items)} of {total} read")
        return items

    def post(self, path: str, body: dict):
        reply = self._call("POST", self._base + path, body=json.dumps(body).encode("utf-8"),
                           extra={"content-type": "application/json"}, expect=(201,))
        return self._json(reply, path)

    def delete(self, path: str) -> None:
        self._call("DELETE", self._base + path, expect=(204,))

    def upload(self, release_id: object, name: str, data: bytes):
        if not isinstance(name, str) or _ASSET_NAME.fullmatch(name) is None:
            raise Refused(f"{_show(name)} is not a name this guard uploads")
        url = (f"https://uploads.github.com/repos/{self.repository}/releases/{self._integer(release_id, 'the release')}"
               f"/assets?name={quote(name)}")
        return self._json(self._call("POST", url, body=data, extra={"content-type": "application/octet-stream"}, expect=(201,)), name)

    def download(self, asset_id: object) -> bytes:
        """An asset's bytes. GitHub answers with a redirect to its storage: followed by hand, to https only, without the token."""
        url = f"{self._base}releases/assets/{self._integer(asset_id, 'the asset')}"
        reply = self._call("GET", url, extra={"accept": "application/octet-stream"}, expect=(200, 302))
        if reply.status == 200:
            return reply.body
        target = urlsplit(reply.headers.get("location", ""))
        if target.scheme != "https" or not target.netloc:
            raise Refused("a download redirected to an address that is not https, and was not followed")
        blob = self._transport("GET", target.geturl(), {"user-agent": "release-guard"}, None)
        if blob.status != 200:
            raise Refused(f"the download from storage answered {blob.status}")
        return blob.body


def peel_tag_api(api: Api, tag: str) -> str:
    """The commit a tag names, by GitHub's API (an annotated tag is peeled)."""
    parse_tag(tag)
    try:
        ref = api.get(f"git/ref/tags/{tag}")
    except ApiError as error:
        if error.status == 404:
            raise Refused(f"the tag {tag} was not found on GitHub") from None
        raise
    obj = ref.get("object") if _is_object(ref) else None
    for _ in range(5):
        if not (_is_object(obj) and obj.get("type") == "tag"):
            break
        answer = api.get(f"git/tags/{obj.get('sha')}")
        obj = answer.get("object") if _is_object(answer) else None
    if not (_is_object(obj) and obj.get("type") == "commit" and isinstance(obj.get("sha"), str) and _HEX40.fullmatch(obj["sha"])):
        raise Refused(f"the tag {tag} does not name a commit")
    return obj["sha"]


# ---------------------------------------------------------------------------------------------------------------------
# authorize: the checks before anything is built, signed or drafted.

def _name_of(row: dict, key: str) -> object:
    inner = row.get(key)
    return inner.get("full_name") if _is_object(inner) else None


def _settled_newest_run(api: Api, repository: str, sha: str) -> dict:
    """The newest push run of ci.yml on main for ``sha``, once every such run has finished and the newest one succeeded. A run
    of another ref, event, commit or repository does not count, whatever the API's filter did."""
    if not isinstance(sha, str) or _HEX40.fullmatch(sha) is None:
        raise Refused("the commit is not a full commit hash")
    everything = api.list(f"actions/workflows/{CI_WORKFLOW_FILE}/runs?branch=main&event=push&head_sha={sha}", "workflow_runs")
    runs = [r for r in everything if _is_object(r) and r.get("head_sha") == sha and r.get("event") == "push"
            and r.get("head_branch") == "main" and _name_of(r, "repository") == repository
            and _name_of(r, "head_repository") == repository]
    if not runs:
        raise Refused(f"no push run of {CI_WORKFLOW_FILE} on main for commit {sha}")
    going = [r for r in runs if r.get("status") != "completed"]
    if going:
        raise Refused(f"CI run {going[0].get('id')} for this commit is still in progress")
    ids = [r.get("id") for r in runs]
    if not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        raise Refused("the CI run has no usable id or attempt")
    newest = max(runs, key=lambda r: r["id"])
    attempt = newest.get("run_attempt")
    if not isinstance(attempt, int) or isinstance(attempt, bool) or attempt < 1:
        raise Refused("the CI run has no usable id or attempt")
    if newest.get("conclusion") != "success":
        raise Refused(f"the newest CI run ({newest['id']}) ended as {newest.get('conclusion')}, not success")
    return newest


def check_ci(api: Api, repository: str, sha: str) -> list[str]:
    """Every job of ci.yml's push run on main for ``sha`` ran to success on the run's latest attempt. A missing, skipped,
    cancelled, failed, stale or unfinished job, a newer run still going, a partial list, or a green run under another ref or
    event, is refused. Returns the names of the jobs that were checked."""
    newest = _settled_newest_run(api, repository, sha)
    run_id, attempt = newest["id"], newest["run_attempt"]
    jobs = api.list(f"actions/runs/{run_id}/attempts/{attempt}/jobs", "jobs")
    # A re-run or a newer run can start while the jobs are read, and the old attempt's jobs still say success: the runs are
    # read again, and the same run and attempt must still be the newest, finished and successful.
    again = _settled_newest_run(api, repository, sha)
    if again["id"] != run_id or again["run_attempt"] != attempt:
        raise Refused(f"CI changed while it was being read: run {run_id} attempt {attempt} is now run {again['id']} attempt "
                      f"{again['run_attempt']}; start the release again once CI has settled")
    if not jobs:
        raise Refused(f"CI run {run_id} lists no jobs")
    problems: list[str] = []
    count: dict[object, int] = {}
    for job in jobs:
        if not _is_object(job):
            problems.append("a job entry is not an object")
            continue
        name = job.get("name")
        count[name] = count.get(name, 0) + 1
        if job.get("run_id") != run_id:
            problems.append(f"job {_show(name)} belongs to run {job.get('run_id')}, not run {run_id} (stale)")
        if job.get("run_attempt") != attempt:
            problems.append(f"job {_show(name)} is from attempt {job.get('run_attempt')}, the run's latest is {attempt} (stale)")
        if job.get("head_sha") != sha:
            problems.append(f"job {_show(name)} is for another commit (stale)")
        if job.get("status") != "completed":
            problems.append(f"job {_show(name)} is not finished (status {job.get('status')})")
        elif job.get("conclusion") != "success":
            problems.append(f"job {_show(name)} ended as {job.get('conclusion')}, not success")
    for name in CI_JOBS:
        found = count.get(name, 0)
        if found == 0:
            problems.append(f"job {_show(name)} is missing from the run")
        elif found > 1:
            problems.append(f"job {_show(name)} appears twice")
    if problems:
        # "Re-run failed jobs" leaves the jobs it did not re-run on an earlier attempt, which reads as stale: the way back is
        # "Re-run all jobs", so that every job is on one attempt.
        raise Refused(f"CI is not clean for {sha}: {'; '.join(problems)}. If a job failed and was re-run, use \"Re-run all jobs\" "
                      f"on that CI run (not \"Re-run failed jobs\"), then start the release again")
    return list(CI_JOBS)


def authorize(env: dict, git: Git, api: Api) -> dict:
    """Main's own release run, for a tag on main, whose version and CI results are right. ``env`` is the process environment
    (TAG, GITHUB_REPOSITORY, GITHUB_REF, GITHUB_SHA, GITHUB_WORKFLOW_REF, GITHUB_EVENT_NAME); ``git`` runs in the checkout of
    the workflow's commit. Returns the tag, its peeled commit, the version and the names of the CI jobs checked."""
    tag = env.get("TAG")
    version = parse_tag(tag)
    repository = check_repository(env.get("GITHUB_REPOSITORY"))
    if env.get("GITHUB_REF") != MAIN:
        raise Refused(f"the release runs only from main's own workflow, not from {_show(env.get('GITHUB_REF'))}; start it on main")
    if env.get("GITHUB_WORKFLOW_REF") != f"{repository}/.github/workflows/release.yml@{MAIN}":
        raise Refused(f"the running workflow is not release.yml on main ({_show(env.get('GITHUB_WORKFLOW_REF'))})")
    if env.get("GITHUB_EVENT_NAME") != "workflow_dispatch":
        raise Refused(f"the release starts only by workflow_dispatch, not by {_show(env.get('GITHUB_EVENT_NAME'))}")
    workflow_sha = env.get("GITHUB_SHA")
    if not isinstance(workflow_sha, str) or _HEX40.fullmatch(workflow_sha) is None:
        raise Refused("GITHUB_SHA is not a full commit hash")
    head = git.out("rev-parse", "HEAD")
    if head != workflow_sha:
        raise Refused(f"the commit checked out is {head}, not the workflow's commit {workflow_sha}")
    if git.out("rev-parse", "--is-shallow-repository") != "false":
        raise Refused("the checkout is shallow; the history must be fetched in full to check the tag is on main")
    if not git.test("rev-parse", "--verify", "--quiet", "refs/remotes/origin/main^{commit}"):
        raise Refused("origin/main is missing from the checkout")
    if not git.test("merge-base", "--is-ancestor", workflow_sha, "refs/remotes/origin/main"):
        raise Refused("the workflow's commit is not on main")
    source = _peel_tag_git(git, tag)
    if not git.test("merge-base", "--is-ancestor", source, "refs/remotes/origin/main"):
        raise Refused(f"the tag {tag} names {source}, which is not on main (not reachable from origin/main)")
    check_version(version, app_version(git.out("show", f"{source}:{VERSION_FILE}")))
    jobs = check_ci(api, repository, source)
    return {"tag": tag, "source": source, "version": version, "ci_jobs": jobs}


# ---------------------------------------------------------------------------------------------------------------------
# The installer and the two statements.

def check_installer(directory: str | Path, version: str, expected_sha256: object) -> dict:
    """The folder holds exactly the installer for ``version`` and its ``.sha256`` sidecar; the installer's SHA-256 is the digest
    the build output, and the sidecar's one line says the same digest for the same name."""
    if not isinstance(expected_sha256, str) or _HEX64.fullmatch(expected_sha256) is None:
        raise Refused("the expected SHA-256 is not 64 lowercase hex digits")
    if not isinstance(version, str) or _VERSION.fullmatch(version) is None:
        raise Refused(f"{_show(version)} is not a version")
    name = installer_name(version)
    sidecar_name = f"{name}.sha256"
    try:
        entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
    except OSError:
        raise Refused("found no installer folder") from None
    if len(entries) != 2:
        raise Refused(f"expected exactly the installer and its .sha256 in the installer folder, found {len(entries)} entries")
    if [entry.name for entry in entries] != [name, sidecar_name]:
        raise Refused(f"expected {name} and {sidecar_name}, found {[entry.name for entry in entries]}")
    for entry in entries:
        if not entry.is_file(follow_symlinks=False):
            raise Refused(f"{_show(entry.name)} is not a file")
    path, sidecar_path = Path(directory) / name, Path(directory) / sidecar_name
    actual = _sha256(path.read_bytes())
    if actual != expected_sha256:
        raise Refused(f"the installer's SHA-256 {actual} differs from the digest the build output, {expected_sha256}")
    line = re.fullmatch(r"([0-9a-f]{64}) [ *]" + re.escape(name) + r"\n?", sidecar_path.read_text(encoding="utf-8", errors="replace"))
    if line is None:
        raise Refused(f"the sidecar is not one line of the installer's SHA-256 and its name, {name}")
    if line.group(1) != actual:
        raise Refused(f"the sidecar says {line.group(1)}, not the installer's SHA-256 {actual}")
    return {"name": name, "path": path, "sidecar_name": sidecar_name, "sidecar_path": sidecar_path, "sha256": actual,
            "digest": f"sha256:{actual}"}


def binding_predicate(*, tag: str, source: str, version: str, repository: str, name: str, sha256: str) -> dict:
    """What the second attestation signs: the tag, the peeled source commit, the version, the repository and the installer's
    name and digest, bound together."""
    return {"tag": tag, "sourceCommit": source, "version": version, "repository": repository,
            "installer": {"name": name, "sha256": sha256}}


def write_binding(out: str | Path, *, tag: str, source: str, version: str, repository: str, name: str, sha256: str) -> None:
    _check_facts(tag, source, version, repository, name, sha256)
    predicate = binding_predicate(tag=tag, source=source, version=version, repository=repository, name=name, sha256=sha256)
    Path(out).write_text(json.dumps(predicate) + "\n", encoding="utf-8", newline="\n")


def _first_difference(actual: object, expected: object, path: str = "predicate") -> str | None:
    """The first difference between a statement's predicate and the expected one, as a sentence, or None."""
    if _is_object(expected):
        if not _is_object(actual):
            return f"the statement's {path} is not an object"
        for key in sorted(set(expected) | set(actual)):
            difference = _first_difference(actual.get(key), expected.get(key), f"{path}.{key}")
            if difference:
                return difference
        return None
    return None if actual == expected else f"the statement's {path} is {json.dumps(actual)}, expected {json.dumps(expected)}"


def check_bundle(text: str, expect: dict) -> dict:
    """A Sigstore bundle holds a signed in-toto statement for exactly the installer, of the type expected (and with the
    predicate expected, when one is given). This checks what was signed; that the signature is genuine is ``gh attestation
    verify``'s check, run by a person on the published file."""
    try:
        bundle = json.loads(text)
    except ValueError:
        raise Refused("the bundle is not JSON") from None
    envelope = bundle.get("dsseEnvelope") if _is_object(bundle) else None
    if not _is_object(envelope):
        raise Refused("the bundle holds no signed envelope")
    if not _is_object(bundle.get("verificationMaterial")):
        raise Refused("the bundle holds no verification material")
    if envelope.get("payloadType") != "application/vnd.in-toto+json":
        raise Refused(f"the envelope's payload type is {_show(envelope.get('payloadType'))}, not an in-toto statement")
    signatures = envelope.get("signatures")
    if not isinstance(signatures, list) or not signatures or not all(_is_object(s) and isinstance(s.get("sig"), str) and s["sig"] for s in signatures):
        raise Refused("the envelope holds no signature")
    payload = envelope.get("payload")
    if not isinstance(payload, str) or re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", payload) is None:
        raise Refused("the envelope's payload is not base64")
    try:
        statement = json.loads(base64.b64decode(payload, validate=True).decode("utf-8"))
    except ValueError:
        raise Refused("the envelope's payload is not JSON") from None
    if not _is_object(statement) or statement.get("_type") != STATEMENT_TYPE:
        raise Refused("the payload is not an in-toto v1 statement")
    if statement.get("predicateType") != expect["predicate_type"]:
        raise Refused(f"the statement's predicate type is {_show(statement.get('predicateType'))}, expected {expect['predicate_type']}")
    subject = statement.get("subject")
    if not isinstance(subject, list) or len(subject) != 1 or not _is_object(subject[0]):
        raise Refused("the statement must have exactly one subject")
    digests = subject[0].get("digest") if _is_object(subject[0].get("digest")) else {}
    if subject[0].get("name") != expect["name"] or list(digests) != ["sha256"] or digests["sha256"] != expect["sha256"]:
        raise Refused(f"the statement's subject is not {expect['name']} with digest {expect['sha256']}")
    if "predicate" in expect:
        difference = _first_difference(statement.get("predicate"), expect["predicate"])
        if difference:
            raise Refused(difference)
    return statement


def check_bundles(provenance: str | Path, binding: str | Path, *, tag: str, source: str, version: str, repository: str,
                  name: str, sha256: str) -> list[str]:
    """Both attestation bundles name exactly this installer; the second names this tag, commit, version and repository."""
    _check_facts(tag, source, version, repository, name, sha256)
    predicate = binding_predicate(tag=tag, source=source, version=version, repository=repository, name=name, sha256=sha256)
    check_bundle(Path(provenance).read_text(encoding="utf-8"), {"name": name, "sha256": sha256, "predicate_type": PROVENANCE_TYPE})
    check_bundle(Path(binding).read_text(encoding="utf-8"),
                 {"name": name, "sha256": sha256, "predicate_type": BINDING_PREDICATE_TYPE, "predicate": predicate})
    return [PROVENANCE_TYPE, BINDING_PREDICATE_TYPE]


# ---------------------------------------------------------------------------------------------------------------------
# The draft release.

def _require_tag(api: Api, tag: str, source: str) -> None:
    now = peel_tag_api(api, tag)
    if now != source:
        raise Refused(f"the tag {tag} now names commit {now}, not the source commit {source}: it moved")


def _delete_if_draft(api: Api, release_id: int) -> str:
    """Deletes release ``release_id`` only while it is still a draft, judged by its state right now: "deleted", "gone" (already
    absent) or "public" (not deleted). The one deletion the failure clean-up goes through."""
    try:
        release = api.get(f"releases/{release_id}")
    except ApiError as error:
        if error.status == 404:
            return "gone"
        raise
    if not _is_object(release) or release.get("draft") is not True:
        return "public"
    api.delete(f"releases/{release_id}")
    return "deleted"


def draft_release(api: Api, *, tag: str, source: str, version: str, repository: str, run_id: object, run_attempt: object,
                  sha256: str, installer_dir: str | Path, id_file: str | Path) -> dict:
    """Makes one draft (a pre-release) for the tag with the installer and its sidecar, and checks it. A release or draft for the
    tag that already exists stops everything with nothing changed: that is a decision for a person. The draft's id is written
    to ``id_file`` the moment it exists; after the uploads the assets are listed and each is downloaded again and compared with
    the file that was uploaded; the tag is checked to still name the source commit before the uploads and after. Any failure
    after the draft exists deletes that draft id, and no other release."""
    if re.fullmatch(r"[0-9]{1,20}", str(run_id)) is None or re.fullmatch(r"[0-9]{1,6}", str(run_attempt)) is None:
        raise Refused("the workflow run's id and attempt must be numbers")
    installer = check_installer(installer_dir, version, sha256)
    _check_facts(tag, source, version, repository, installer["name"], sha256)
    files = [(installer["name"], installer["path"].read_bytes()), (installer["sidecar_name"], installer["sidecar_path"].read_bytes())]

    _require_tag(api, tag, source)
    existing = [r for r in api.list("releases") if _is_object(r) and r.get("tag_name") == tag]
    if existing:
        kind = "a draft" if existing[0].get("draft") is True else "published"
        raise Refused(f"a release for {tag} already exists (id {existing[0].get('id')}, {kind}); nothing was changed: "
                      f"decide whether to delete it on GitHub, then start the release again")
    created = api.post("releases", {
        "tag_name": tag,
        "target_commitish": source,
        "name": f"Transcript Shelf {version}",
        # The run and attempt that made the draft, so a draft left behind can be traced to its run.
        "body": f"SHA-256 of {installer['name']}: {sha256}\nSource commit: {source}\nWorkflow run: {run_id}, attempt {run_attempt}\n",
        "draft": True,
        "prerelease": True,
    })
    release_id = created.get("id") if _is_object(created) else None
    if not isinstance(release_id, int) or isinstance(release_id, bool) or created.get("draft") is not True:
        raise Refused("GitHub did not answer with a draft release")
    try:
        # Inside the protected block: a failed write must not leave the draft without its clean-up.
        Path(id_file).write_text(f"{release_id}\n", encoding="utf-8", newline="\n")
        _require_tag(api, tag, source)
        for name, data in files:
            api.upload(release_id, name, data)
        assets = api.list(f"releases/{release_id}/assets")
        listed = sorted(a.get("name") for a in assets if _is_object(a))
        wanted = sorted(name for name, _ in files)
        if listed != wanted:
            raise Refused(f"the draft's assets are {listed}, expected {wanted}")
        for name, data in files:
            asset = next(a for a in assets if a.get("name") == name)
            if _sha256(api.download(asset.get("id"))) != _sha256(data):
                raise Refused(f"{name} downloaded again differs from the file that was uploaded")
            if asset.get("digest") is not None and asset["digest"] != f"sha256:{_sha256(data)}":
                raise Refused(f"GitHub's digest for {name} differs from the file that was uploaded")
        final = api.get(f"releases/{release_id}")
        if not _is_object(final) or final.get("draft") is not True:
            raise Refused("the release is public, no longer a draft")
        if final.get("tag_name") != tag:
            raise Refused(f"the draft now belongs to tag {_show(final.get('tag_name'))}, not {tag}")
        _require_tag(api, tag, source)
    except Exception as error:
        try:
            state = _delete_if_draft(api, release_id)
        except Exception as cleanup:
            raise Refused(f"{error}; the draft {release_id} was not deleted ({cleanup}); delete it by hand") from None
        # A release seen public is terminal: it is never deleted, whatever else went wrong.
        if state == "public":
            raise Refused(f"{error}; release {release_id} is public (published meanwhile) and was left alone, not deleted") from None
        raise
    summary = "\n".join([f"Draft release id: {release_id}", f"Tag: {tag}", f"Source commit: {source}",
                         f"Installer: {installer['name']}", f"SHA-256: {sha256}"])
    return {"id": release_id, "tag": tag, "source": source, "name": installer["name"], "sha256": sha256,
            "assets": [name for name, _ in files], "summary": summary}


def discard_draft(api: Api, id_file: str | Path) -> int | None:
    """Deletes the draft recorded in ``id_file``, only while it is still a draft. Nothing recorded, or already gone: nothing to do
    (None). A release that is public is refused, never deleted."""
    try:
        text = Path(id_file).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    release_id = text.strip()
    if re.fullmatch(r"[0-9]{1,15}", release_id) is None:
        raise Refused("the draft's id file holds no id")
    try:
        release = api.get(f"releases/{release_id}")
    except ApiError as error:
        if error.status == 404:
            return None
        raise
    if not _is_object(release) or release.get("draft") is not True:
        raise Refused(f"release {release_id} is published, not a draft, and is not deleted")
    api.delete(f"releases/{release_id}")
    return int(release_id)


# ---------------------------------------------------------------------------------------------------------------------
# gh attestation verify.

def _default_gh(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL, timeout=300)


def _check_verified(result: object, *, kind: str, name: str, digest: str, predicate: dict | None, repository: str, signer: str) -> None:
    cert = result.get("signature", {}).get("certificate") if _is_object(result) and _is_object(result.get("signature")) else None
    statement = result.get("statement") if _is_object(result) else None
    if not _is_object(cert) or not _is_object(statement):
        raise Refused("the verification result holds no certificate or statement")
    if statement.get("predicateType") != kind:
        raise Refused(f"the verified predicate type is {_show(statement.get('predicateType'))}, expected {kind}")
    subject = statement.get("subject")
    if (not isinstance(subject, list) or len(subject) != 1 or not _is_object(subject[0]) or subject[0].get("name") != name
            or not _is_object(subject[0].get("digest")) or subject[0]["digest"].get("sha256") != digest):
        raise Refused(f"the verified statement's subject is not {name} with digest {digest}")
    if cert.get("sourceRepositoryRef") != MAIN:
        raise Refused(f"the certificate's ref is {_show(cert.get('sourceRepositoryRef'))}, expected {MAIN}")
    if cert.get("buildSignerURI") != f"https://{signer}":
        raise Refused(f"the signer workflow is {_show(cert.get('buildSignerURI'))}, expected https://{signer}")
    if cert.get("githubWorkflowTrigger") != "workflow_dispatch":
        raise Refused(f"the workflow was triggered by {_show(cert.get('githubWorkflowTrigger'))}, expected workflow_dispatch")
    if cert.get("runnerEnvironment") != "github-hosted":
        raise Refused(f"the runner was {_show(cert.get('runnerEnvironment'))}, expected github-hosted")
    if cert.get("sourceRepositoryURI") != f"https://github.com/{repository}":
        raise Refused(f"the certificate's repository is {_show(cert.get('sourceRepositoryURI'))}")
    if cert.get("issuer") != OIDC_ISSUER:
        raise Refused(f"the certificate's issuer is {_show(cert.get('issuer'))}")
    if predicate is not None:
        difference = _first_difference(statement.get("predicate"), predicate)
        if difference:
            raise Refused(difference)


def verify_attestations(installer: str | Path, *, tag: str, source: str, version: str, repository: str, run_gh=_default_gh) -> dict:
    """``gh attestation verify`` on the installer for both statements, with the attestations read from GitHub (not from a copy
    beside the file): the repository, the signer workflow (release.yml on main), main's ref, a dispatch on a GitHub-hosted
    runner and each predicate type; then the verified statements are read: the subject is this installer, and the bound
    statement names this tag, commit, version and repository. The certificate's commit is main's head at the dispatch, not the
    tag's commit, so it is not pinned to it: the bound statement carries the tag's commit."""
    installer = Path(installer)
    _check_facts(tag, source, version, repository, installer.name, "0" * 64)
    digest = _sha256(installer.read_bytes())
    signer = f"github.com/{repository}/.github/workflows/release.yml@{MAIN}"
    wanted = binding_predicate(tag=tag, source=source, version=version, repository=repository, name=installer.name, sha256=digest)
    checked = []
    for kind, predicate in ((PROVENANCE_TYPE, None), (BINDING_PREDICATE_TYPE, wanted)):
        args = ["attestation", "verify", str(installer), "--repo", repository, "--signer-workflow", signer, "--source-ref", MAIN,
                "--cert-oidc-issuer", OIDC_ISSUER, "--predicate-type", kind, "--deny-self-hosted-runners", "--format", "json"]
        answer = run_gh(args)
        if answer.returncode != 0:
            raise Refused(f"gh attestation verify failed for {kind} (exit {answer.returncode}): {str(answer.stderr or '').strip()[:300]}")
        try:
            results = json.loads(answer.stdout)
        except ValueError:
            raise Refused(f"gh attestation verify printed no JSON for {kind}") from None
        if not isinstance(results, list) or not results:
            raise Refused(f"gh attestation verify found no attestation for {kind}")
        for entry in results:
            _check_verified(entry.get("verificationResult") if _is_object(entry) else None, kind=kind, name=installer.name,
                            digest=digest, predicate=predicate, repository=repository, signer=signer)
        checked.append(kind)
    return {"checked": checked, "name": installer.name, "sha256": digest}


# ---------------------------------------------------------------------------------------------------------------------
# The command line.

def write_outputs(file: str | Path, values: dict) -> None:
    """Appends ``name=value`` lines to the workflow's output file: a name of safe characters, a value on one line."""
    lines = []
    for name, value in values.items():
        if not isinstance(name, str) or _OUTPUT_NAME.fullmatch(name) is None:
            raise Refused(f"{_show(name)} is not an output name")
        if not isinstance(value, str):
            raise Refused(f"the value of {name} is not text")
        if "\r" in value or "\n" in value:
            raise Refused(f"the value of {name} is not on one line")
        lines.append(f"{name}={value}\n")
    with open(file, "a", encoding="utf-8", newline="\n") as out:
        out.write("".join(lines))


def _need(env: dict, name: str) -> str:
    value = env.get(name)
    if not isinstance(value, str) or value == "":
        raise Refused(f"{name} is not set")
    return value


def _facts(env: dict) -> dict:
    return {"tag": _need(env, "TAG"), "source": _need(env, "SOURCE"), "version": _need(env, "VERSION"),
            "repository": _need(env, "GITHUB_REPOSITORY"), "name": _need(env, "NAME"), "sha256": _need(env, "SHA256")}


def _api(env: dict, transport) -> Api:
    return Api(_need(env, "GITHUB_TOKEN"), _need(env, "GITHUB_REPOSITORY"), transport=transport)


def _say(line: str) -> None:
    print(line)


def _outputs(env: dict, values: dict) -> None:
    if env.get("GITHUB_OUTPUT"):
        write_outputs(env["GITHUB_OUTPUT"], values)


def _cmd_authorize(env: dict, transport, run_gh) -> None:
    parse_tag(env.get("TAG"))
    result = authorize(env, Git(os.getcwd()), _api(env, transport))
    _say(f"tag {result['tag']} is on main at {result['source']}, version {result['version']}; {len(result['ci_jobs'])} CI jobs succeeded")
    _outputs(env, {"tag": result["tag"], "source": result["source"], "version": result["version"]})


def _cmd_check_installer(env: dict, transport, run_gh) -> None:
    found = check_installer(_need(env, "INSTALLER_DIR"), _need(env, "VERSION"), _need(env, "EXPECTED_SHA256"))
    _say(f"{found['name']} has the digest the build output: {found['sha256']}")
    _outputs(env, {"name": found["name"], "sha256": found["sha256"], "digest": found["digest"]})


def _cmd_check_embedded_version(env: dict, transport, run_gh) -> None:
    version = _need(env, "VERSION")
    check_installer_version(version, _need(env, "INSTALLER_NAME"), env.get("PRODUCT_VERSION"), env.get("FILE_VERSION"))
    _say(f"the installer's name and its embedded versions say {version}")


def _cmd_write_binding(env: dict, transport, run_gh) -> None:
    facts = _facts(env)
    write_binding(_need(env, "OUT"), **facts)
    _say(f"wrote the statement binding {facts['tag']}, {facts['source']} and {facts['sha256']}")


def _cmd_check_bundles(env: dict, transport, run_gh) -> None:
    done = check_bundles(_need(env, "PROVENANCE_BUNDLE"), _need(env, "BINDING_BUNDLE"), **_facts(env))
    _say(f"both statements name this installer, and the second this tag and commit: {', '.join(done)}")


def _cmd_draft(env: dict, transport, run_gh) -> None:
    result = draft_release(_api(env, transport), tag=_need(env, "TAG"), source=_need(env, "SOURCE"), version=_need(env, "VERSION"),
                           repository=_need(env, "GITHUB_REPOSITORY"), run_id=_need(env, "GITHUB_RUN_ID"),
                           run_attempt=_need(env, "GITHUB_RUN_ATTEMPT"), sha256=_need(env, "EXPECTED_SHA256"),
                           installer_dir=_need(env, "INSTALLER_DIR"), id_file=_need(env, "DRAFT_ID_FILE"))
    _say(result["summary"])
    _outputs(env, {"draft-id": str(result["id"]), "sha256": result["sha256"]})
    if env.get("GITHUB_STEP_SUMMARY"):
        with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8", newline="\n") as out:
            out.write("### Draft release\n\n" + "".join(f"- {line}\n" for line in result["summary"].split("\n")))


def _cmd_discard_draft(env: dict, transport, run_gh) -> None:
    deleted = discard_draft(_api(env, transport), _need(env, "DRAFT_ID_FILE"))
    _say("no draft to delete" if deleted is None else f"deleted draft {deleted}")


class _GhApi:
    """Reads the two ref calls ``peel_tag_api`` makes through ``gh api``, so the person who runs ``verify`` uses gh's own sign-in
    and no token passes through the guard. Any other path is refused; a gh failure is a plain refusal (a 404 keeps its status)."""

    _PATHS = re.compile(r"git/ref/tags/v[0-9]+\.[0-9]+\.[0-9]+|git/tags/[0-9a-f]{40}")

    def __init__(self, repository: object, run_gh) -> None:
        self.repository = check_repository(repository)
        self._run_gh = run_gh

    def get(self, path: str):
        if self._PATHS.fullmatch(path) is None:
            raise Refused(f"the guard does not ask gh for {_show(path)}")
        answer = self._run_gh(["api", f"repos/{self.repository}/{path}"])
        if answer.returncode != 0:
            said = str(answer.stderr or "").strip()[:300]
            if "HTTP 404" in said:
                raise ApiError(f"GitHub answered 404 for {path}", 404)
            raise Refused(f"gh could not read {path} (exit {answer.returncode}): {said}")
        try:
            return json.loads(answer.stdout)
        except ValueError:
            raise Refused(f"gh printed no JSON for {path}") from None


def _cmd_verify(env: dict, transport, run_gh) -> None:
    # SOURCE is the person's own input (it may have been copied from the draft's body, which the release run wrote), so the
    # tag's commit is asked of GitHub here, through gh (the sign-in the person already has), and a SOURCE that differs is
    # refused before anything is verified, as site_build does.
    run_gh = run_gh or _default_gh
    _require_tag(_GhApi(_need(env, "GITHUB_REPOSITORY"), run_gh), _need(env, "TAG"), _need(env, "SOURCE"))
    result = verify_attestations(_need(env, "INSTALLER"), tag=_need(env, "TAG"), source=_need(env, "SOURCE"),
                                 version=_need(env, "VERSION"), repository=_need(env, "GITHUB_REPOSITORY"), run_gh=run_gh)
    _say(f"verified {result['name']} ({result['sha256']}) for: {', '.join(result['checked'])}")


COMMANDS = {
    "authorize": _cmd_authorize,
    "check-installer": _cmd_check_installer,
    "check-embedded-version": _cmd_check_embedded_version,
    "write-binding": _cmd_write_binding,
    "check-bundles": _cmd_check_bundles,
    "draft": _cmd_draft,
    "discard-draft": _cmd_discard_draft,
    "verify": _cmd_verify,
}


def main(argv: list[str] | None = None, env: dict | None = None, transport=None, run_gh=None) -> int:
    """Runs one command; returns the exit status. ``transport`` and ``run_gh`` are for tests."""
    argv = sys.argv[1:] if argv is None else argv
    env = dict(os.environ) if env is None else env
    command = COMMANDS.get(argv[0]) if len(argv) == 1 else None
    if command is None:
        print(f"release-guard: unknown command {_show(argv[0] if argv else '')}; use one of {', '.join(COMMANDS)}", file=sys.stderr)
        return 2
    try:
        command(env, transport, run_gh)
        return 0
    except Exception as error:  # a refusal, or anything unexpected: both stop the job, with the reason
        message = str(error) if isinstance(error, Refused) else f"{type(error).__name__}: {error}"
        token = env.get("GITHUB_TOKEN")
        if token:
            message = message.replace(token, "***")
        print(f"release-guard: {message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
