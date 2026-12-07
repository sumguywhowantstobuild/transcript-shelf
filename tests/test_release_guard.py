"""Release plan Task 3: what scripts/release_guard.py decides, run against made-up answers and throwaway git repositories.

The release workflow (.github/workflows/release.yml) runs this script from ``main``'s own checkout before anything is built,
signed or drafted, and again, as one downloaded file, in the two jobs that hold rights. Nothing here calls GitHub: a fake
transport answers in the shapes the API has (runs, jobs, tag refs, releases, assets), and every check that refuses is shown to
refuse on each way it can be wrong, with the count of the cases it covered (a count of zero would pass for any rule)."""

import base64
import hashlib
import importlib.util
import json
import os
import random
import re
import subprocess
import sys
import time
from functools import cache
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from transcript_shelf import net

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "release_guard.py"
REPO = "MU-owner/MU-repo"
MAIN = "refs/heads/main"
TOKEN_VALUE = "MU-" + "token-" + "x" * 12  # made up at test time; never a real key


@cache
def rg():
    """The guard, loaded when a test needs it (so a missing script fails these tests only)."""
    spec = importlib.util.spec_from_file_location("release_guard_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["release_guard_script"] = module
    spec.loader.exec_module(module)
    return module


def sha1_of(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---- git, in a place of its own ------------------------------------------------------------------------------------------

@pytest.fixture
def git_env(tmp_path):
    config = tmp_path / "gitconfig"
    config.write_text("[user]\n\tname = MU Author\n\temail = mu-author@example.invalid\n[commit]\n\tgpgsign = false\n"
                      "[tag]\n\tgpgsign = false\n[core]\n\tautocrlf = false\n\thooksPath = " + (tmp_path / "no-hooks").as_posix()
                      + "\n[init]\n\tdefaultBranch = main\n", encoding="utf-8")
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=str(config), GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
    return env


def git(repo: Path, env: dict, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), "-c", "log.showSignature=false", *args], env=env, capture_output=True,
                          text=True, stdin=subprocess.DEVNULL, check=True, timeout=120)
    return done.stdout.strip()


VERSION_FILE = "src/transcript_shelf/_version.py"


def commit_version(repo: Path, env: dict, version: str, message: str) -> str:
    target = repo / VERSION_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f'__version__ = "{version}"\n', encoding="utf-8", newline="\n")
    git(repo, env, "add", "--", VERSION_FILE)
    git(repo, env, "commit", "-q", "-m", message)
    return git(repo, env, "rev-parse", "HEAD")


class Shelf:
    """A repository: main with version 0.1.0 then 0.2.0, a side branch that forked after 0.1.0 and says 0.2.0, origin/main at
    main's head (what the workflow's full checkout gives), and HEAD on main's head (the workflow's own commit)."""

    def __init__(self, tmp_path: Path, env: dict):
        self.env = env
        self.path = tmp_path / "work"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.path)], env=env, check=True, capture_output=True)
        self.first = commit_version(self.path, env, "0.1.0", "first")
        git(self.path, env, "checkout", "-q", "-b", "side")
        self.side = commit_version(self.path, env, "0.2.0", "side work")
        git(self.path, env, "checkout", "-q", "main")
        self.second = commit_version(self.path, env, "0.2.0", "second")
        git(self.path, env, "update-ref", "refs/remotes/origin/main", self.second)
        self.git = rg().Git(self.path)

    def tag(self, name: str, commit: str, annotated: bool = False) -> str:
        if annotated:
            git(self.path, self.env, "tag", "-a", "-m", "release", name, commit)
        else:
            git(self.path, self.env, "tag", name, commit)
        return git(self.path, self.env, "rev-parse", name)

    def environ(self, tag: str = "v0.2.0", **change) -> dict:
        env = {"TAG": tag, "GITHUB_REPOSITORY": REPO, "GITHUB_REF": MAIN, "GITHUB_SHA": self.second,
               "GITHUB_WORKFLOW_REF": f"{REPO}/.github/workflows/release.yml@{MAIN}", "GITHUB_EVENT_NAME": "workflow_dispatch",
               "GITHUB_TOKEN": TOKEN_VALUE}
        env.update(change)
        return {name: value for name, value in env.items() if value is not None}


@pytest.fixture
def shelf(tmp_path, git_env):
    return Shelf(tmp_path, git_env)


# ---- a fake GitHub ------------------------------------------------------------------------------------------------------------

def run_row(sha: str, id: int = 500, attempt: int = 1, event: str = "push", branch: str = "main", status: str = "completed",
            conclusion: str | None = "success", repo: str = REPO, head_repo: str = REPO) -> dict:
    return {"id": id, "head_sha": sha, "event": event, "head_branch": branch, "status": status, "conclusion": conclusion,
            "run_attempt": attempt, "repository": {"full_name": repo}, "head_repository": {"full_name": head_repo}}


def job_row(name: str, sha: str, run_id: int = 500, attempt: int = 1, status: str = "completed",
            conclusion: str | None = "success") -> dict:
    return {"id": hash((name, run_id, attempt)) & 0xFFFFFF, "run_id": run_id, "run_attempt": attempt, "head_sha": sha,
            "name": name, "status": status, "conclusion": conclusion}


class FakeGitHub:
    """Answers the calls the guard makes, in the shapes GitHub answers them. ``calls`` lists every request; ``before`` holds
    functions run before each request (with the request's number), so a test can change the world part-way through."""

    def __init__(self):
        self.runs: list[dict] = []
        self.jobs: dict[tuple[int, int], list[dict]] = {}
        self.tag_refs: dict[str, dict] = {}  # tag -> {"type": "commit"|"tag", "sha": ...}
        self.tag_objects: dict[str, dict] = {}  # annotated tag object sha -> {"type": ..., "sha": ...}
        self.releases: dict[int, dict] = {}
        self.assets: dict[int, dict] = {}
        self.next_id = 1000
        self.calls: list[tuple[str, str]] = []
        self.before = []
        self.ignore_run_filters = False
        self.extra_total = 0  # GitHub claims this many more runs than it lists
        self.extra_jobs_total = 0  # ... and this many more jobs
        self.break_upload_of: str | None = None
        self.corrupt_download_of: str | None = None
        self.tampered_digest_of: str | None = None
        self.publish_on_upload = False

    # -- setting up
    def good_ci(self, sha: str, run_id: int = 500, attempt: int = 1) -> None:
        self.runs.append(run_row(sha, id=run_id, attempt=attempt))
        self.jobs[(run_id, attempt)] = [job_row(name, sha, run_id, attempt) for name in rg().CI_JOBS]

    def tag_at(self, tag: str, commit: str) -> None:
        self.tag_refs[tag] = {"type": "commit", "sha": commit}

    def annotated_tag_at(self, tag: str, commit: str) -> str:
        object_sha = sha1_of(f"tag-object-{tag}-{commit}")
        self.tag_refs[tag] = {"type": "tag", "sha": object_sha}
        self.tag_objects[object_sha] = {"type": "commit", "sha": commit}
        return object_sha

    def add_release(self, tag: str, draft: bool = False, prerelease: bool = False) -> int:
        self.next_id += 1
        self.releases[self.next_id] = {"id": self.next_id, "tag_name": tag, "draft": draft, "prerelease": prerelease}
        return self.next_id

    # -- the transport
    def __call__(self, method: str, url: str, headers: dict, body: bytes | None):
        self.calls.append((method, url))
        for hook in list(self.before):
            hook(self, len(self.calls), method, url)
        assert headers.get("authorization") == f"Bearer {TOKEN_VALUE}" or "storage.example.invalid" in url, url
        parts = urlsplit(url)
        path, query = parts.path, {k: v[0] for k, v in parse_qs(parts.query).items()}
        reply = rg().Reply
        if parts.netloc == "storage.example.invalid":
            asset = self.assets[int(path.rsplit("/", 1)[1])]
            data = asset["bytes"]
            if self.corrupt_download_of == asset["name"]:
                data = data + b"x"
            return reply(200, {}, data)
        assert parts.netloc in ("api.github.com", "uploads.github.com"), url
        base = f"/repos/{REPO}/"
        assert path.startswith(base), path
        rest = path[len(base):]

        def page(items: list, key: str | None):
            size, number = int(query.get("per_page", 30)), int(query.get("page", 1))
            chunk = items[(number - 1) * size:number * size]
            extra = {"workflow_runs": self.extra_total, "jobs": self.extra_jobs_total}.get(key, 0)
            data = {"total_count": len(items) + extra, key: chunk} if key else chunk
            return reply(200, {}, json.dumps(data).encode())

        def answer(status: int, data=None):
            return reply(status, {}, b"" if data is None else json.dumps(data).encode())

        if method == "GET" and rest == "actions/workflows/ci.yml/runs":
            runs = list(self.runs)
            if not self.ignore_run_filters:
                runs = [r for r in runs if r["head_sha"] == query.get("head_sha", r["head_sha"])
                        and r["event"] == query.get("event", r["event"]) and r["head_branch"] == query.get("branch", r["head_branch"])]
            return page(runs, "workflow_runs")
        found = re.fullmatch(r"actions/runs/(\d+)/attempts/(\d+)/jobs", rest)
        if method == "GET" and found:
            return page(self.jobs.get((int(found[1]), int(found[2])), []), "jobs")
        found = re.fullmatch(r"git/ref/tags/(.+)", rest)
        if method == "GET" and found:
            ref = self.tag_refs.get(found[1])
            return answer(200, {"ref": f"refs/tags/{found[1]}", "object": ref}) if ref else answer(404, {"message": "Not Found"})
        found = re.fullmatch(r"git/tags/([0-9a-f]{40})", rest)
        if method == "GET" and found:
            return answer(200, {"object": self.tag_objects[found[1]]})
        if method == "GET" and rest == "releases":
            return page(sorted(self.releases.values(), key=lambda r: -r["id"]), None)
        if method == "POST" and rest == "releases":
            sent = json.loads(body)
            self.next_id += 1
            release = {"id": self.next_id, "tag_name": sent["tag_name"], "name": sent.get("name"), "body": sent.get("body"),
                       "draft": sent["draft"], "prerelease": sent["prerelease"], "target_commitish": sent.get("target_commitish")}
            self.releases[self.next_id] = release
            return answer(201, release)
        found = re.fullmatch(r"releases/(\d+)", rest)
        if found and method == "GET":
            release = self.releases.get(int(found[1]))
            return answer(200, release) if release else answer(404, {"message": "Not Found"})
        if found and method == "DELETE":
            if int(found[1]) not in self.releases:
                return answer(404, {"message": "Not Found"})
            del self.releases[int(found[1])]
            return answer(204)
        found = re.fullmatch(r"releases/(\d+)/assets", rest)
        if found and method == "POST":
            name = query["name"]
            if self.break_upload_of == name:
                return answer(422, {"message": "Validation Failed"})
            self.next_id += 1
            digest = f"sha256:{sha256_of(body)}"
            self.assets[self.next_id] = {"id": self.next_id, "name": name, "bytes": body, "release": int(found[1]), "digest": digest}
            if self.tampered_digest_of == name:
                self.assets[self.next_id]["digest"] = "sha256:" + "0" * 64
            if self.publish_on_upload:
                self.releases[int(found[1])]["draft"] = False
            return answer(201, {"id": self.next_id, "name": name})
        if found and method == "GET":
            mine = [{"id": a["id"], "name": a["name"], "digest": a["digest"]} for a in self.assets.values() if a["release"] == int(found[1])]
            return page(mine, None)
        found = re.fullmatch(r"releases/assets/(\d+)", rest)
        if found and method == "GET":
            assert headers.get("accept") == "application/octet-stream"
            return reply(302, {"location": f"https://storage.example.invalid/blob/{found[1]}"}, b"")
        raise AssertionError(f"unexpected request {method} {url}")

    def mutating_calls(self) -> list[tuple[str, str]]:
        return [call for call in self.calls if call[0] != "GET"]


def api_for(fake: FakeGitHub):
    return rg().Api(TOKEN_VALUE, REPO, transport=fake)


def ready(shelf: Shelf, tag: str = "v0.2.0") -> tuple[FakeGitHub, str]:
    """A world where the tag is on main at a version that agrees, with a clean CI push run."""
    fake = FakeGitHub()
    shelf.tag(tag, shelf.second)
    fake.good_ci(shelf.second)
    fake.tag_at(tag, shelf.second)
    return fake, shelf.second


def refused_with(call, fragment: str) -> str:
    """The refusal's message when ``call()`` is refused, and it holds ``fragment``."""
    with pytest.raises(rg().Refused) as caught:
        call()
    assert fragment.lower() in str(caught.value).lower(), (fragment, str(caught.value))
    return str(caught.value)


# ---- the shapes ----------------------------------------------------------------------------------------------------------------

def test_the_tag_shape_is_an_allow_list_and_the_names_match_the_version_check():
    ok = ["v0.0.0", "v0.2.0", "v1.10.200", "v123456789.0.1"]
    assert [rg().parse_tag(tag) for tag in ok] == ["0.0.0", "0.2.0", "1.10.200", "123456789.0.1"]
    bad = ["", "0.2.0", "V0.2.0", "v0.2", "v0.2.0.1", "v0.2.0-rc1", "v0.2.0+build", "v01.2.3", "v1.02.3", "v1.2.03", " v0.2.0", "v0.2.0 ",
           "v0.2.0\n", "v1234567890.0.0", "v-1.0.0", "v0.2.x", "main", "refs/tags/v0.2.0", "v0.2.0/../x", "v٣.0.0", "v0.2.0\x00", None, 5]
    for tag in bad:
        with pytest.raises(rg().Refused):
            rg().parse_tag(tag)
    # What the guard accepts, the app's own version check reads as the same three numbers (the release's tag_name is what it reads).
    for tag in ok:
        assert net.parse_version(tag) == tuple(int(part) for part in rg().parse_tag(tag).split("."))
    assert len(ok) + len(bad) == 27


def test_the_shape_checks_are_fast_on_hostile_input():
    """An allow-list of shapes that cannot hang: many passing inputs and long ones, the slowest measured."""
    rng = random.Random(7)
    slowest = 0.0
    count = 0
    for _ in range(3000):
        tag = f"v{rng.randrange(0, 10**9)}.{rng.randrange(0, 10**9)}.{rng.randrange(0, 10**9)}"
        started = time.perf_counter()
        assert rg().parse_tag(tag) == tag[1:]
        slowest = max(slowest, time.perf_counter() - started)
        count += 1
    for hostile in ("v" + "1." * 50000, "v" + "9" * 200000 + ".0.0", "v0.0.0" + "0" * 200000, "v" + "0" * 200000, "٣" * 100000):
        started = time.perf_counter()
        with pytest.raises(rg().Refused):
            rg().parse_tag(hostile)
        slowest = max(slowest, time.perf_counter() - started)
        count += 1
        started = time.perf_counter()
        with pytest.raises(rg().Refused):
            rg().check_repository(hostile)
        slowest = max(slowest, time.perf_counter() - started)
    assert count == 3005 and slowest < 0.2, slowest


def test_the_repository_shape_is_owner_slash_name_and_nothing_else():
    for good in ("MU-owner/MU-repo", "a/b", "A_b.c-d/e.f_g-h"):
        assert rg().check_repository(good) == good
    bad = ["", "owner", "owner/", "/name", "a/b/c", "a/..", "../b", "a/.", "a b/c", "a/b c", "a/b\n", "a/b?x=1", "a/b#x", "a@b/c",
           "o/n" + "x" * 101, None, 3]
    for repository in bad:
        with pytest.raises(rg().Refused):
            rg().check_repository(repository)
    assert len(bad) == 17


def test_the_apps_version_is_read_from_the_package_source_without_running_it():
    assert rg().app_version('__version__ = "0.2.0"\n') == "0.2.0"
    assert rg().app_version('"""doc"""\n__version__ = "10.20.30"  # note\nOTHER = 1\n') == "10.20.30"
    for text in ("", "x = 1\n", '__version__ = "0.2"\n', '__version__ = "0.2.0-rc1"\n', '__version__ = "v0.2.0"\n', '__version__ = 5\n',
                 '__version__ = "0.2.0"\n__version__ = "0.2.1"\n', "__version__ = (\n", '__version__ = "0.2.0" + ""\n',
                 'def f():\n    __version__ = "0.2.0"\n', '__version__ = "00.2.0"\n'):
        with pytest.raises(rg().Refused):
            rg().app_version(text)


# ---- the Api: reading everything, never a partial list --------------------------------------------------------------------------

def test_the_api_reads_every_page_and_refuses_a_partial_list():
    fake = FakeGitHub()
    for number in range(250):
        fake.releases[number + 1] = {"id": number + 1, "tag_name": f"v0.0.{number}", "draft": False, "prerelease": False}
    assert len(api_for(fake).list("releases")) == 250
    assert len([c for c in fake.calls if "releases?" in c[1]]) == 3  # 100 + 100 + 50: read until the list ends
    fake = FakeGitHub()
    fake.good_ci("a" * 40)
    fake.extra_total = 3  # GitHub says there are more runs than it showed
    refused_with(lambda: api_for(fake).list("actions/workflows/ci.yml/runs?branch=main", "workflow_runs"), "incomplete")
    for bad in ({"workflow_runs": "no"}, {"other": []}):
        broken = lambda m, u, h, b: rg().Reply(200, {}, json.dumps(bad).encode())  # noqa: E731
        refused_with(lambda broken=broken: rg().Api(TOKEN_VALUE, REPO, transport=broken).list("x", "workflow_runs"), "no list")
    forever = lambda m, u, h, b: rg().Reply(200, {}, json.dumps([{"a": 1}] * 100).encode())  # noqa: E731  (a list that never ends)
    refused_with(lambda: rg().Api(TOKEN_VALUE, REPO, transport=forever).list("releases"), "pages")


def test_the_api_never_follows_a_redirect_with_the_token_and_never_leaks_the_token_in_a_message():
    seen = []

    def transport(method, url, headers, body):
        seen.append((method, url, dict(headers)))
        if "storage" not in url:
            return rg().Reply(302, {"location": "http://storage.example.invalid/blob"}, b"")
        return rg().Reply(200, {}, b"data")

    refused_with(lambda: rg().Api(TOKEN_VALUE, REPO, transport=transport).download(7), "not https")
    assert len(seen) == 1  # the plain-http address was never requested
    secure = lambda m, u, h, b: rg().Reply(302, {"location": "https://storage.example.invalid/blob"}, b"") if "api.github" in u else seen.append(h) or rg().Reply(200, {}, b"data")  # noqa: E731
    assert rg().Api(TOKEN_VALUE, REPO, transport=secure).download(7) == b"data"
    assert "authorization" not in {name.lower() for name in seen[-1]}  # the storage address gets no token
    for wrong in (0, -1, "7", True, None, 1.5):
        with pytest.raises(rg().Refused):
            rg().Api(TOKEN_VALUE, REPO, transport=secure).download(wrong)
    with pytest.raises(rg().Refused):
        rg().Api("", REPO, transport=secure)
    for name in ("a b.exe", "../x", "a/b", "", "x" * 121, "a?b", "a\nb"):
        with pytest.raises(rg().Refused):
            rg().Api(TOKEN_VALUE, REPO, transport=secure).upload(5, name, b"x")


# ---- release_runs_only_from_mains_workflow ----------------------------------------------------------------------------------------

def test_release_runs_only_from_mains_workflow(shelf):
    fake, source = ready(shelf)
    good = rg().authorize(shelf.environ(), shelf.git, api_for(fake))
    assert good["tag"] == "v0.2.0" and good["source"] == source and good["version"] == "0.2.0" and len(good["ci_jobs"]) == len(rg().CI_JOBS) > 5
    refused = 0
    for change, fragment in (
        ({"GITHUB_REF": "refs/heads/side"}, "only from main"),
        ({"GITHUB_REF": "refs/tags/v0.2.0"}, "only from main"),
        ({"GITHUB_REF": "refs/pull/3/merge"}, "only from main"),
        ({"GITHUB_REF": "refs/heads/main2"}, "only from main"),
        ({"GITHUB_REF": None}, "only from main"),
        ({"GITHUB_WORKFLOW_REF": f"{REPO}/.github/workflows/release.yml@refs/heads/side"}, "release.yml on main"),
        ({"GITHUB_WORKFLOW_REF": f"{REPO}/.github/workflows/other.yml@{MAIN}"}, "release.yml on main"),
        ({"GITHUB_WORKFLOW_REF": f"MU-other/MU-repo/.github/workflows/release.yml@{MAIN}"}, "release.yml on main"),
        ({"GITHUB_WORKFLOW_REF": None}, "release.yml on main"),
        ({"GITHUB_EVENT_NAME": "push"}, "workflow_dispatch"),
        ({"GITHUB_EVENT_NAME": "pull_request"}, "workflow_dispatch"),
        ({"GITHUB_EVENT_NAME": None}, "workflow_dispatch"),
        ({"GITHUB_SHA": shelf.first}, "checked out"),  # the checkout is not the workflow's own commit
        ({"GITHUB_SHA": "abc"}, "full commit hash"),
        ({"GITHUB_SHA": None}, "full commit hash"),
    ):
        refused_with(lambda change=change: rg().authorize(shelf.environ(**change), shelf.git, api_for(fake)), fragment)
        refused += 1
    assert refused == 15
    assert fake.mutating_calls() == []  # the guard only ever reads


def test_the_workflow_commit_must_be_on_main_and_the_checkout_full(shelf, git_env, tmp_path):
    fake, _ = ready(shelf)
    # A workflow commit that is not main's: origin/main is behind it (a branch's commit with a main-named ref).
    git(shelf.path, git_env, "update-ref", "refs/remotes/origin/main", shelf.first)
    refused_with(lambda: rg().authorize(shelf.environ(), shelf.git, api_for(fake)), "not on main")
    git(shelf.path, git_env, "update-ref", "-d", "refs/remotes/origin/main")
    refused_with(lambda: rg().authorize(shelf.environ(), shelf.git, api_for(fake)), "origin/main is missing")
    git(shelf.path, git_env, "update-ref", "refs/remotes/origin/main", shelf.second)
    # A shallow checkout cannot tell whether the tag is on main, so it is refused.
    shallow = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", shelf.path.resolve().as_uri(), str(shallow)], env=git_env, check=True,
                   capture_output=True, timeout=120)
    git(shallow, git_env, "fetch", "-q", "--depth", "1", "origin", "refs/tags/v0.2.0:refs/tags/v0.2.0")
    refused_with(lambda: rg().authorize(shelf.environ(), rg().Git(shallow), api_for(fake)), "shallow")


# ---- release_refuses_a_tag_not_on_main -----------------------------------------------------------------------------------------

def test_release_refuses_a_tag_not_on_main(shelf, git_env):
    fake = FakeGitHub()
    fake.good_ci(shelf.second)
    fake.good_ci(shelf.side, run_id=501)
    shelf.tag("v0.2.0", shelf.side)  # a tag on a side branch, not reachable from main
    refused_with(lambda: rg().authorize(shelf.environ(), shelf.git, api_for(fake)), "not on main")
    git(shelf.path, git_env, "tag", "-d", "v0.2.0")
    shelf.tag("v0.2.0", shelf.side, annotated=True)  # annotated: peeled to the commit, still off main
    refused_with(lambda: rg().authorize(shelf.environ(), shelf.git, api_for(fake)), "not on main")
    git(shelf.path, git_env, "tag", "-d", "v0.2.0")
    # A tag that is on main passes whichever way it is made, and the source is the peeled commit, never the tag object.
    for annotated in (False, True):
        object_sha = shelf.tag("v0.2.0", shelf.second, annotated=annotated)
        result = rg().authorize(shelf.environ(), shelf.git, api_for(fake))
        assert result["source"] == shelf.second and (annotated is False or object_sha != shelf.second)
        git(shelf.path, git_env, "tag", "-d", "v0.2.0")
    # An older commit of main (an ancestor) is on main too, when its version agrees.
    shelf.tag("v0.1.0", shelf.first)
    fake.good_ci(shelf.first, run_id=502)
    assert rg().authorize(shelf.environ("v0.1.0"), shelf.git, api_for(fake))["source"] == shelf.first
    # A tag that does not exist, a malformed one, and one that names no commit are refused.
    refused_with(lambda: rg().authorize(shelf.environ("v9.9.9"), shelf.git, api_for(fake)), "not found")
    for tag in ("v0.2.0-rc1", "0.2.0", "main", "v0.2"):
        refused_with(lambda tag=tag: rg().authorize(shelf.environ(tag), shelf.git, api_for(fake)), "release tag must be")
    tree = git(shelf.path, git_env, "rev-parse", f"{shelf.second}^{{tree}}")
    git(shelf.path, git_env, "tag", "v7.0.0", tree)
    refused_with(lambda: rg().authorize(shelf.environ("v7.0.0"), shelf.git, api_for(fake)), "git rev-parse failed")


# ---- authorize_refuses_a_tag_that_differs_from_the_app_version -----------------------------------------------------------------

def test_authorize_refuses_a_tag_that_differs_from_the_app_version(shelf, git_env):
    fake = FakeGitHub()
    fake.good_ci(shelf.second)
    shelf.tag("v0.2.1", shelf.second)  # the code at that commit says 0.2.0
    refused_with(lambda: rg().authorize(shelf.environ("v0.2.1"), shelf.git, api_for(fake)), "the tag says version 0.2.1 but")
    shelf.tag("v0.2.0", shelf.second)
    assert rg().authorize(shelf.environ(), shelf.git, api_for(fake))["version"] == "0.2.0"
    # The version is read at the tag's commit, not at the checkout's head: the head moves on to 0.3.0, the tag stays at 0.2.0.
    head = commit_version(shelf.path, git_env, "0.3.0", "later")
    git(shelf.path, git_env, "update-ref", "refs/remotes/origin/main", head)
    fake.good_ci(head, run_id=510)
    env = shelf.environ(GITHUB_SHA=head)
    assert rg().authorize(env, rg().Git(shelf.path), api_for(fake))["source"] == shelf.second
    refused_with(lambda: rg().authorize(shelf.environ("v0.3.0", GITHUB_SHA=head), rg().Git(shelf.path), api_for(fake)), "not found")
    shelf.tag("v0.3.0", shelf.second)  # tag says 0.3.0, the commit it names says 0.2.0
    refused_with(lambda: rg().authorize(shelf.environ("v0.3.0", GITHUB_SHA=head), rg().Git(shelf.path), api_for(fake)), "but")
    # A commit whose version file is missing or unreadable is refused, never read as "no version to compare".
    git(shelf.path, git_env, "rm", "-q", "--", VERSION_FILE)
    git(shelf.path, git_env, "commit", "-q", "-m", "no version")
    gone = git(shelf.path, git_env, "rev-parse", "HEAD")
    git(shelf.path, git_env, "update-ref", "refs/remotes/origin/main", gone)
    fake.good_ci(gone, run_id=511)
    git(shelf.path, git_env, "tag", "v0.4.0", gone)
    refused_with(lambda: rg().authorize(shelf.environ("v0.4.0", GITHUB_SHA=gone), rg().Git(shelf.path), api_for(fake)), "git show failed")


# ---- release_refuses_unless_every_ci_job_passed ---------------------------------------------------------------------------------

def test_release_refuses_unless_every_ci_job_passed(shelf):
    names = list(rg().CI_JOBS)
    sha = shelf.second

    def passes(fake):
        return rg().check_ci(api_for(fake), REPO, sha)

    fake = FakeGitHub()
    fake.good_ci(sha)
    assert passes(fake) == names and len(names) >= 6  # a clean run: every job named, counted

    cases: list[tuple[str, object, str]] = []

    def case(label, fragment, build):
        cases.append((label, build, fragment))

    def mutate_job(name, **fields):
        def build(fake):
            for job in fake.jobs[(500, 1)]:
                if job["name"] == name:
                    job.update(fields)
        return build

    def drop_job(name):
        def build(fake):
            fake.jobs[(500, 1)] = [j for j in fake.jobs[(500, 1)] if j["name"] != name]
        return build

    for name in names:
        case(f"{name}: missing", "is missing from the run", drop_job(name))
        case(f"{name}: skipped", "skipped, not success", mutate_job(name, conclusion="skipped"))
        case(f"{name}: cancelled", "cancelled, not success", mutate_job(name, conclusion="cancelled"))
        case(f"{name}: failed", "failure, not success", mutate_job(name, conclusion="failure"))
        case(f"{name}: still running", "not finished", mutate_job(name, status="in_progress", conclusion=None))
        case(f"{name}: queued", "not finished", mutate_job(name, status="queued", conclusion=None))
        case(f"{name}: a stale attempt", "stale", mutate_job(name, run_attempt=0))
        case(f"{name}: another run's job", "stale", mutate_job(name, run_id=499))
        case(f"{name}: another commit's job", "another commit", mutate_job(name, head_sha="b" * 40))
        case(f"{name}: listed twice", "appears twice", lambda fake, name=name: fake.jobs[(500, 1)].append(job_row(name, sha)))
    case("no jobs at all", "lists no jobs", lambda fake: fake.jobs.update({(500, 1): []}))
    case("the run itself failed", "ended as failure", lambda fake: fake.runs[0].update(conclusion="failure"))
    case("the run was cancelled", "ended as cancelled", lambda fake: fake.runs[0].update(conclusion="cancelled"))
    case("the run is still going", "still in progress", lambda fake: fake.runs[0].update(status="in_progress", conclusion=None))
    case("the run is queued", "still in progress", lambda fake: fake.runs[0].update(status="queued", conclusion=None))
    case("only a pull request run", "no push run", lambda fake: fake.runs[0].update(event="pull_request"))
    case("only a manual run", "no push run", lambda fake: fake.runs[0].update(event="workflow_dispatch"))
    case("a green run under another ref", "no push run", lambda fake: fake.runs[0].update(head_branch="side"))
    case("a green run on a tag ref", "no push run", lambda fake: fake.runs[0].update(head_branch="v0.2.0"))
    case("a green run for another commit", "no push run", lambda fake: fake.runs[0].update(head_sha="c" * 40))
    case("a green run of another repository", "no push run", lambda fake: fake.runs[0].update(repository={"full_name": "MU-other/MU-repo"}))
    case("a green run from a fork", "no push run", lambda fake: fake.runs[0].update(head_repository={"full_name": "MU-fork/MU-repo"}))
    case("a run with no repository named", "no push run", lambda fake: fake.runs[0].pop("repository"))
    case("a run without an attempt", "no usable id or attempt", lambda fake: fake.runs[0].update(run_attempt=None))
    case("no run at all", "no push run", lambda fake: fake.runs.clear())
    case("a newer run that failed", "newest ci run (501) ended as failure",
         lambda fake: fake.runs.append(run_row(sha, id=501, conclusion="failure")))
    case("a newer run that is going", "still in progress",
         lambda fake: fake.runs.append(run_row(sha, id=501, status="in_progress", conclusion=None)))
    case("a partial list of runs (more exist than were listed)", "incomplete", lambda fake: setattr(fake, "extra_total", 2))
    case("a partial list of jobs (more exist than were listed)", "incomplete", lambda fake: setattr(fake, "extra_jobs_total", 2))
    refused = 0
    for label, build, fragment in cases:
        broken = FakeGitHub()
        broken.good_ci(sha)
        build(broken)
        message = refused_with(lambda broken=broken: passes(broken), fragment)
        assert label or message
        if "list of jobs" in label:
            # The refusal must come from the jobs listing itself: the request for the jobs was made, and it is the last call.
            assert "/jobs" in broken.calls[-1][1], (label, broken.calls[-1])
        refused += 1
    assert refused == len(names) * 10 + 19 == len(cases)

    # The API's own filter is not trusted: with it ignored (every run listed), the other refs and events still do not count.
    mixed = FakeGitHub()
    mixed.ignore_run_filters = True
    mixed.good_ci(sha)
    mixed.runs.append(run_row(sha, id=900, event="pull_request"))
    mixed.runs.append(run_row(sha, id=901, branch="side"))
    mixed.runs.append(run_row("d" * 40, id=902, conclusion="failure"))
    assert passes(mixed) == names

    # A re-run of the whole run (a newer attempt) is read on its own attempt: the old attempt's jobs are never mixed in.
    rerun = FakeGitHub()
    rerun.good_ci(sha)
    rerun.runs[0]["run_attempt"] = 2
    rerun.jobs[(500, 2)] = [job_row(name, sha, 500, 2) for name in names]
    assert passes(rerun) == names
    rerun.jobs[(500, 2)][0]["conclusion"] = "failure"
    refused_with(lambda: passes(rerun), "failure, not success")
    # "Re-run failed jobs" leaves the others on attempt 1: that reads as stale, and the message names the way back.
    partial_rerun = FakeGitHub()
    partial_rerun.good_ci(sha)
    partial_rerun.runs[0]["run_attempt"] = 2
    partial_rerun.jobs[(500, 2)] = [job_row(name, sha, 500, 1 if index else 2) for index, name in enumerate(names)]
    assert "Re-run all jobs" in refused_with(lambda: passes(partial_rerun), "stale")

    # A newer run appears while the jobs are being read: the answer changed under the guard, so it refuses.
    moving = FakeGitHub()
    moving.good_ci(sha)

    def new_run_on_jobs(fake, number, method, url):
        if "/jobs" in url and not getattr(fake, "_done", False):
            fake._done = True
            fake.runs.append(run_row(sha, id=501, attempt=1))
            fake.jobs[(501, 1)] = [job_row(name, sha, 501, 1) for name in names]

    moving.before.append(new_run_on_jobs)
    refused_with(lambda: passes(moving), "ci changed while it was being read")

    # The same when a re-run of the same run starts: its attempt number changes between the two reads.
    flipping = FakeGitHub()
    flipping.good_ci(sha)

    def new_attempt(fake, number, method, url):
        if "/jobs" in url and not getattr(fake, "_done", False):
            fake._done = True
            fake.runs[0]["run_attempt"] = 2
            fake.jobs[(500, 2)] = [job_row(name, sha, 500, 2) for name in names]

    flipping.before.append(new_attempt)
    refused_with(lambda: passes(flipping), "ci changed while it was being read")

    # A failure in an older run does not matter once a newer one passed: the newest decides.
    older_failed = FakeGitHub()
    older_failed.good_ci(sha, run_id=400)
    older_failed.runs[0]["conclusion"] = "failure"
    older_failed.good_ci(sha, run_id=500)
    assert passes(older_failed) == names

    # With a CI that is not clean, authorize stops before it names any later job: nothing is built from this.
    fake, _ = ready(shelf)
    fake.jobs[(500, 1)][0]["conclusion"] = "failure"
    refused_with(lambda: rg().authorize(shelf.environ(), shelf.git, api_for(fake)), "ci is not clean")


def test_a_comparison_that_found_nothing_does_not_pass(shelf):
    """The checks above count what they covered; here is the counter's own proof: an empty CI answer refuses, a wrong one
    refuses, and the right one passes with a count above zero (so a check that read nothing would not look like a pass)."""
    sha = shelf.second
    empty = FakeGitHub()
    refused_with(lambda: rg().check_ci(api_for(empty), REPO, sha), "no push run")
    wrong = FakeGitHub()
    wrong.good_ci("e" * 40)
    refused_with(lambda: rg().check_ci(api_for(wrong), REPO, sha), "no push run")
    right = FakeGitHub()
    right.good_ci(sha)
    assert len(rg().check_ci(api_for(right), REPO, sha)) > 0
    with pytest.raises(rg().Refused):
        rg().check_ci(api_for(right), REPO, "not-a-hash")


# ---- the installer files -------------------------------------------------------------------------------------------------------

def installer_dir(tmp_path: Path, version: str = "0.2.0", data: bytes = b"MU-installer bytes", sidecar: str | None = None,
                  extra: dict | None = None, name: str | None = None) -> tuple[Path, str]:
    folder = tmp_path / f"installer-{len(list(tmp_path.glob('installer-*')))}"
    folder.mkdir()
    file_name = name or f"TranscriptShelf-Setup-{version}.exe"
    (folder / file_name).write_bytes(data)
    digest = sha256_of(data)
    text = f"{digest} *{file_name}\n" if sidecar is None else sidecar
    if text:
        (folder / f"{file_name}.sha256").write_text(text, encoding="utf-8", newline="\n")
    for extra_name, content in (extra or {}).items():
        (folder / extra_name).write_bytes(content)
    return folder, digest


def test_the_installer_folder_holds_exactly_the_installer_and_its_sidecar_with_the_digest_the_build_output(tmp_path):
    folder, digest = installer_dir(tmp_path)
    found = rg().check_installer(folder, "0.2.0", digest)
    assert found["name"] == "TranscriptShelf-Setup-0.2.0.exe" and found["sha256"] == digest and found["digest"] == f"sha256:{digest}"
    assert found["sidecar_name"] == "TranscriptShelf-Setup-0.2.0.exe.sha256"
    other, other_digest = installer_dir(tmp_path, data=b"MU-another build")
    problems = 0
    for label, call, fragment in (
        ("a different digest than the build output", lambda: rg().check_installer(folder, "0.2.0", other_digest), "differs from the digest"),
        ("an expected digest that is not 64 lowercase hex", lambda: rg().check_installer(folder, "0.2.0", digest.upper()), "64 lowercase"),
        ("an expected digest of the wrong length", lambda: rg().check_installer(folder, "0.2.0", digest[:-1]), "64 lowercase"),
        ("the tag's version is not the installer's", lambda: rg().check_installer(folder, "0.2.1", digest), "expected TranscriptShelf-Setup-0.2.1.exe"),
        ("no folder", lambda: rg().check_installer(tmp_path / "missing", "0.2.0", digest), "no installer folder"),
        ("an empty folder", lambda: rg().check_installer(_empty(tmp_path), "0.2.0", digest), "exactly"),
        ("an extra file beside the two", lambda: rg().check_installer(installer_dir(tmp_path, extra={"notes.txt": b"x"})[0], "0.2.0", digest), "exactly"),
        ("no sidecar", lambda: rg().check_installer(installer_dir(tmp_path, sidecar="")[0], "0.2.0", digest), "exactly"),
        ("a sidecar for another digest", lambda: rg().check_installer(installer_dir(tmp_path, sidecar=f"{other_digest} *TranscriptShelf-Setup-0.2.0.exe\n")[0], "0.2.0", digest), "sidecar"),
        ("a sidecar naming another file", lambda: rg().check_installer(installer_dir(tmp_path, sidecar=f"{digest} *Other.exe\n")[0], "0.2.0", digest), "sidecar"),
        ("a sidecar with two lines", lambda: rg().check_installer(installer_dir(tmp_path, sidecar=f"{digest} *TranscriptShelf-Setup-0.2.0.exe\n{digest} *x\n")[0], "0.2.0", digest), "sidecar"),
        ("a sidecar in capitals", lambda: rg().check_installer(installer_dir(tmp_path, sidecar=f"{digest.upper()} *TranscriptShelf-Setup-0.2.0.exe\n")[0], "0.2.0", digest), "sidecar"),
        ("an installer under another name", lambda: rg().check_installer(installer_dir(tmp_path, name="Setup.exe")[0], "0.2.0", digest), "expected TranscriptShelf-Setup-0.2.0.exe"),
    ):
        refused_with(call, fragment)
        problems += 1
        assert label
    assert problems == 13
    # The sidecar build.ps1 writes ("<hash> *<name>") and the plain two-space form both read; a folder is never an installer.
    plain, plain_digest = installer_dir(tmp_path, sidecar=f"{sha256_of(b'MU-installer bytes')}  TranscriptShelf-Setup-0.2.0.exe\n")
    assert rg().check_installer(plain, "0.2.0", plain_digest)["sha256"] == plain_digest
    nested = tmp_path / "nested"
    (nested / "TranscriptShelf-Setup-0.2.0.exe").mkdir(parents=True)
    (nested / "TranscriptShelf-Setup-0.2.0.exe.sha256").write_text(f"{digest} *TranscriptShelf-Setup-0.2.0.exe\n")
    refused_with(lambda: rg().check_installer(nested, "0.2.0", digest), "is not a file")


def _empty(tmp_path: Path) -> Path:
    folder = tmp_path / "empty"
    folder.mkdir(exist_ok=True)
    return folder


def test_the_built_installers_version_is_the_tags():
    # As read from a real built installer (2026-12-05, Get-Item ... VersionInfo): Inno Setup pads both strings with spaces to a
    # fixed width (50 and 20 characters), so the padding is trimmed and nothing else is.
    real = {"productVersion": "0.2.0" + " " * 45, "fileVersion": "0.2.0" + " " * 15}
    assert len(real["productVersion"]) == 50 and len(real["fileVersion"]) == 20
    rg().check_installer_version("0.2.0", "TranscriptShelf-Setup-0.2.0.exe", real["productVersion"], real["fileVersion"])
    rg().check_installer_version("0.2.0", "TranscriptShelf-Setup-0.2.0.exe", "0.2.0", "0.2.0\x00\x00")
    wrong = 0
    for name, product, file in (
        ("TranscriptShelf-Setup-0.2.1.exe", "0.2.0", "0.2.0"),  # the file's name is another version's
        ("TranscriptShelf-Setup-0.2.0.exe", "0.2.1", "0.2.0"),
        ("TranscriptShelf-Setup-0.2.0.exe", "0.2.0", "0.2.1"),
        ("TranscriptShelf-Setup-0.2.0.exe", "0.2.0.0", "0.2.0"),  # a fourth number is a different string
        ("TranscriptShelf-Setup-0.2.0.exe", "0.2.0", "0.2.0.0"),
        ("TranscriptShelf-Setup-0.2.0.exe", " 0.2.0", "0.2.0"),  # leading space: only the padding at the end is trimmed
        ("TranscriptShelf-Setup-0.2.0.exe", "0.2.0", ""),
        ("TranscriptShelf-Setup-0.2.0.exe", "", "0.2.0"),
        ("TranscriptShelf-Setup-0.2.0.exe", None, "0.2.0"),
        ("TranscriptShelf-Setup-0.2.0.exe", "0.2.0", None),
        ("TranscriptShelf-Setup-0.2.0.exe", "0.2.0 beta", "0.2.0"),
        ("TranscriptShelf-Setup-0.2.0.exe", "v0.2.0", "0.2.0"),
        ("", "0.2.0", "0.2.0"),
        ("TranscriptShelf-Setup-0.2.0.exe.sha256", "0.2.0", "0.2.0"),
    ):
        with pytest.raises(rg().Refused):
            rg().check_installer_version("0.2.0", name, product, file)
        wrong += 1
    assert wrong == 14


# ---- the release statement -------------------------------------------------------------------------------------------------------

FACTS = {"tag": "v0.2.0", "source": "a" * 40, "version": "0.2.0", "repository": REPO, "name": "TranscriptShelf-Setup-0.2.0.exe",
         "sha256": "f" * 64}


def statement(predicate_type=None, name=None, digest=None, predicate=None, subjects=None) -> dict:
    predicate_type = predicate_type or rg().BINDING_PREDICATE_TYPE
    subject = {"name": name or FACTS["name"], "digest": {"sha256": digest or FACTS["sha256"]}}
    return {"_type": rg().STATEMENT_TYPE, "subject": subjects if subjects is not None else [subject], "predicateType": predicate_type,
            "predicate": predicate if predicate is not None else rg().binding_predicate(**FACTS)}


def bundle_text(statement_value: dict, **replace) -> str:
    payload = base64.b64encode(json.dumps(statement_value).encode()).decode()
    bundle = {"mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json",
              "verificationMaterial": {"certificate": {"rawBytes": "TVUtY2VydA=="}, "tlogEntries": [{"logIndex": "1"}]},
              "dsseEnvelope": {"payload": payload, "payloadType": "application/vnd.in-toto+json", "signatures": [{"sig": "TVUtc2ln"}]}}
    bundle.update(replace)
    return json.dumps({k: v for k, v in bundle.items() if v is not None})


def binding_expectation(**change) -> dict:
    facts = FACTS | change
    return {"name": facts["name"], "sha256": facts["sha256"], "predicate_type": rg().BINDING_PREDICATE_TYPE,
            "predicate": rg().binding_predicate(**facts)}


def test_the_release_statement_binds_tag_commit_and_digest():
    predicate = rg().binding_predicate(**FACTS)
    assert predicate == {"tag": "v0.2.0", "sourceCommit": "a" * 40, "version": "0.2.0", "repository": REPO,
                         "installer": {"name": FACTS["name"], "sha256": "f" * 64}}
    assert rg().check_bundle(bundle_text(statement()), binding_expectation())["predicateType"] == rg().BINDING_PREDICATE_TYPE
    # Each field of the statement, changed alone, is refused: the signed statement says this tag, this commit, this version,
    # this repository, this file and this digest, or it is not accepted.
    refused = 0
    for field, value in (("tag", "v0.2.1"), ("sourceCommit", "b" * 40), ("version", "0.2.1"), ("repository", "MU-other/MU-repo")):
        changed = dict(predicate, **{field: value})
        refused_with(lambda changed=changed: rg().check_bundle(bundle_text(statement(predicate=changed)), binding_expectation()), field)
        refused += 1
    for inner, value in (("name", "Other.exe"), ("sha256", "0" * 64)):
        changed = dict(predicate, installer={**predicate["installer"], inner: value})
        refused_with(lambda changed=changed: rg().check_bundle(bundle_text(statement(predicate=changed)), binding_expectation()), inner)
        refused += 1
    refused_with(lambda: rg().check_bundle(bundle_text(statement(predicate=dict(predicate, extra="x"))), binding_expectation()), "extra")
    refused_with(lambda: rg().check_bundle(bundle_text(statement(predicate={k: v for k, v in predicate.items() if k != "tag"})),
                                           binding_expectation()), "tag")
    refused += 2
    # The subject: another digest, another name, none, two, and a digest of another algorithm.
    refused_with(lambda: rg().check_bundle(bundle_text(statement(digest="0" * 64)), binding_expectation()), "subject")
    refused_with(lambda: rg().check_bundle(bundle_text(statement(name="Other.exe")), binding_expectation()), "subject")
    refused_with(lambda: rg().check_bundle(bundle_text(statement(subjects=[])), binding_expectation()), "exactly one subject")
    two = [{"name": FACTS["name"], "digest": {"sha256": FACTS["sha256"]}}] * 2
    refused_with(lambda: rg().check_bundle(bundle_text(statement(subjects=two)), binding_expectation()), "exactly one subject")
    sha512 = [{"name": FACTS["name"], "digest": {"sha256": FACTS["sha256"], "sha512": "1" * 128}}]
    refused_with(lambda: rg().check_bundle(bundle_text(statement(subjects=sha512)), binding_expectation()), "subject")
    refused += 5
    # The type of the statement, and of the bundle around it.
    refused_with(lambda: rg().check_bundle(bundle_text(statement(predicate_type=rg().PROVENANCE_TYPE)), binding_expectation()), "predicate type")
    refused_with(lambda: rg().check_bundle(bundle_text({**statement(), "_type": "https://example.invalid/other"}), binding_expectation()), "in-toto")
    refused += 2
    for text, fragment in (("", "not JSON"), ("not json", "not JSON"), ("[]", "no signed envelope"), ("{}", "no signed envelope"),
                           (bundle_text(statement(), dsseEnvelope=None), "no signed envelope"),
                           (bundle_text(statement(), verificationMaterial=None), "verification material"),
                           (bundle_text(statement(), dsseEnvelope={"payload": "!!", "payloadType": "application/vnd.in-toto+json", "signatures": [{"sig": "x"}]}), "base64"),
                           (bundle_text(statement(), dsseEnvelope={"payload": base64.b64encode(b"[]").decode(), "payloadType": "application/vnd.in-toto+json", "signatures": [{"sig": "x"}]}), "in-toto v1"),
                           (bundle_text(statement(), dsseEnvelope={"payload": base64.b64encode(b"nope").decode(), "payloadType": "application/vnd.in-toto+json", "signatures": [{"sig": "x"}]}), "not JSON"),
                           (bundle_text(statement(), dsseEnvelope={"payload": base64.b64encode(b"{}").decode(), "payloadType": "text/plain", "signatures": [{"sig": "x"}]}), "payload type"),
                           (bundle_text(statement(), dsseEnvelope={"payload": base64.b64encode(b"{}").decode(), "payloadType": "application/vnd.in-toto+json", "signatures": []}), "no signature")):
        refused_with(lambda text=text: rg().check_bundle(text, binding_expectation()), fragment)
        refused += 1
    assert refused == 4 + 2 + 2 + 5 + 2 + 11 == 26


def test_write_binding_and_check_bundles_cover_both_statements_before_they_are_kept(tmp_path):
    out = tmp_path / "binding.json"
    rg().write_binding(out, **FACTS)
    assert json.loads(out.read_text(encoding="utf-8")) == rg().binding_predicate(**FACTS) and out.read_text(encoding="utf-8").endswith("\n")
    provenance = tmp_path / "provenance.json"
    binding = tmp_path / "binding-bundle.json"
    provenance.write_text(bundle_text(statement(predicate_type=rg().PROVENANCE_TYPE, predicate={"buildDefinition": {}})), encoding="utf-8")
    binding.write_text(bundle_text(statement()), encoding="utf-8")
    assert rg().check_bundles(provenance, binding, **FACTS) == [rg().PROVENANCE_TYPE, rg().BINDING_PREDICATE_TYPE]
    binding.write_text(bundle_text(statement(predicate=dict(rg().binding_predicate(**FACTS), tag="v9.9.9"))), encoding="utf-8")
    refused_with(lambda: rg().check_bundles(provenance, binding, **FACTS), "tag")
    binding.write_text(bundle_text(statement()), encoding="utf-8")
    provenance.write_text(bundle_text(statement(predicate_type=rg().PROVENANCE_TYPE, digest="0" * 64, predicate={})), encoding="utf-8")
    refused_with(lambda: rg().check_bundles(provenance, binding, **FACTS), "subject")
    provenance.write_text(bundle_text(statement()), encoding="utf-8")  # a binding statement given where the provenance belongs
    refused_with(lambda: rg().check_bundles(provenance, binding, **FACTS), "predicate type")
    for bad in ({"tag": "main"}, {"source": "abc"}, {"sha256": "F" * 64}, {"version": "0.2.1"}, {"name": "x.exe"}, {"repository": "nope"}):
        with pytest.raises(rg().Refused):
            rg().write_binding(tmp_path / "never.json", **(FACTS | bad))
    assert not (tmp_path / "never.json").exists()


# ---- the draft -----------------------------------------------------------------------------------------------------------------

def draft_args(tmp_path: Path, installer: Path, digest: str, **change) -> dict:
    args = {"tag": "v0.2.0", "source": "a" * 40, "version": "0.2.0", "repository": REPO, "run_id": "123456", "run_attempt": "1",
            "sha256": digest, "installer_dir": installer, "id_file": tmp_path / "draft-id.txt"}
    args.update(change)
    return args


def draft_world(tmp_path: Path, tag: str = "v0.2.0"):
    folder, digest = installer_dir(tmp_path)
    fake = FakeGitHub()
    fake.tag_at(tag, "a" * 40)
    return fake, folder, digest


def test_draft_refuses_when_a_release_for_the_tag_exists(tmp_path):
    cases = 0
    for label, kwargs in (("a published release", {}), ("a published pre-release", {"prerelease": True}),
                          ("a draft", {"draft": True}), ("a draft pre-release", {"draft": True, "prerelease": True})):
        fake, folder, digest = draft_world(tmp_path)
        existing = fake.add_release("v0.2.0", **kwargs)
        other = fake.add_release("v0.1.0", draft=True)
        refused_with(lambda: rg().draft_release(api_for(fake), **draft_args(tmp_path, folder, digest)), "already")
        assert fake.mutating_calls() == [], label  # nothing was created, uploaded or deleted
        assert set(fake.releases) == {existing, other}
        assert not (tmp_path / "draft-id.txt").exists()
        cases += 1
    assert cases == 4
    # A release of another tag is no obstacle; the draft is made as a draft pre-release, naming the tag as the check reads it.
    fake, folder, digest = draft_world(tmp_path)
    older = fake.add_release("v0.1.0")
    done = rg().draft_release(api_for(fake), **draft_args(tmp_path, folder, digest))
    assert fake.releases[older]["draft"] is False
    created = fake.releases[done["id"]]
    assert created["draft"] is True and created["prerelease"] is True and created["tag_name"] == "v0.2.0"
    # The tag has to exist, on the commit the guard authorized: a moved tag stops the draft before anything is made.
    fake, folder, digest = draft_world(tmp_path)
    fake.tag_at("v0.2.0", "b" * 40)
    refused_with(lambda: rg().draft_release(api_for(fake), **draft_args(tmp_path, folder, digest)), "moved")
    fake = FakeGitHub()
    refused_with(lambda: rg().draft_release(api_for(fake), **draft_args(tmp_path, folder, digest)), "not found on github")
    assert fake.mutating_calls() == []


def test_the_release_is_named_x_y_z_as_the_version_check_reads(tmp_path):
    fake, folder, digest = draft_world(tmp_path)
    done = rg().draft_release(api_for(fake), **draft_args(tmp_path, folder, digest))
    release = fake.releases[done["id"]]
    # The app reads the newest release's tag_name and takes it as vX.Y.Z or X.Y.Z.
    assert net.parse_version(release["tag_name"]) == (0, 2, 0)
    assert re.fullmatch(r"v\d+\.\d+\.\d+", release["tag_name"])
    assert release["name"] == "Transcript Shelf 0.2.0"
    assert release["target_commitish"] == "a" * 40  # the peeled commit, not a branch or the tag's name
    # The body names the digest, the commit and the run that made the draft (so a draft left behind is traceable).
    assert digest in release["body"] and "a" * 40 in release["body"] and "123456" in release["body"]
    # The version check really reads that: a newest release with this tag_name makes a newer version for an older app.
    answered = net.check_release("0.1.0", lambda method, path, key=None, body=None: net.Response(200, {"tag_name": release["tag_name"]}, {}))
    assert answered.state == "update" and answered.tag == "v0.2.0"


def test_the_version_check_never_offers_a_prerelease_or_draft(tmp_path):
    """GitHub's REST documentation for 'Get the latest release' (read 2026-12-05): 'the most recent non-prerelease, non-draft
    release', and 'Drafts and prereleases cannot be set as latest'. The app asks that one address, so what it can be offered is
    decided by the flags the release is made with: the guard only ever makes a draft that is also a pre-release."""
    assert net.RELEASES_PATH.endswith("/releases/latest") and "?" not in net.RELEASES_PATH
    releases = [{"tag_name": "v0.1.0", "draft": False, "prerelease": False, "created_at": "2026-01-01T00:00:00Z"},
                {"tag_name": "v0.2.0", "draft": False, "prerelease": True, "created_at": "2026-02-01T00:00:00Z"},
                {"tag_name": "v0.3.0", "draft": True, "prerelease": False, "created_at": "2026-03-01T00:00:00Z"},
                {"tag_name": "v0.4.0", "draft": True, "prerelease": True, "created_at": "2026-04-01T00:00:00Z"}]
    seen = []

    def github(method, path, key=None, body=None):
        seen.append((method, path, key, body))
        full = [r for r in releases if not r["prerelease"] and not r["draft"]]  # the documented rule
        return net.Response(200, max(full, key=lambda r: r["created_at"]), {}) if full else net.Response(404, None, {})

    assert net.check_release("0.0.1", github).tag == "v0.1.0"  # not the newer pre-release or the drafts
    assert net.check_release("0.1.0", github).state == "current"  # nothing newer is offered to an app that is up to date
    assert seen == [("GET", net.RELEASES_PATH, None, None)] * 2  # one address, no key, no listing of all releases
    releases[:] = releases[1:]
    assert net.check_release("0.0.1", github).state == "none"  # only a pre-release and drafts exist: nothing is offered
    # The guard makes drafts that are pre-releases, in the one place a release is created.
    fake, folder, digest = draft_world(tmp_path)
    done = rg().draft_release(api_for(fake), **draft_args(tmp_path, folder, digest))
    assert fake.releases[done["id"]]["draft"] is True and fake.releases[done["id"]]["prerelease"] is True
    source = SCRIPT.read_text(encoding="utf-8")
    assert len(re.findall(r'"prerelease":\s*True', source)) == 1 and len(re.findall(r'"draft":\s*True', source)) == 1
    assert "make_latest" not in source  # promoting it is a person's click, with GitHub's own default


def test_draft_is_verified_after_upload_or_only_its_own_draft_deleted(tmp_path):
    # The good run: two assets, each downloaded again and compared, the id written the moment the draft exists.
    fake, folder, digest = draft_world(tmp_path)
    done = rg().draft_release(api_for(fake), **draft_args(tmp_path, folder, digest))
    names = sorted(a["name"] for a in fake.assets.values())
    assert names == ["TranscriptShelf-Setup-0.2.0.exe", "TranscriptShelf-Setup-0.2.0.exe.sha256"] == sorted(done["assets"])
    assert (tmp_path / "draft-id.txt").read_text().strip() == str(done["id"])
    downloads = [c for c in fake.calls if "releases/assets/" in c[1]]
    assert len(downloads) == 2  # each asset was fetched back
    assert done["sha256"] == digest and "Draft release id" in done["summary"]
    uploaded = {a["name"]: a["bytes"] for a in fake.assets.values()}
    assert sha256_of(uploaded["TranscriptShelf-Setup-0.2.0.exe"]) == digest  # the file as built, not another
    assert uploaded["TranscriptShelf-Setup-0.2.0.exe.sha256"] == (folder / "TranscriptShelf-Setup-0.2.0.exe.sha256").read_bytes()

    failures = 0

    def failing(label, fragment, setup):
        nonlocal failures
        fake, folder, digest = draft_world(tmp_path)
        bystander = fake.add_release("v0.1.0", draft=True)  # another tag's draft: never touched
        published = fake.add_release("v0.0.9")
        setup(fake)
        id_file = tmp_path / f"id-{failures}.txt"
        refused_with(lambda: rg().draft_release(api_for(fake), **draft_args(tmp_path, folder, digest, id_file=id_file)), fragment)
        deletes = [c for c in fake.calls if c[0] == "DELETE"]
        assert len(deletes) == 1, (label, deletes)  # only the draft this run made
        assert set(fake.releases) == {bystander, published}, label  # its own draft is gone, the others untouched
        failures += 1

    failing("an upload fails", "422", lambda f: setattr(f, "break_upload_of", "TranscriptShelf-Setup-0.2.0.exe.sha256"))
    failing("the installer's upload fails", "422", lambda f: setattr(f, "break_upload_of", "TranscriptShelf-Setup-0.2.0.exe"))
    failing("a download comes back different", "differs from the file that was uploaded", lambda f: setattr(f, "corrupt_download_of", "TranscriptShelf-Setup-0.2.0.exe"))
    failing("GitHub's digest for an asset differs", "digest", lambda f: setattr(f, "tampered_digest_of", "TranscriptShelf-Setup-0.2.0.exe"))

    def move_the_tag(fake, number, method, url):
        if method == "POST" and url.endswith("assets?name=TranscriptShelf-Setup-0.2.0.exe.sha256") or "releases/assets/" in url:
            fake.tag_at("v0.2.0", "b" * 40)

    failing("the tag moves during the uploads", "moved", lambda f: f.before.append(move_the_tag))
    # A release made public during the work is terminal: it is never deleted, whatever else went wrong.
    fake, folder, digest = draft_world(tmp_path)
    fake.publish_on_upload = True
    message = refused_with(lambda: rg().draft_release(api_for(fake), **draft_args(tmp_path, folder, digest)), "public")
    assert "left alone" in message and not [c for c in fake.calls if c[0] == "DELETE"]
    assert any(r["draft"] is False and r["tag_name"] == "v0.2.0" for r in fake.releases.values())
    assert failures == 5
    # A newer release or draft appearing (someone else's, later id) while this draft is made is never deleted by the clean-up.
    fake, folder, digest = draft_world(tmp_path)
    intruder = []

    def a_newer_draft_appears(fake, number, method, url):
        if method == "POST" and "assets" in url and not intruder:
            intruder.append(fake.add_release("v0.2.0", draft=True))
            fake.break_upload_of = "TranscriptShelf-Setup-0.2.0.exe.sha256"

    fake.before.append(a_newer_draft_appears)
    refused_with(lambda: rg().draft_release(api_for(fake), **draft_args(tmp_path, folder, digest)), "422")
    assert set(fake.releases) == set(intruder) and len(intruder) == 1  # the other draft stays, this run's own is deleted


def test_a_clean_up_that_fails_says_which_draft_to_delete_by_hand(tmp_path):
    fake, folder, digest = draft_world(tmp_path)
    fake.break_upload_of = "TranscriptShelf-Setup-0.2.0.exe"
    inner = fake

    def forbid_delete(method, url, headers, body):
        if method == "DELETE":
            return rg().Reply(403, {}, b'{"message": "Resource not accessible"}')
        return inner(method, url, headers, body)

    message = refused_with(lambda: rg().draft_release(rg().Api(TOKEN_VALUE, REPO, transport=forbid_delete), **draft_args(tmp_path, folder, digest)),
                           "was not deleted")
    assert "delete it by hand" in message and "422" in message


def test_discard_draft_deletes_only_the_recorded_id_and_only_a_draft(tmp_path):
    fake = FakeGitHub()
    mine = fake.add_release("v0.2.0", draft=True)
    other = fake.add_release("v0.2.0", draft=True)  # a newer one by someone else: not the recorded id
    newest = fake.add_release("v0.3.0")
    id_file = tmp_path / "draft-id.txt"
    id_file.write_text(f"{mine}\n")
    assert rg().discard_draft(api_for(fake), id_file) == mine
    assert set(fake.releases) == {other, newest}
    assert rg().discard_draft(api_for(fake), id_file) is None  # already gone: nothing to do
    assert rg().discard_draft(api_for(fake), tmp_path / "never-written.txt") is None  # the draft step never started
    id_file.write_text(f"{newest}\n")  # a published release is refused, not deleted
    refused_with(lambda: rg().discard_draft(api_for(fake), id_file), "not a draft")
    assert newest in fake.releases
    for text in ("", "abc", "12 34", "-5", "1" * 16, "0x10", "5\n6"):
        id_file.write_text(text)
        refused_with(lambda: rg().discard_draft(api_for(fake), id_file), "no id")
    assert set(fake.releases) == {other, newest}


# ---- verify: the person's check on the downloaded installer -----------------------------------------------------------------------

def certificate(**change) -> dict:
    signer = f"https://github.com/{REPO}/.github/workflows/release.yml@{MAIN}"
    base = {"sourceRepositoryRef": MAIN, "buildSignerURI": signer, "githubWorkflowTrigger": "workflow_dispatch",
            "runnerEnvironment": "github-hosted", "sourceRepositoryURI": f"https://github.com/{REPO}",
            "issuer": "https://token.actions.githubusercontent.com"}
    base.update(change)
    return {k: v for k, v in base.items() if v is not None}


def verified_entry(kind: str, installer_name: str, digest: str, cert=None, predicate=None, **facts) -> dict:
    binding = kind == "binding"
    wanted = rg().binding_predicate(**(FACTS | {"name": installer_name, "sha256": digest} | facts))
    return {"attestation": {"bundle": {}}, "verificationResult": {
        "signature": {"certificate": cert if cert is not None else certificate()},
        "statement": {"_type": rg().STATEMENT_TYPE, "predicateType": rg().BINDING_PREDICATE_TYPE if binding else rg().PROVENANCE_TYPE,
                      "subject": [{"name": installer_name, "digest": {"sha256": digest}}],
                      "predicate": predicate if predicate is not None else (wanted if binding else {"buildDefinition": {}})}}}


def fake_gh(tmp_path: Path, digest: str, name: str, **overrides):
    """A stand-in for ``gh``: answers each ``attestation verify`` with the entries a real one prints, and records the calls."""
    calls = []

    def run(args):
        calls.append(list(args))
        assert args[:2] == ["attestation", "verify"]
        kind = "binding" if rg().BINDING_PREDICATE_TYPE in args else "provenance"
        reply = overrides.get(kind)
        entries = reply if reply is not None else [verified_entry(kind, name, digest)]
        if callable(entries):
            return entries(args)
        return subprocess.CompletedProcess(args, 0, json.dumps(entries), "")

    run.calls = calls
    return run


def test_verify_checks_both_statements_through_gh_and_reads_what_they_say(tmp_path):
    name = FACTS["name"]
    installer = tmp_path / name
    installer.write_bytes(b"MU-installer bytes")
    digest = sha256_of(b"MU-installer bytes")
    facts = {"tag": "v0.2.0", "source": "a" * 40, "version": "0.2.0", "repository": REPO}
    gh = fake_gh(tmp_path, digest, name)
    done = rg().verify_attestations(installer, **facts, run_gh=gh)
    assert done["checked"] == [rg().PROVENANCE_TYPE, rg().BINDING_PREDICATE_TYPE] and done["sha256"] == digest
    assert len(gh.calls) == 2
    for args, type_ in zip(gh.calls, done["checked"]):
        assert args[args.index("--repo") + 1] == REPO and args[args.index("--predicate-type") + 1] == type_
        assert args[args.index("--signer-workflow") + 1] == f"github.com/{REPO}/.github/workflows/release.yml@{MAIN}"
        assert args[args.index("--source-ref") + 1] == MAIN and "--deny-self-hosted-runners" in args and "--bundle" not in args
        assert args[args.index("--format") + 1] == "json"
    # The attestations are read from GitHub (no --bundle): a copy of a bundle beside the file proves less after a rename.
    refused = 0

    def check(fragment, **overrides):
        nonlocal refused
        refused_with(lambda: rg().verify_attestations(installer, **facts, run_gh=fake_gh(tmp_path, digest, name, **overrides)), fragment)
        refused += 1

    check("tag", binding=[verified_entry("binding", name, digest, tag="v0.1.9")])  # a real attested installer, another candidate
    check("sourceCommit", binding=[verified_entry("binding", name, digest, source="b" * 40)])
    check("version", binding=[verified_entry("binding", name, digest, version="0.1.9")])
    check("repository", binding=[verified_entry("binding", name, digest, repository="MU-other/MU-repo")])
    check("sha256", binding=[verified_entry("binding", name, digest, sha256="0" * 64)])
    check("subject", binding=[verified_entry("binding", name, "0" * 64)])
    check("subject", provenance=[verified_entry("provenance", "Other.exe", digest)])
    check("predicate type", binding=[verified_entry("provenance", name, digest)])
    check("ref", provenance=[verified_entry("provenance", name, digest, cert=certificate(sourceRepositoryRef="refs/heads/side"))])
    check("signer workflow", provenance=[verified_entry("provenance", name, digest, cert=certificate(buildSignerURI=f"https://github.com/{REPO}/.github/workflows/other.yml@{MAIN}"))])
    check("triggered by", provenance=[verified_entry("provenance", name, digest, cert=certificate(githubWorkflowTrigger="push"))])
    check("runner", provenance=[verified_entry("provenance", name, digest, cert=certificate(runnerEnvironment="self-hosted"))])
    check("repository", provenance=[verified_entry("provenance", name, digest, cert=certificate(sourceRepositoryURI="https://github.com/MU-other/MU-repo"))])
    check("issuer", provenance=[verified_entry("provenance", name, digest, cert=certificate(issuer="https://example.invalid"))])
    check("no certificate", provenance=[{"verificationResult": {"statement": {}}}])
    check("no attestation", binding=[])
    check("no json", provenance=lambda args: subprocess.CompletedProcess(args, 0, "not json", ""))
    check("exit 1", provenance=lambda args: subprocess.CompletedProcess(args, 1, "", "no matching attestations"))
    # One bad entry among good ones refuses (every entry gh returns is read, not the first).
    check("tag", binding=[verified_entry("binding", name, digest), verified_entry("binding", name, digest, tag="v0.1.9")])
    assert refused == 19
    for bad in ({"tag": "main"}, {"source": "abc"}, {"repository": "x"}, {"version": "0.2.1"}):
        with pytest.raises(rg().Refused):
            rg().verify_attestations(installer, **(facts | bad), run_gh=gh)
    other_file = tmp_path / "Other.exe"
    other_file.write_bytes(b"x")
    with pytest.raises(rg().Refused):  # a file that is not this version's installer is not checked at all
        rg().verify_attestations(other_file, **facts, run_gh=gh)


def test_a_valid_installer_from_another_candidate_is_refused(tmp_path):
    """A genuine installer with genuine attestations from this repository's release workflow, but made for another candidate:
    its statement names another tag or commit (or it is another file altogether). Both the person's check before publishing
    (verify) and the check the deploy reuses (the same function) refuse it, and so does the check inside the attest job."""
    name = FACTS["name"]
    installer = tmp_path / name
    installer.write_bytes(b"MU-installer bytes")
    digest = sha256_of(b"MU-installer bytes")
    facts = {"tag": "v0.2.0", "source": "a" * 40, "version": "0.2.0", "repository": REPO}
    other_installer = tmp_path / "other" / name
    other_installer.parent.mkdir()
    other_installer.write_bytes(b"MU-another candidate")
    other_digest = sha256_of(b"MU-another candidate")
    candidates = {
        "the same file, attested for an earlier tag": [verified_entry("binding", name, digest, tag="v0.1.9", version="0.1.9")],
        "the same file, attested for another commit": [verified_entry("binding", name, digest, source="b" * 40)],
        "another build of this version, attested for its own digest": [verified_entry("binding", name, other_digest)],
    }
    refused = 0
    for label, entries in candidates.items():
        gh = fake_gh(tmp_path, digest, name, binding=entries)
        with pytest.raises(rg().Refused):
            rg().verify_attestations(installer, **facts, run_gh=gh)
        refused += 1
        assert label
    # The valid one, for this candidate, passes with the same fake (so the refusals above are about the statement alone).
    assert rg().verify_attestations(installer, **facts, run_gh=fake_gh(tmp_path, digest, name))["sha256"] == digest
    # The other candidate's own installer, checked against this release's facts, is refused the same way.
    with pytest.raises(rg().Refused):
        rg().verify_attestations(other_installer, **facts, run_gh=fake_gh(tmp_path, digest, name))
    refused += 1
    # Inside the attest job: bundles of another candidate (another commit, then another tag) are refused before they are kept.
    provenance = tmp_path / "provenance.json"
    provenance.write_text(bundle_text(statement(predicate_type=rg().PROVENANCE_TYPE, predicate={})), encoding="utf-8")
    for other in ({"sourceCommit": "b" * 40}, {"tag": "v0.1.9"}):
        binding = tmp_path / "binding.json"
        binding.write_text(bundle_text(statement(predicate=dict(rg().binding_predicate(**FACTS), **other))), encoding="utf-8")
        with pytest.raises(rg().Refused):
            rg().check_bundles(provenance, binding, **FACTS)
        refused += 1
    assert refused == 6


def test_the_verify_command_looks_up_the_tags_commit_itself_and_refuses_a_source_that_differs(tmp_path, capsys):
    """SOURCE comes from the person's own environment, so the command asks GitHub which commit the tag names (an annotated tag
    peeled) through ``gh api`` (gh's own sign-in: the command needs no token) and refuses a SOURCE that differs, before ``gh
    attestation verify`` is run at all."""
    name = FACTS["name"]
    installer = tmp_path / name
    installer.write_bytes(b"MU-installer bytes")
    digest = sha256_of(b"MU-installer bytes")
    env = {"INSTALLER": str(installer), "TAG": "v0.2.0", "SOURCE": "a" * 40, "VERSION": "0.2.0", "GITHUB_REPOSITORY": REPO}

    def world(commit: str, annotated: bool = False) -> FakeGitHub:
        fake = FakeGitHub()
        (fake.annotated_tag_at if annotated else fake.tag_at)("v0.2.0", commit)
        return fake

    def gh_for(fake: FakeGitHub, fail: bool = False):
        """``gh``: ``api`` calls answered from the fake world the way gh prints them (a 404 as gh does: its message on stderr,
        exit 1), every other call, ``attestation verify``, by the fake of the attestations. Records every call."""
        inner = fake_gh(tmp_path, digest, name)
        calls = []

        def run(args):
            calls.append(list(args))
            if args[0] != "api":
                return inner(args)
            if fail:
                return subprocess.CompletedProcess(args, 1, "", "gh: To get started with GitHub CLI, please run:  gh auth login")
            rest = args[1].removeprefix(f"repos/{REPO}/")
            found = re.fullmatch(r"git/ref/tags/(.+)", rest)
            if found and found[1] in fake.tag_refs:
                return subprocess.CompletedProcess(args, 0, json.dumps({"ref": f"refs/tags/{found[1]}", "object": fake.tag_refs[found[1]]}), "")
            found = re.fullmatch(r"git/tags/([0-9a-f]{40})", rest)
            if found and found[1] in fake.tag_objects:
                return subprocess.CompletedProcess(args, 0, json.dumps({"object": fake.tag_objects[found[1]]}), "")
            return subprocess.CompletedProcess(args, 1, json.dumps({"message": "Not Found"}), "gh: Not Found (HTTP 404)")

        run.calls = calls
        run.attested = inner.calls
        return run

    # The tag names the commit SOURCE names (a plain tag, and an annotated one): verified, the tag looked up through gh.
    for annotated in (False, True):
        gh = gh_for(world("a" * 40, annotated))
        assert run_cli(["verify"], env, tmp_path, run_gh=gh) == 0
        assert [c for c in gh.calls if c[0] == "api"][0] == ["api", f"repos/{REPO}/git/ref/tags/v0.2.0"] and len(gh.attested) == 2
        assert len([c for c in gh.calls if c[0] == "api"]) == (2 if annotated else 1)  # the annotated tag's object is peeled
    assert "verified" in capsys.readouterr().out
    # SOURCE names another commit than the tag does (as when it was copied from the draft's own body): refused before
    # ``gh attestation verify`` runs.
    gh = gh_for(world("b" * 40))
    assert run_cli(["verify"], env, tmp_path, run_gh=gh) == 1
    assert "now names commit " + "b" * 40 in capsys.readouterr().err and gh.attested == []
    # A newer tag elsewhere changes nothing: the lookup is of this tag, by its name.
    fake = world("b" * 40)
    fake.tag_at("v0.2.1", "a" * 40)
    gh = gh_for(fake)
    assert run_cli(["verify"], env, tmp_path, run_gh=gh) == 1 and gh.attested == []
    capsys.readouterr()
    # No such tag on GitHub: refused. gh itself failing (not signed in): refused with gh's reason, nothing verified.
    gh = gh_for(FakeGitHub())
    assert run_cli(["verify"], env, tmp_path, run_gh=gh) == 1
    assert "was not found on GitHub" in capsys.readouterr().err and gh.attested == []
    gh = gh_for(world("a" * 40), fail=True)
    assert run_cli(["verify"], env, tmp_path, run_gh=gh) == 1
    assert "gh could not read git/ref/tags/v0.2.0" in capsys.readouterr().err and gh.attested == []
    # No token is read: none is in the environment above, and a token in it is never needed or passed on.
    assert "GITHUB_TOKEN" not in env


# ---- the command line --------------------------------------------------------------------------------------------------------------

def run_cli(args: list[str], env: dict, cwd: Path, transport=None, run_gh=None):
    """The guard's entry point, in this process (stdout and stderr captured by the caller)."""
    return rg().main(args, env=env, transport=transport, run_gh=run_gh)


def test_the_command_line_reads_only_the_environment_and_writes_outputs_safely(shelf, tmp_path, capsys):
    fake, source = ready(shelf)
    output = tmp_path / "github-output.txt"
    env = shelf.environ(GITHUB_OUTPUT=str(output))
    cwd = os.getcwd()
    os.chdir(shelf.path)
    try:
        assert run_cli(["authorize"], env, shelf.path, transport=fake) == 0
    finally:
        os.chdir(cwd)
    assert output.read_text(encoding="utf-8") == f"tag=v0.2.0\nsource={source}\nversion=0.2.0\n"
    printed = capsys.readouterr()
    assert "v0.2.0" in printed.out and TOKEN_VALUE not in printed.out + printed.err
    # Outputs: a name of safe characters, a one-line text value (a newline could add another output).
    for name, value in (("Tag", "x"), ("a b", "x"), ("a=b", "x"), ("tag", "x\ny=1"), ("tag", "x\r"), ("tag", 5), ("", "x")):
        with pytest.raises(rg().Refused):
            rg().write_outputs(tmp_path / "never.txt", {name: value})
    assert not (tmp_path / "never.txt").exists()
    # Not understood: an unknown command, extra words, none (exit 2); a refusal is exit 1 with the reason on stderr, token masked.
    assert run_cli(["publish"], {}, tmp_path) == 2 and run_cli(["authorize", "extra"], {}, tmp_path) == 2 and run_cli([], {}, tmp_path) == 2
    bad = shelf.environ(GITHUB_REF="refs/heads/side", TAG="v0.2.0 " + TOKEN_VALUE)
    capsys.readouterr()
    assert run_cli(["authorize"], bad, tmp_path, transport=fake) == 1
    err = capsys.readouterr().err
    assert "release-guard:" in err and TOKEN_VALUE not in err
    # A missing variable is named.
    assert run_cli(["check-installer"], {}, tmp_path) == 1
    assert "INSTALLER_DIR is not set" in capsys.readouterr().err


def test_the_command_line_checks_the_installer_and_its_embedded_version(tmp_path, capsys):
    folder, digest = installer_dir(tmp_path)
    output = tmp_path / "out.txt"
    env = {"INSTALLER_DIR": str(folder), "VERSION": "0.2.0", "EXPECTED_SHA256": digest, "GITHUB_OUTPUT": str(output)}
    assert run_cli(["check-installer"], env, tmp_path) == 0
    assert output.read_text() == f"name=TranscriptShelf-Setup-0.2.0.exe\nsha256={digest}\ndigest=sha256:{digest}\n"
    assert run_cli(["check-installer"], env | {"EXPECTED_SHA256": "0" * 64}, tmp_path) == 1
    embedded = {"VERSION": "0.2.0", "INSTALLER_NAME": "TranscriptShelf-Setup-0.2.0.exe", "PRODUCT_VERSION": "0.2.0" + " " * 45,
                "FILE_VERSION": "0.2.0" + " " * 16}
    assert run_cli(["check-embedded-version"], embedded, tmp_path) == 0
    assert run_cli(["check-embedded-version"], embedded | {"FILE_VERSION": "0.2.1"}, tmp_path) == 1
    assert run_cli(["check-embedded-version"], {k: v for k, v in embedded.items() if k != "PRODUCT_VERSION"}, tmp_path) == 1
    capsys.readouterr()


def test_the_guard_runs_as_a_program_from_any_folder_and_by_environment_only(tmp_path):
    def run(*args, env=None):
        full = {name: value for name, value in os.environ.items() if name not in ("TAG", "GITHUB_TOKEN")} | (env or {})
        return subprocess.run([sys.executable, "-I", str(SCRIPT), *args], cwd=tmp_path, env=full, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=60)

    unknown = run("nothing")
    assert unknown.returncode == 2 and "unknown command" in unknown.stderr
    missing = run("authorize")
    assert missing.returncode == 1 and "release-guard:" in missing.stderr
    embedded = run("check-embedded-version", env={"VERSION": "0.2.0", "INSTALLER_NAME": "TranscriptShelf-Setup-0.2.0.exe",
                                                  "PRODUCT_VERSION": "0.2.0   ", "FILE_VERSION": "0.2.0"})
    assert embedded.returncode == 0 and "0.2.0" in embedded.stdout
    assert run("check-embedded-version", "0.2.0").returncode == 2  # a value on the command line is never read


def test_the_guard_uses_only_python_library_and_names_no_account():
    """It runs as one downloaded file on a plain runner: nothing outside the library, and no personal name in it."""
    import ast

    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    imported = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    imported |= {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
    assert imported and imported <= set(sys.stdlib_module_names), imported - set(sys.stdlib_module_names)
    text = SCRIPT.read_text(encoding="utf-8")
    assert re.search(r"(?<![A-Za-z])shell\s*=\s*True", text) is None  # programs run as argument lists
    assert "os.system" not in text and "eval(" not in text and "exec(" not in text
    # The statement's type names the project's own address, the one the app's version check asks (a rename changes both).
    owner, name = net.RELEASES_PATH.split("/")[2:4]
    assert rg().BINDING_PREDICATE_TYPE == f"https://github.com/{owner}/{name}/release-binding/v1"
