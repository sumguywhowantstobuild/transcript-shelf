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


def changelog_for(version: str) -> str:
    """A changelog whose newest section is ``version`` (an older one follows, so a section ends where the next begins)."""
    older = "" if version == "0.1.0" else "## [0.1.0] - not published\n\nMU first notes.\n"
    return (f"# Changelog\n\n## [{version}] - Unreleased\n\nMU notes for {version}, in a paragraph that\nwraps over two lines.\n\n"
            f"### Changed\n- A made-up change that is long enough to\n  wrap onto a second line.\n- A short one.\n\n{older}")


def commit_version(repo: Path, env: dict, version: str, message: str, changelog: bool = True) -> str:
    target = repo / VERSION_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f'__version__ = "{version}"\n', encoding="utf-8", newline="\n")
    git(repo, env, "add", "--", VERSION_FILE)
    if changelog:
        (repo / "CHANGELOG.md").write_text(changelog_for(version), encoding="utf-8", newline="\n")
    else:
        (repo / "CHANGELOG.md").write_text("# Changelog\n\n## [0.0.1] - not published\n\nMU notes.\n", encoding="utf-8", newline="\n")
    git(repo, env, "add", "--", "CHANGELOG.md")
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
        env = {"TAG": tag, "SOURCE": self.second, "GITHUB_REPOSITORY": REPO, "GITHUB_REF": MAIN, "GITHUB_SHA": self.second,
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
        self.drafts_visible = True  # GitHub lists drafts only to a token that may write
        self.release_runs: list[dict] = []  # runs of release.yml, as the workflow's own run list shows them
        self.dispatches: list[tuple[str, dict]] = []  # (workflow file, body) of each accepted start
        self.dispatch_status = 204
        self.tag_creation: tuple[int, str] | None = None  # the status and message GitHub refuses a new tag with
        self.patches: list[dict] = []  # the body of each PATCH of a release
        self.patch_applies = True  # whether a PATCH takes effect even when its answer is not a clean one
        self.patch_answer = "ok"  # "ok", "422", "502", "garbled" (200, not JSON), "unreachable" (the transport fails)
        self.immutable_on_publish = True
        self.unreadable_attempts: set[tuple[int, int]] = set()  # runs/attempts whose jobs GitHub will not list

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
        if method == "GET" and rest == "actions/workflows/release.yml/runs":
            runs = [r for r in self.release_runs if r["status"] == query.get("status", r["status"])]
            return page(runs, "workflow_runs")
        found = re.fullmatch(r"actions/workflows/([a-z.-]+)/dispatches", rest)
        if method == "POST" and found:
            self.dispatches.append((found[1], json.loads(body)))
            return reply(self.dispatch_status, {}, b"")
        if method == "POST" and rest == "git/refs":
            sent = json.loads(body)
            tag = sent["ref"].removeprefix("refs/tags/")
            if self.tag_creation:
                return answer(self.tag_creation[0], {"message": self.tag_creation[1]})
            if tag in self.tag_refs:
                return answer(422, {"message": "Reference already exists"})
            self.tag_refs[tag] = {"type": "commit", "sha": sent["sha"]}
            return answer(201, {"ref": sent["ref"], "object": {"type": "commit", "sha": sent["sha"]}})
        found = re.fullmatch(r"actions/runs/(\d+)/attempts/(\d+)/jobs", rest)
        if method == "GET" and found and (int(found[1]), int(found[2])) in self.unreadable_attempts:
            return answer(404, {"message": "Not Found"})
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
            listed = [r for r in self.releases.values() if self.drafts_visible or r["draft"] is not True]
            return page(sorted(listed, key=lambda r: -r["id"]), None)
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
        if found and method == "PATCH":
            release = self.releases.get(int(found[1]))
            if release is None:
                return answer(404, {"message": "Not Found"})
            sent = json.loads(body)
            self.patches.append(sent)
            if self.patch_answer == "422":
                return answer(422, {"message": "Validation Failed"})
            if self.patch_applies:
                release.update({key: value for key, value in sent.items() if key in ("draft", "prerelease")})
                if sent.get("draft") is False and self.immutable_on_publish:
                    release["immutable"] = True
            if self.patch_answer == "502":
                return reply(502, {}, b"<html>Bad Gateway</html>")
            if self.patch_answer == "garbled":
                return reply(200, {}, b"<html>not json</html>")
            if self.patch_answer == "unreachable":
                raise rg().Refused(f"PATCH {path} could not reach GitHub (TimeoutError)")
            return answer(200, release)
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


def ready(shelf: Shelf, tag: str = "v0.2.0", tagged: bool = True) -> tuple[FakeGitHub, str]:
    """A world where the version agrees at main's head, with a clean CI push run, and the tag already made on GitHub at that
    commit (``tagged``) or not made yet (a run that makes it)."""
    fake = FakeGitHub()
    fake.good_ci(shelf.second)
    if tagged:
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
    assert good["tag_existed"] is True and "MU notes for 0.2.0" in good["notes"]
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
        ({"SOURCE": None}, "full commit hash"),  # the commit to release is a full lowercase hash, typed or from `ship`
        ({"SOURCE": "abc"}, "full commit hash"),
        ({"SOURCE": shelf.second.upper()}, "full commit hash"),
        ({"SOURCE": shelf.second + "\n"}, "full commit hash"),
    ):
        refused_with(lambda change=change: rg().authorize(shelf.environ(**change), shelf.git, api_for(fake)), fragment)
        refused += 1
    assert refused == 19
    assert fake.mutating_calls() == []  # the guard only ever reads


def test_the_workflow_commit_must_be_on_main_and_the_checkout_full(shelf, git_env, tmp_path):
    fake, _ = ready(shelf)
    # A workflow commit that is not main's: origin/main is behind it (a branch's commit with a main-named ref).
    git(shelf.path, git_env, "update-ref", "refs/remotes/origin/main", shelf.first)
    refused_with(lambda: rg().authorize(shelf.environ(), shelf.git, api_for(fake)), "not on main")
    git(shelf.path, git_env, "update-ref", "-d", "refs/remotes/origin/main")
    refused_with(lambda: rg().authorize(shelf.environ(), shelf.git, api_for(fake)), "origin/main is missing")
    git(shelf.path, git_env, "update-ref", "refs/remotes/origin/main", shelf.second)
    # A shallow checkout cannot tell whether the commit is on main, so it is refused.
    shallow = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", shelf.path.resolve().as_uri(), str(shallow)], env=git_env, check=True,
                   capture_output=True, timeout=120)
    refused_with(lambda: rg().authorize(shelf.environ(), rg().Git(shallow), api_for(fake)), "shallow")


# ---- release_refuses_a_tag_not_on_main -----------------------------------------------------------------------------------------

def test_release_refuses_a_tag_not_on_main(shelf):
    fake = FakeGitHub()
    fake.good_ci(shelf.second)
    fake.good_ci(shelf.side, run_id=501)
    # A commit on a side branch, not reachable from main, is refused whether or not its tag exists (a plain one, an annotated one).
    refused_with(lambda: rg().authorize(shelf.environ(SOURCE=shelf.side), shelf.git, api_for(fake)), "not on main")
    fake.tag_at("v0.2.0", shelf.side)
    refused_with(lambda: rg().authorize(shelf.environ(SOURCE=shelf.side), shelf.git, api_for(fake)), "not on main")
    fake.annotated_tag_at("v0.2.0", shelf.side)
    refused_with(lambda: rg().authorize(shelf.environ(SOURCE=shelf.side), shelf.git, api_for(fake)), "not on main")
    # A tag that is on main passes whichever way it is made, and the source is the peeled commit, never the tag object.
    for annotated in (False, True):
        object_sha = fake.annotated_tag_at("v0.2.0", shelf.second) if annotated else None
        if not annotated:
            fake.tag_at("v0.2.0", shelf.second)
        result = rg().authorize(shelf.environ(), shelf.git, api_for(fake))
        assert result["source"] == shelf.second and result["tag_existed"] is True and (annotated is False or object_sha != shelf.second)
    # An older commit of main (an ancestor) is on main too, when its version agrees.
    fake.good_ci(shelf.first, run_id=502)
    assert rg().authorize(shelf.environ("v0.1.0", SOURCE=shelf.first), shelf.git, api_for(fake))["source"] == shelf.first
    # A tag whose version is not the commit's, a malformed one, and one that names no commit are refused.
    refused_with(lambda: rg().authorize(shelf.environ("v9.9.9"), shelf.git, api_for(fake)), "the tag says version 9.9.9 but")
    for tag in ("v0.2.0-rc1", "0.2.0", "main", "v0.2"):
        refused_with(lambda tag=tag: rg().authorize(shelf.environ(tag), shelf.git, api_for(fake)), "release tag must be")
    fake.tag_refs["v0.2.0"] = {"type": "tree", "sha": sha1_of("a tree")}
    refused_with(lambda: rg().authorize(shelf.environ(), shelf.git, api_for(fake)), "does not name a commit")


def test_authorize_accepts_a_tag_that_does_not_exist_yet(shelf):
    fake, source = ready(shelf, tagged=False)
    result = rg().authorize(shelf.environ(), shelf.git, api_for(fake))
    assert result["tag"] == "v0.2.0" and result["source"] == source and result["tag_existed"] is False
    assert fake.mutating_calls() == []  # the guard asked and made nothing
    # The question was asked of GitHub by status: the answer for a missing tag is a 404, nothing else is read as "missing".
    assert [c for c in fake.calls if "git/ref/tags/v0.2.0" in c[1]] and "v0.2.0" not in fake.tag_refs
    # A GitHub that fails to answer the question (not a 404) is a refusal, never "no tag".
    def broken(method, url, headers, body):
        if "git/ref/tags/" in url:
            return rg().Reply(500, {}, b'{"message": "Not Found"}')  # the words say "not found", the status says it is a fault
        return fake(method, url, headers, body)

    refused_with(lambda: rg().authorize(shelf.environ(), shelf.git, rg().Api(TOKEN_VALUE, REPO, transport=broken)), "500")


def test_authorize_refuses_a_tag_that_names_another_commit(shelf):
    fake, _ = ready(shelf, tagged=False)
    refused = 0
    for make in (lambda: fake.tag_at("v0.2.0", shelf.first), lambda: fake.tag_at("v0.2.0", shelf.side),
                 lambda: fake.annotated_tag_at("v0.2.0", shelf.first)):
        make()
        message = refused_with(lambda: rg().authorize(shelf.environ(), shelf.git, api_for(fake)), "names")
        assert shelf.second in message  # the message says which commit it was asked to release
        refused += 1
    assert refused == 3
    fake.tag_at("v0.2.0", shelf.second)
    assert rg().authorize(shelf.environ(), shelf.git, api_for(fake))["tag_existed"] is True


def test_authorize_refuses_a_published_release(shelf):
    fake, _ = ready(shelf, tagged=False)
    refused = 0
    for label, extra in (("published", {}), ("a published pre-release", {"prerelease": True})):
        fake.releases.clear()
        fake.add_release("v0.2.0", **extra)
        refused_with(lambda: rg().authorize(shelf.environ(), shelf.git, api_for(fake)), "already published")
        refused += 1
        assert label
    # A withdrawn one is published too: its version is never released again.
    fake.releases.clear()
    fake.add_release("v0.2.0", prerelease=True)
    next(iter(fake.releases.values()))["body"] = "Withdrawn: it misbehaves."
    refused_with(lambda: rg().authorize(shelf.environ(), shelf.git, api_for(fake)), "already published")
    refused += 1
    # The version must be higher than every published one, withdrawn or not, and a lower or equal one is refused.
    fake.releases.clear()
    fake.add_release("v0.3.0", prerelease=True)
    refused_with(lambda: rg().authorize(shelf.environ(), shelf.git, api_for(fake)), "higher")
    fake.releases.clear()
    fake.add_release("v0.3.0", prerelease=True)
    next(iter(fake.releases.values()))["body"] = "withdrawn"
    refused_with(lambda: rg().authorize(shelf.environ(), shelf.git, api_for(fake)), "higher")
    refused += 2
    assert refused == 5
    # Lower versions, a draft for the same tag (the draft job's business) and other tags' names do not stop it.
    fake.releases.clear()
    fake.add_release("v0.1.0", prerelease=True)
    fake.add_release("v0.2.0", draft=True, prerelease=True)
    fake.add_release("not-a-version")
    assert rg().authorize(shelf.environ(), shelf.git, api_for(fake))["tag"] == "v0.2.0"


def test_authorize_says_whether_the_tag_already_existed(shelf, tmp_path):
    notes_file = tmp_path / "kit" / "release-notes.md"
    output = tmp_path / "out.txt"
    for tagged, word in ((False, "false"), (True, "true")):
        fake, _ = ready(shelf, tagged=tagged)
        output.write_text("", encoding="utf-8")
        env = shelf.environ(GITHUB_OUTPUT=str(output), NOTES_FILE=str(notes_file))
        cwd = os.getcwd()
        os.chdir(shelf.path)
        try:
            assert run_cli(["authorize"], env, shelf.path, transport=fake) == 0
        finally:
            os.chdir(cwd)
        lines = output.read_text(encoding="utf-8").splitlines()
        assert f"tag-existed={word}" in lines and "tag=v0.2.0" in lines and f"source={shelf.second}" in lines and "version=0.2.0" in lines
    # The notes are written to the named file, as the notes of the version at SOURCE, ending in one newline.
    written = notes_file.read_text(encoding="utf-8")
    assert written == rg().release_notes(changelog_for("0.2.0"), "0.2.0") + "\n" and "\r" not in written


def test_authorize_refuses_a_version_without_a_changelog_section(shelf, git_env):
    head = commit_version(shelf.path, git_env, "0.3.0", "no notes yet", changelog=False)
    git(shelf.path, git_env, "update-ref", "refs/remotes/origin/main", head)
    fake = FakeGitHub()
    fake.good_ci(head)
    env = shelf.environ("v0.3.0", SOURCE=head, GITHUB_SHA=head)
    refused_with(lambda: rg().authorize(env, rg().Git(shelf.path), api_for(fake)), "changelog")
    assert fake.mutating_calls() == []


# ---- the notes ---------------------------------------------------------------------------------------------------------------------

CHANGES = """# Changelog

## [0.3.1] - Unreleased

A small update, in a paragraph that
wraps over two lines.

### Changed
- Closing the window keeps it running. It goes on
  filing links; before, closing it
  quit it.
- A short one.
  - A nested one that wraps
    onto a second line.

### Fixed
- Shutting down is clean.

## [0.3.0] - Unreleased

Older notes.
"""


def test_notes_join_wrapped_lines_and_keep_the_bullets():
    notes = rg().release_notes(CHANGES, "0.3.1")
    assert notes.splitlines() == [
        "A small update, in a paragraph that wraps over two lines.", "", "### Changed",
        "- Closing the window keeps it running. It goes on filing links; before, closing it quit it.",
        "- A short one.", "  - A nested one that wraps onto a second line.", "", "### Fixed", "- Shutting down is clean."]
    assert "Older notes" not in notes and "0.3.1]" not in notes  # only this version's section, without its own heading
    # The same text with Windows line endings, and with extra blank lines, gives the same notes; the last section ends at the end.
    assert rg().release_notes(CHANGES.replace("\n", "\r\n"), "0.3.1") == notes
    assert rg().release_notes(CHANGES.replace("\n\n", "\n\n\n\n"), "0.3.1") == notes
    assert rg().release_notes(CHANGES, "0.3.0") == "Older notes."
    for bad_version, fragment in (("0.9.9", "no section"), ("0.3", "plain numbers"), ("v0.3.1", "plain numbers"), ("", "plain numbers")):
        refused_with(lambda v=bad_version: rg().release_notes(CHANGES, v), fragment)
    refused_with(lambda: rg().release_notes(CHANGES + "\n## [0.3.1] - again\n\nTwice.\n", "0.3.1"), "more than one")


def test_notes_refuse_a_relative_link_and_a_withdrawn_line():
    def with_line(line: str) -> str:
        return f"# Changelog\n\n## [0.4.0] - Unreleased\n\nFirst.\n\n{line}\n"

    assert "[a page](https://example.invalid/a)" in rg().release_notes(with_line("See [a page](https://example.invalid/a)."), "0.4.0")
    refused = 0
    for line in ("See [the setup page](docs/SETUP.md).", "See [the setup page](docs/SETUP.md#x).", "See [this](#top).",
                 "See [this](/docs/SETUP.md).", "See [this](http://example.invalid/).", "See [this](mailto:a@example.invalid).",
                 "See [this]().", "![a picture](pictures/a.png)", "[ref]: docs/SETUP.md",
                 "Withdrawn: it misbehaves.", "withdrawn", "> **Withdrawn** on 2026-01-01", "_Withdrawn_ for a fault"):
        refused_with(lambda line=line: rg().release_notes(with_line(line), "0.4.0"), "link" if "](" in line or "]:" in line else "withdrawn")
        refused += 1
    assert refused == 13
    # A mention in the middle of a sentence is no mark (the same rule the release check applies), and an empty section is refused.
    assert rg().release_notes(with_line("It was not withdrawn."), "0.4.0").endswith("It was not withdrawn.")
    for empty in ("# Changelog\n\n## [0.4.0] - Unreleased\n\n## [0.3.0]\n\nx\n", "# Changelog\n\n## [0.4.0] - Unreleased\n",
                  "# Changelog\n\n## [0.4.0] - Unreleased\n   \n\t\n"):
        refused_with(lambda empty=empty: rg().release_notes(empty, "0.4.0"), "empty")


def test_the_projects_own_changelog_gives_notes_for_its_version():
    """The real files: a changelog section that cannot become the release's notes (a relative link, an empty section, a
    withdrawn line, no section) turns the pull request red before the merge, not the release after it."""
    version = rg().app_version((ROOT / "src" / "transcript_shelf" / "_version.py").read_text(encoding="utf-8"))
    notes = rg().release_notes((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), version)
    assert len(notes) > 100 and notes.strip() == notes and not notes.startswith("#")
    assert "\r" not in notes and not rg().is_withdrawn({"body": notes})


# ---- authorize_refuses_a_tag_that_differs_from_the_app_version -----------------------------------------------------------------

def test_authorize_refuses_a_tag_that_differs_from_the_app_version(shelf, git_env):
    fake = FakeGitHub()
    fake.good_ci(shelf.second)
    refused_with(lambda: rg().authorize(shelf.environ("v0.2.1"), shelf.git, api_for(fake)), "the tag says version 0.2.1 but")  # the code says 0.2.0
    assert rg().authorize(shelf.environ(), shelf.git, api_for(fake))["version"] == "0.2.0"
    # The version is read at the commit to release, not at the checkout's head: the head moves on to 0.3.0, SOURCE stays at 0.2.0.
    head = commit_version(shelf.path, git_env, "0.3.0", "later")
    git(shelf.path, git_env, "update-ref", "refs/remotes/origin/main", head)
    fake.good_ci(head, run_id=510)
    env = shelf.environ(GITHUB_SHA=head)
    assert rg().authorize(env, rg().Git(shelf.path), api_for(fake))["source"] == shelf.second
    # A tag that says 0.3.0 for the commit that says 0.2.0 is refused, whether or not the tag exists.
    refused_with(lambda: rg().authorize(shelf.environ("v0.3.0", GITHUB_SHA=head), rg().Git(shelf.path), api_for(fake)), "but")
    fake.tag_at("v0.3.0", shelf.second)
    refused_with(lambda: rg().authorize(shelf.environ("v0.3.0", GITHUB_SHA=head), rg().Git(shelf.path), api_for(fake)), "but")
    # A commit whose version file is missing or unreadable is refused, never read as "no version to compare".
    git(shelf.path, git_env, "rm", "-q", "--", VERSION_FILE)
    git(shelf.path, git_env, "commit", "-q", "-m", "no version")
    gone = git(shelf.path, git_env, "rev-parse", "HEAD")
    git(shelf.path, git_env, "update-ref", "refs/remotes/origin/main", gone)
    fake.good_ci(gone, run_id=511)
    refused_with(lambda: rg().authorize(shelf.environ("v0.4.0", SOURCE=gone, GITHUB_SHA=gone), rg().Git(shelf.path), api_for(fake)), "git show failed")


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
    folder.mkdir(parents=True)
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

NOTES = "MU notes for 0.2.0.\n\n### Changed\n- A made-up change."


def draft_args(tmp_path: Path, installer: Path, digest: str, **change) -> dict:
    args = {"tag": "v0.2.0", "source": "a" * 40, "version": "0.2.0", "repository": REPO, "run_id": "123456", "run_attempt": "1",
            "sha256": digest, "installer_dir": installer, "id_file": tmp_path / "draft-id.txt", "notes": NOTES}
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
    # The draft's text is the version's notes, then the guard's three lines (so the notes are what people read on the release).
    assert release["body"] == (NOTES + "\n\n" + f"SHA-256 of TranscriptShelf-Setup-0.2.0.exe: {digest}\nSource commit: {'a' * 40}\n"
                               "Workflow run: 123456, attempt 1\n")
    assert not rg().is_withdrawn(release)  # the guard's own lines are never read as the withdrawn mark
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
    # Where the draft is made it is a draft and a pre-release, once. The one call that publishes it keeps the pre-release flag and
    # says in so many words that it is never the latest release: promoting it stays a person's click.
    assert len(re.findall(r'"prerelease":\s*True', source)) == 2 and len(re.findall(r'"draft":\s*True', source)) == 1
    assert source.count("make_latest") == 1 and re.findall(r'"make_latest":\s*"false"', source)
    assert re.findall(r'"draft":\s*False,\s*"prerelease":\s*True,\s*"make_latest":\s*"false"', source)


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


# ---- starting a workflow, making the tag -------------------------------------------------------------------------------------------

SOURCE_A = "a" * 40


def test_a_workflow_is_started_through_the_api_and_only_the_two_known_ones():
    fake = FakeGitHub()
    rg().start_workflow(api_for(fake), "release.yml", {"tag": "v0.3.0", "source": SOURCE_A})
    rg().start_workflow(api_for(fake), "site.yml", {})
    assert fake.dispatches == [("release.yml", {"ref": "main", "inputs": {"tag": "v0.3.0", "source": SOURCE_A}}), ("site.yml", {"ref": "main"})]
    assert [c[0] for c in fake.calls] == ["POST", "POST"]
    fake.dispatch_status = 200  # GitHub may answer with the run's details instead of 204
    rg().start_workflow(api_for(fake), "site.yml", {})
    assert len(fake.dispatches) == 3
    refused = 0
    for status in (201, 202, 301, 302, 403, 404, 409, 422, 500, 502):  # any other answer is a refusal, by its status
        fake.dispatch_status = status
        refused_with(lambda: rg().start_workflow(api_for(fake), "site.yml", {}), str(status))
        refused += 1
    assert refused == 10 and len(fake.dispatches) == 13
    fake.calls.clear()
    for file in ("ci.yml", "build-installer.yml", "../x.yml", "release.yml/../site.yml", "release.yml?x=1", "", None, 5):
        with pytest.raises(rg().Refused):
            rg().start_workflow(api_for(fake), file, {})
    for inputs in ({"tag": 5}, {"tag": "x\ny"}, {"Tag": "x"}, {"a b": "c"}, {"tag": "x" * 300}, "tag", None, [("tag", "v0.3.0")]):
        with pytest.raises(rg().Refused):
            rg().start_workflow(api_for(fake), "release.yml", inputs)
    assert fake.calls == []  # nothing odd ever reached GitHub
    # Api.patch sends a PATCH with a JSON body and reads a JSON answer; a status it did not expect is refused.
    release = fake.add_release("v0.2.0", draft=True)
    fake.patch_answer = "ok"
    assert api_for(fake).patch(f"releases/{release}", {"draft": False})["id"] == release and fake.patches == [{"draft": False}]
    fake.patch_answer = "502"
    refused_with(lambda: api_for(fake).patch(f"releases/{release}", {"draft": False}), "502")


def seen_calls(fake: FakeGitHub, method: str) -> list[str]:
    return [url for m, url in fake.calls if m == method]


def test_the_tag_is_made_as_a_plain_tag_on_the_source():
    fake = FakeGitHub()
    rg().make_tag(api_for(fake), "v0.2.0", SOURCE_A)
    assert fake.tag_refs["v0.2.0"] == {"type": "commit", "sha": SOURCE_A}  # a plain tag, not an annotated one
    assert [c[0] for c in fake.mutating_calls()] == ["POST"] and fake.mutating_calls()[0][1].endswith("/git/refs")
    for tag, source in (("main", SOURCE_A), ("v0.2", SOURCE_A), ("v0.2.0", "abc"), ("v0.2.0", SOURCE_A.upper()), ("v0.2.0", None)):
        with pytest.raises(rg().Refused):
            rg().make_tag(api_for(FakeGitHub()), tag, source)


def test_a_tag_left_by_a_failed_draft_is_used_again_only_for_its_commit():
    other = "b" * 40
    # Left by a run that failed after making it: it names the commit, so the next run goes on with it, and writes nothing else.
    fake = FakeGitHub()
    fake.tag_at("v0.2.0", SOURCE_A)
    rg().make_tag(api_for(fake), "v0.2.0", SOURCE_A)
    assert fake.tag_refs["v0.2.0"] == {"type": "commit", "sha": SOURCE_A} and [c[0] for c in fake.mutating_calls()] == ["POST"]
    # An annotated tag that peels to the commit is the commit's tag as well.
    fake = FakeGitHub()
    fake.annotated_tag_at("v0.2.0", SOURCE_A)
    rg().make_tag(api_for(fake), "v0.2.0", SOURCE_A)
    # A tag on another commit is refused, in plain words, and nothing was moved, deleted or patched: the only write was the one asked.
    fake = FakeGitHub()
    fake.tag_at("v0.2.0", other)
    message = refused_with(lambda: rg().make_tag(api_for(fake), "v0.2.0", SOURCE_A), "another commit")
    assert other in message and SOURCE_A in message and fake.tag_refs["v0.2.0"] == {"type": "commit", "sha": other}
    assert {c[0] for c in fake.calls} <= {"GET", "POST"}
    fake = FakeGitHub()
    fake.annotated_tag_at("v0.2.0", other)
    refused_with(lambda: rg().make_tag(api_for(fake), "v0.2.0", SOURCE_A), "another commit")
    # The rules refuse the new tag (GitHub's own words, 422 "Reference update failed"): read back, found absent, refused plainly.
    fake = FakeGitHub()
    fake.tag_creation = (422, "Reference update failed")
    message = refused_with(lambda: rg().make_tag(api_for(fake), "v0.2.0", SOURCE_A), "could not be made")
    assert "Reference update failed" in message and "v0.2.0" in message and "v0.2.0" not in fake.tag_refs
    assert len(seen_calls(fake, "GET")) >= 1  # the tag was read back after the answer that was not a plain 201
    # ... also when the answer was a 5xx or never came, and when the read-back itself says the tag is there on the commit.
    for status in (500, 502, 403, 409):
        fake = FakeGitHub()
        fake.tag_creation = (status, "x")
        refused_with(lambda: rg().make_tag(api_for(fake), "v0.2.0", SOURCE_A), "could not be made")
    fake = FakeGitHub()

    def lands_then_fails(method, url, headers, body):
        answered = fake(method, url, headers, body)
        if method == "POST":
            raise rg().Refused("POST /repos/x/git/refs could not reach GitHub (TimeoutError)")
        return answered

    rg().make_tag(rg().Api(TOKEN_VALUE, REPO, transport=lands_then_fails), "v0.2.0", SOURCE_A)  # it landed: the read-back says so
    assert fake.tag_refs["v0.2.0"]["sha"] == SOURCE_A
    fake = FakeGitHub()

    def lost(method, url, headers, body):
        if method == "POST":
            raise rg().Refused("POST /repos/x/git/refs could not reach GitHub (TimeoutError)")
        return fake(method, url, headers, body)

    refused_with(lambda: rg().make_tag(rg().Api(TOKEN_VALUE, REPO, transport=lost), "v0.2.0", SOURCE_A), "could not be made")
    # A read-back that is itself not an answer (not a 404 but a fault) is a refusal too, never "made".
    fake = FakeGitHub()
    fake.tag_creation = (422, "Reference update failed")

    def readback_fails(method, url, headers, body):
        if method == "GET" and "git/ref/tags/" in url:
            return rg().Reply(500, {}, b"{}")
        return fake(method, url, headers, body)

    refused_with(lambda: rg().make_tag(rg().Api(TOKEN_VALUE, REPO, transport=readback_fails), "v0.2.0", SOURCE_A), "could not be made")


# ---- publish ---------------------------------------------------------------------------------------------------------------------

def publish_world(tmp_path: Path):
    """A real draft, made by the guard itself (so its files and digests are the ones the fake keeps), the tag on its commit."""
    fake, folder, digest = draft_world(tmp_path)
    done = rg().draft_release(api_for(fake), **draft_args(tmp_path, folder, digest))
    fake.release_runs = [release_row(700)]  # the run that publishes, as GitHub lists it
    fake.calls.clear()
    return fake, done, digest


def release_row(number: int, tag: str = "v0.2.0", status: str = "completed", attempt: int = 1) -> dict:
    """A run of release.yml as the workflow's run list shows it."""
    return {"id": number, "display_title": f"Release {tag}", "status": status, "run_attempt": attempt}


def publish_args(tmp_path: Path, fake: FakeGitHub, done: dict, digest: str, **change) -> dict:
    args = {"release_id": done["id"], "tag": "v0.2.0", "source": SOURCE_A, "version": "0.2.0", "repository": REPO, "sha256": digest,
            "work": tmp_path / "published", "run_gh": fake_gh(tmp_path, digest, FACTS["name"])}
    args.update(change)
    return args


def asset_named(fake: FakeGitHub, name: str) -> dict:
    (found,) = [a for a in fake.assets.values() if a["name"] == name]
    return found


def test_publish_reads_back_published_prerelease_and_immutable(tmp_path):
    fake, done, digest = publish_world(tmp_path)
    result = rg().publish_release(api_for(fake), **publish_args(tmp_path, fake, done, digest))
    release = fake.releases[done["id"]]
    assert release["draft"] is False and release["prerelease"] is True and release["immutable"] is True and release["tag_name"] == "v0.2.0"
    assert fake.patches == [{"draft": False, "prerelease": True, "make_latest": "false"}]  # one call, never the latest release
    assert [c[0] for c in fake.mutating_calls()] == ["PATCH"] and fake.mutating_calls()[0][1].endswith(f"/releases/{done['id']}")
    assert result["id"] == done["id"] and result["immutable"] is True and result["sha256"] == digest and result["unclear"] == ""
    assert result["assets"] == sorted([FACTS["name"], FACTS["name"] + ".sha256"]) and "published" in result["summary"].lower()
    # Everything was checked before the one call, and the release was read again after it.
    where = [i for i, call in enumerate(fake.calls) if call[0] == "PATCH"]
    assert len(where) == 1
    before, after = fake.calls[:where[0]], fake.calls[where[0] + 1:]
    assert any("releases/assets/" in url for _, url in before) and any("git/ref/tags/v0.2.0" in url for _, url in before)
    assert any(url.endswith(f"/releases/{done['id']}") for _, url in after) and any("git/ref/tags/v0.2.0" in url for _, url in after)
    assert [m for m, _ in after] == ["GET"] * len(after) and len(after) >= 3
    # The files that were checked are the draft's own, downloaded again into the work folder.
    assert (tmp_path / "published" / FACTS["name"]).read_bytes() == b"MU-installer bytes"
    # What the read-back shows is held to: a release that is not immutable, not a pre-release, or whose tag moved is refused, in
    # words that say it is public and was left alone (nothing is deleted or changed back).
    for label, setup, fragment in (
        ("not immutable", lambda f: setattr(f, "immutable_on_publish", False), "immutable"),
        ("the tag moves after the publish", lambda f: f.before.append(lambda fk, n, m, u: fk.tag_at("v0.2.0", "b" * 40) if m == "PATCH" else None), "moved"),
    ):
        fake, done, digest = publish_world(tmp_path / label.replace(" ", "-"))
        setup(fake)
        message = refused_with(lambda: rg().publish_release(api_for(fake), **publish_args(tmp_path / label.replace(" ", "-"), fake, done, digest)), fragment)
        assert "public" in message and "left alone" in message, label
        assert {c[0] for c in fake.calls} <= {"GET", "PATCH"} and fake.releases[done["id"]]["draft"] is False, label


def test_publish_refuses_a_file_that_changed_in_the_draft(tmp_path):
    name = FACTS["name"]
    sidecar = name + ".sha256"

    def change_bytes(asset_name, data, keep_github_digest=True):
        def apply(fake, done):
            asset = asset_named(fake, asset_name)
            asset["bytes"] = data
            if not keep_github_digest:
                asset["digest"] = f"sha256:{sha256_of(data)}"
        return apply

    def digest_of(asset_name, value):
        return lambda fake, done: asset_named(fake, asset_name).update(digest=value)

    def add_file(fake, done):
        fake.next_id += 1
        fake.assets[fake.next_id] = {"id": fake.next_id, "name": "extra.txt", "bytes": b"x", "release": done["id"], "digest": f"sha256:{sha256_of(b'x')}"}

    def drop_file(asset_name):
        return lambda fake, done: fake.assets.pop(asset_named(fake, asset_name)["id"])

    other_line = f"{'0' * 64} *{name}\n".encode()
    cases = [
        ("the installer's bytes changed", change_bytes(name, b"MU-another installer"), "differs"),
        ("the installer's bytes changed and GitHub's digest followed", change_bytes(name, b"MU-another installer", False), "differs"),
        ("GitHub's digest for the installer differs", digest_of(name, "sha256:" + "0" * 64), "digest"),
        ("GitHub gives no digest for the installer", digest_of(name, None), "digest"),
        ("GitHub's digest for the sidecar differs", digest_of(sidecar, "sha256:" + "1" * 64), "digest"),
        ("the sidecar says another digest", change_bytes(sidecar, other_line, False), "sidecar"),
        ("the sidecar is not one line", change_bytes(sidecar, (other_line + other_line), False), "sidecar"),
        ("a third file was added", add_file, "assets"),
        ("the sidecar is gone", drop_file(sidecar), "assets"),
        ("the installer is gone", drop_file(name), "assets"),
        ("the release is already public", lambda fake, done: fake.releases[done["id"]].update(draft=False), "draft"),
        ("the release is not a pre-release", lambda fake, done: fake.releases[done["id"]].update(prerelease=False), "pre-release"),
        ("the release belongs to another tag", lambda fake, done: fake.releases[done["id"]].update(tag_name="v0.9.9"), "tag"),
    ]
    refused = 0
    for label, change, fragment in cases:
        folder = tmp_path / f"case-{refused}"
        fake, done, digest = publish_world(folder)
        change(fake, done)
        refused_with(lambda: rg().publish_release(api_for(fake), **publish_args(folder, fake, done, digest)), fragment)
        assert fake.patches == [] and [c for c in fake.calls if c[0] != "GET"] == [], label  # nothing was changed
        assert fake.releases[done["id"]].get("draft") is not None and "immutable" not in fake.releases[done["id"]], label
        refused += 1
    # The digest the build output is the reference: a draft whose files are consistent among themselves but are not that build is refused.
    folder = tmp_path / "other-build"
    fake, done, digest = publish_world(folder)
    refused_with(lambda: rg().publish_release(api_for(fake), **publish_args(folder, fake, done, sha256_of(b"MU-another build"))), "differs from the digest")
    assert fake.patches == []
    refused += 1
    assert refused == len(cases) + 1 == 14
    # The control: the same world with no change publishes (so the refusals above are about the change alone).
    folder = tmp_path / "control"
    fake, done, digest = publish_world(folder)
    assert rg().publish_release(api_for(fake), **publish_args(folder, fake, done, digest))["id"] == done["id"]


def test_publish_acts_on_the_recorded_draft_never_the_newest(tmp_path):
    fake, done, digest = publish_world(tmp_path)
    newer = fake.add_release("v0.2.0", draft=True, prerelease=True)  # another draft for the tag appears, with a later id
    assert newer > done["id"]
    rg().publish_release(api_for(fake), **publish_args(tmp_path, fake, done, digest))
    assert fake.releases[done["id"]]["draft"] is False and fake.releases[newer]["draft"] is True
    assert [url for method, url in fake.calls if method == "PATCH"] == [f"https://api.github.com/repos/{REPO}/releases/{done['id']}"]
    # And the other way round: the recorded draft is the one judged, so a bad recorded draft is not saved by a good newer one.
    folder = tmp_path / "second"
    fake, done, digest = publish_world(folder)
    asset_named(fake, FACTS["name"])["bytes"] = b"MU-another installer"
    fake.add_release("v0.2.0", draft=True, prerelease=True)
    refused_with(lambda: rg().publish_release(api_for(fake), **publish_args(folder, fake, done, digest)), "differs")
    assert fake.patches == []
    for wrong in (0, -1, "5", None, True, 1.5):
        with pytest.raises(rg().Refused):
            rg().publish_release(api_for(fake), **publish_args(folder, fake, done, digest, release_id=wrong))


def test_publish_refuses_without_both_statements(tmp_path):
    name = FACTS["name"]
    refused = 0
    for label, overrides, fragment in (
        ("no attestation for the binding statement", {"binding": []}, "no attestation"),
        ("no attestation for the build provenance", {"provenance": []}, "no attestation"),
        ("gh fails for the provenance", {"provenance": lambda args: subprocess.CompletedProcess(args, 1, "", "no matching attestations")}, "exit 1"),
        ("the binding names another tag", {"binding": [verified_entry("binding", name, sha256_of(b"MU-installer bytes"), tag="v0.1.9")]}, "tag"),
        ("the binding names another commit", {"binding": [verified_entry("binding", name, sha256_of(b"MU-installer bytes"), source="b" * 40)]}, "sourceCommit"),
        ("signed by another workflow", {"provenance": [verified_entry("provenance", name, sha256_of(b"MU-installer bytes"),
                                                                       cert=certificate(buildSignerURI=f"https://github.com/{REPO}/.github/workflows/other.yml@{MAIN}"))]}, "signer"),
    ):
        folder = tmp_path / f"case-{refused}"
        fake, done, digest = publish_world(folder)
        gh = fake_gh(folder, digest, name, **overrides)
        refused_with(lambda: rg().publish_release(api_for(fake), **publish_args(folder, fake, done, digest, run_gh=gh)), fragment)
        assert fake.patches == [] and fake.releases[done["id"]]["draft"] is True, label
        refused += 1
    assert refused == 6
    folder = tmp_path / "control"
    fake, done, digest = publish_world(folder)
    gh = fake_gh(folder, digest, name)
    rg().publish_release(api_for(fake), **publish_args(folder, fake, done, digest, run_gh=gh))
    assert len(gh.calls) == 2 and all(call[:2] == ["attestation", "verify"] for call in gh.calls)  # both statements were asked for


def test_publish_refuses_a_moved_tag(tmp_path):
    for label, hook in (("before anything", None), ("while the statements are checked", "gh")):
        folder = tmp_path / label.replace(" ", "-")
        fake, done, digest = publish_world(folder)
        gh = fake_gh(folder, digest, FACTS["name"])
        if hook is None:
            fake.tag_at("v0.2.0", "b" * 40)
        else:
            inner = gh

            def moving(args, inner=inner, fake=fake):
                fake.tag_at("v0.2.0", "b" * 40)
                return inner(args)

            moving.calls = inner.calls
            gh = moving
        refused_with(lambda: rg().publish_release(api_for(fake), **publish_args(folder, fake, done, digest, run_gh=gh)), "moved")
        assert fake.patches == [] and fake.releases[done["id"]]["draft"] is True, label
    # No tag at all is a refusal too.
    folder = tmp_path / "gone"
    fake, done, digest = publish_world(folder)
    fake.tag_refs.clear()
    refused_with(lambda: rg().publish_release(api_for(fake), **publish_args(folder, fake, done, digest)), "not found")
    assert fake.patches == []


def test_an_unclear_publish_answer_is_read_back_and_never_undone(tmp_path):
    outcomes = {}
    # The call took effect but the answer was lost, broken or an error: the release is read and what it shows is reported.
    for answer in ("502", "garbled", "unreachable"):
        folder = tmp_path / answer
        fake, done, digest = publish_world(folder)
        fake.patch_answer = answer
        result = rg().publish_release(api_for(fake), **publish_args(folder, fake, done, digest))
        assert result["unclear"] and "published" in result["summary"].lower(), answer
        assert fake.releases[done["id"]]["draft"] is False and len(fake.patches) == 1  # one call, never repeated
        assert {c[0] for c in fake.calls} <= {"GET", "PATCH"}
        outcomes[answer] = result["unclear"]
    assert len(outcomes) == 3 and all(outcomes.values())
    # The call did not take effect (an error answer, nothing changed): the release still shows a draft, and the refusal says so
    # and that nothing was changed back.
    for answer in ("502", "garbled", "unreachable", "422"):
        folder = tmp_path / ("lost-" + answer)
        fake, done, digest = publish_world(folder)
        fake.patch_answer = answer
        fake.patch_applies = False
        message = refused_with(lambda: rg().publish_release(api_for(fake), **publish_args(folder, fake, done, digest)), "still a draft")
        assert "nothing was changed back" in message
        assert fake.releases[done["id"]]["draft"] is True and len(fake.patches) == 1
        assert {c[0] for c in fake.calls} <= {"GET", "PATCH"}
    # The read after the call fails as well: it is said plainly, and still nothing is deleted or changed back.
    folder = tmp_path / "unreadable"
    fake, done, digest = publish_world(folder)
    fake.patch_answer = "unreachable"

    def nothing_readable(fk, number, method, url):
        if fk.patches and method == "GET":
            raise rg().Refused(f"GET {url} could not reach GitHub (TimeoutError)")

    fake.before.append(nothing_readable)
    message = refused_with(lambda: rg().publish_release(api_for(fake), **publish_args(folder, fake, done, digest)), "could not be read")
    assert "nothing was changed back" in message and len(fake.patches) == 1
    assert not [c for c in fake.calls if c[0] == "DELETE"]
    # The source holds no deletion of a release after the publishing call, and no second call that changes it.
    text = SCRIPT.read_text(encoding="utf-8")
    after = text[text.index("def publish_release"):]
    after = after[:after.index("\ndef ", 10)] if "\ndef " in after[10:] else after
    assert "api.delete" not in after and after.count("api.patch(") == 1


JOB_NAME = "Publish the pre-release"


def publish_environment(tmp_path: Path, done: dict, digest: str, **change) -> dict:
    env = {"GITHUB_TOKEN": TOKEN_VALUE, "GH_TOKEN": TOKEN_VALUE, "GITHUB_REPOSITORY": REPO, "TAG": "v0.2.0", "SOURCE": SOURCE_A,
           "VERSION": "0.2.0", "EXPECTED_SHA256": digest, "RELEASE_ID": str(done["id"]), "WORK_DIR": str(tmp_path / "published"),
           "RELEASE_ON_MERGE": "on", "TAG_EXISTED": "false", "DRAFT_ATTEMPT": "1", "GITHUB_RUN_ID": "700", "GITHUB_RUN_ATTEMPT": "1"}
    env.update(change)
    return {name: value for name, value in env.items() if value is not None}


def attempt_jobs(*rows: tuple[str, str | None, str]) -> list[dict]:
    """(name, conclusion, status) as the API lists a run attempt's jobs."""
    return [{"id": 9000 + i, "name": name, "conclusion": conclusion, "status": status} for i, (name, conclusion, status) in enumerate(rows)]


def test_publish_refuses_after_an_earlier_attempt_tried_to_publish(tmp_path, capsys):
    """An earlier publish job that had a runner, or may have had one, is a refusal. One that never had a runner could not have
    published: GitHub lists it as skipped, or, when the whole run was cancelled while it waited, as cancelled with no runner and no
    steps (read from public runs, 2026-12-12); a run that was cut off before its draft can then be finished by a re-run."""
    name = FACTS["name"]
    never = {"runner_id": None, "steps": []}
    rows = [
        # (what an earlier attempt's publish job looked like, does the later attempt publish?)
        ("cancelled while it ran", {"conclusion": "cancelled", "runner_id": 41, "steps": [{"name": "Fetch the guard"}]}, False),
        ("cancelled with a runner, before a step", {"conclusion": "cancelled", "runner_id": 41, "steps": []}, False),
        ("cancelled with steps and no runner named", {"conclusion": "cancelled", "runner_id": None, "steps": [{"name": "x"}]}, False),
        ("cancelled, and the runner is not said", {"conclusion": "cancelled", "steps": []}, False),
        ("cancelled, and the steps are not said", {"conclusion": "cancelled", "runner_id": None}, False),
        ("failed, with no runner", {"conclusion": "failure", **never}, False),
        ("not finished, with no runner yet", {"conclusion": None, "status": "queued", **never}, False),
        ("cancelled before it had a runner", {"conclusion": "cancelled", **never}, True),
        ("cancelled before it had a runner (the id as 0)", {"conclusion": "cancelled", "runner_id": 0, "steps": []}, True),
        ("skipped", {"conclusion": "skipped", **never}, True),
    ]
    published = 0
    for number, (label, row, publishes) in enumerate(rows):
        folder = tmp_path / f"attempt-{number}"
        fake, done, digest = publish_world(folder)
        fake.jobs[(700, 1)] = [{"id": 9000, "name": "a job that ended well", "conclusion": "success", "status": "completed"},
                               {"id": 9001, "name": JOB_NAME, "status": "completed", **row}]
        capsys.readouterr()
        code = run_cli(["publish"], publish_environment(folder, done, digest, GITHUB_RUN_ATTEMPT="2"), tmp_path, transport=fake,
                       run_gh=fake_gh(folder, digest, name))
        assert code == (0 if publishes else 1), (label, capsys.readouterr().err)
        assert fake.releases[done["id"]]["draft"] is (not publishes) and bool(fake.patches) is publishes, label
        published += publishes
    assert published == 3 and len(rows) == 10


def test_the_publish_command_checks_the_switch_and_the_tag_again_and_every_earlier_attempt(tmp_path, capsys):
    assert rg().PUBLISH_JOB_NAME == JOB_NAME
    name = FACTS["name"]
    # The switch and the tag's state are the guard's rule as well as the workflow's: anything but exactly `on`, or a tag that
    # was there when the run began (or no answer about it), is a refusal that reads nothing from GitHub.
    refused = 0
    for change in ({"RELEASE_ON_MERGE": ""}, {"RELEASE_ON_MERGE": "off"}, {"RELEASE_ON_MERGE": "ON"}, {"RELEASE_ON_MERGE": "on "},
                   {"RELEASE_ON_MERGE": None}, {"TAG_EXISTED": "true"}, {"TAG_EXISTED": ""}, {"TAG_EXISTED": "True"}, {"TAG_EXISTED": None}):
        folder = tmp_path / f"off-{refused}"
        fake, done, digest = publish_world(folder)
        assert run_cli(["publish"], publish_environment(folder, done, digest, **change), tmp_path, transport=fake,
                       run_gh=fake_gh(folder, digest, name)) == 1
        assert fake.calls == [] and fake.patches == [], change
        refused += 1
    assert refused == 9
    capsys.readouterr()
    # The first attempt of a run has no earlier one: it publishes.
    folder = tmp_path / "first"
    fake, done, digest = publish_world(folder)
    assert run_cli(["publish"], publish_environment(folder, done, digest), tmp_path, transport=fake, run_gh=fake_gh(folder, digest, name)) == 0
    assert fake.releases[done["id"]]["draft"] is False
    assert "published" in capsys.readouterr().out.lower()
    # A later attempt reads each earlier attempt's jobs of this run (only this run's): any publish job that is not skipped refuses.
    refused = 0
    started = [("a job that ended well", "success", "completed")]
    for label, rows, readable in (
        ("a publish job that succeeded", started + [(JOB_NAME, "success", "completed")], True),
        ("a publish job that failed", started + [(JOB_NAME, "failure", "completed")], True),
        ("a publish job that was cancelled", started + [(JOB_NAME, "cancelled", "completed")], True),
        ("a publish job that timed out", started + [(JOB_NAME, "timed_out", "completed")], True),
        ("a publish job still running", started + [(JOB_NAME, None, "in_progress")], True),
        ("a publish job waiting for approval", started + [(JOB_NAME, None, "waiting")], True),
        ("a publish job queued", started + [(JOB_NAME, None, "queued")], True),
        ("a publish job with a conclusion nobody knows", started + [(JOB_NAME, "neutral", "completed")], True),
        ("jobs that cannot be read", [], False),
        ("no jobs listed at all", [], True),
    ):
        folder = tmp_path / f"earlier-{refused}"
        fake, done, digest = publish_world(folder)
        if readable:
            fake.jobs[(700, 1)] = attempt_jobs(*rows)
        else:
            fake.unreadable_attempts.add((700, 1))
        fake.jobs[(700, 2)] = attempt_jobs(*started)
        capsys.readouterr()
        assert run_cli(["publish"], publish_environment(folder, done, digest, GITHUB_RUN_ATTEMPT="3"), tmp_path, transport=fake,
                       run_gh=fake_gh(folder, digest, name)) == 1, label
        assert fake.patches == [] and fake.releases[done["id"]]["draft"] is True, label
        assert any("/runs/700/attempts/1/jobs" in url for _, url in fake.calls), label  # the earlier attempt was read
        assert "release-guard:" in capsys.readouterr().err
        refused += 1
    assert refused == 10
    # Skipped is the one answer that lets it through, in every earlier attempt; other jobs of earlier attempts do not matter.
    folder = tmp_path / "skipped"
    fake, done, digest = publish_world(folder)
    fake.jobs[(700, 1)] = attempt_jobs(*started, (JOB_NAME, "skipped", "completed"))
    fake.jobs[(700, 2)] = attempt_jobs(("Publish the pre-release notes", "failure", "completed"), (JOB_NAME, "skipped", "completed"))
    assert run_cli(["publish"], publish_environment(folder, done, digest, GITHUB_RUN_ATTEMPT="3"), tmp_path, transport=fake,
                   run_gh=fake_gh(folder, digest, name)) == 0
    assert [url for _, url in fake.calls if "/attempts/" in url and "/runs/700/" in url] != [] and fake.releases[done["id"]]["draft"] is False
    # A run id that is not a number is refused before it is put in an address.
    folder = tmp_path / "bad-run"
    fake, done, digest = publish_world(folder)
    for change in ({"GITHUB_RUN_ID": "7/../8"}, {"GITHUB_RUN_ATTEMPT": "0"}, {"GITHUB_RUN_ATTEMPT": "2x"}, {"GITHUB_RUN_ID": None}):
        assert run_cli(["publish"], publish_environment(folder, done, digest, **change), tmp_path, transport=fake,
                       run_gh=fake_gh(folder, digest, name)) == 1
    assert fake.patches == []


DRAFT_JOB = "Make the draft release"
RAN = {"status": "completed", "runner_id": 41, "steps": [{"name": "Fetch the guard"}]}
NEVER_RAN = {"status": "completed", "runner_id": None, "steps": []}


def drafted(conclusion: str | None, **more) -> list[dict]:
    """An attempt's jobs: one that ended well, the draft job as given, and a publish job that never ran."""
    return [{"id": 9000, "name": "a job that ended well", "conclusion": "success", **RAN},
            {"id": 9001, "name": DRAFT_JOB, "conclusion": conclusion, **more},
            {"id": 9002, "name": JOB_NAME, "conclusion": "skipped", **NEVER_RAN}]


def test_a_version_published_by_another_run_and_deleted_never_comes_back_through_this_one(tmp_path, capsys):
    """Run 700 fails before the tag is made; run 701, started by hand, publishes the version; its release is deleted and the tag stays.
    "Re-run failed jobs" on 700 keeps 700's first answer (the tag was not there) and never published itself, so only the other run
    tells. Any other run of the version that reached its draft job, or may have, is a refusal; the run ends at its draft."""
    assert rg().DRAFT_JOB_NAME == DRAFT_JOB
    name = FACTS["name"]
    rows = [
        # (the other run, its attempts' jobs, does this run publish?)
        ("it published", release_row(701), {1: drafted("success", **RAN)}, False),
        ("its draft job failed", release_row(701), {1: drafted("failure", **RAN)}, False),
        ("its draft job was cancelled while it ran", release_row(701), {1: drafted("cancelled", **RAN)}, False),
        ("its draft job's runner is not said", release_row(701), {1: drafted("cancelled", status="completed", steps=[])}, False),
        ("only its first attempt got there", release_row(701, attempt=2), {1: drafted("success", **RAN), 2: drafted("skipped", **NEVER_RAN)}, False),
        ("only its last attempt got there", release_row(701, attempt=2), {1: drafted("skipped", **NEVER_RAN), 2: drafted("success", **RAN)}, False),
        ("it was started again and waits, but had got there", release_row(701, status="queued", attempt=2), {1: drafted("success", **RAN)}, False),
        ("it lists no jobs", release_row(701), {}, False),
        ("its attempt is not a number", release_row(701) | {"run_attempt": None}, {1: drafted("skipped", **NEVER_RAN)}, False),
        ("it ended before its draft job", release_row(701), {1: drafted("skipped", **NEVER_RAN)}, True),
        ("it was cancelled before its draft job had a runner", release_row(701), {1: drafted("cancelled", **NEVER_RAN)}, True),
        ("it waits for this one to end", release_row(701, status="pending"), {}, True),
        # Read on GitHub, 2026-12-12: a run cancelled while it waited its turn is finished, cancelled, and lists no job at all.
        ("it was cancelled while it waited its turn", release_row(701) | {"conclusion": "cancelled"}, {}, True),
        ("it waited again and was cancelled, but had got there", release_row(701, attempt=2) | {"conclusion": "cancelled"},
         {1: drafted("success", **RAN)}, False),
        ("it was cancelled, and an attempt before lists no jobs", release_row(701, attempt=2) | {"conclusion": "cancelled"},
         {2: drafted("skipped", **NEVER_RAN)}, False),
        ("it failed and lists no jobs", release_row(701) | {"conclusion": "failure"}, {}, False),
        ("it is another version's", release_row(701, tag="v0.1.9"), {1: drafted("success", **RAN)}, True),
    ]
    published = 0
    for number, (label, other, jobs, publishes) in enumerate(rows):
        folder = tmp_path / f"other-{number}"
        fake, done, digest = publish_world(folder)
        fake.release_runs.append(other)
        fake.jobs[(700, 1)] = drafted("skipped", **NEVER_RAN)
        for attempt, listed in jobs.items():
            fake.jobs[(701, attempt)] = listed
        capsys.readouterr()
        code = run_cli(["publish"], publish_environment(folder, done, digest, GITHUB_RUN_ATTEMPT="2", DRAFT_ATTEMPT="2"), tmp_path,
                       transport=fake, run_gh=fake_gh(folder, digest, name))
        printed = capsys.readouterr().err
        assert code == (0 if publishes else 1), (label, printed)
        assert fake.releases[done["id"]]["draft"] is (not publishes) and bool(fake.patches) is publishes, label
        assert publishes or "701" in printed, (label, printed)  # the refusal names the other run
        published += publishes
    assert published == 5 and len(rows) == 17
    # The first attempt of a run looks too, and jobs that cannot be read are a refusal.
    for number, unreadable in enumerate((False, True)):
        folder = tmp_path / f"first-{number}"
        fake, done, digest = publish_world(folder)
        fake.release_runs.append(release_row(701))
        fake.jobs[(701, 1)] = drafted("success", **RAN)
        if unreadable:
            fake.unreadable_attempts.add((701, 1))
        assert run_cli(["publish"], publish_environment(folder, done, digest), tmp_path, transport=fake,
                       run_gh=fake_gh(folder, digest, name)) == 1
        assert fake.patches == []
    # A list that does not hold this very run, under this version's title, cannot say there is no other one.
    for number, listed in enumerate(([], [release_row(702, tag="v0.1.9")], [release_row(700, tag="v0.1.9")])):
        folder = tmp_path / f"unlisted-{number}"
        fake, done, digest = publish_world(folder)
        fake.release_runs = listed
        assert run_cli(["publish"], publish_environment(folder, done, digest), tmp_path, transport=fake,
                       run_gh=fake_gh(folder, digest, name)) == 1
        assert fake.patches == [] and "does not list this run" in capsys.readouterr().err


def test_a_draft_made_again_by_a_rerun_after_an_earlier_one_was_finished_is_never_published(tmp_path, capsys):
    """A run with the switch off ends at its draft; a person publishes it, and later deletes the release. With the switch on, "Re-run job"
    on the draft job makes a new draft of the same version. Its publish job never ran before, so the finished draft of the earlier
    attempt is what tells. A draft that was cut off (the tag made, the draft not finished) is still finished by a re-run."""
    name = FACTS["name"]
    rows = [
        # (the attempts before, the attempt the draft is from, this attempt, does it publish?)
        ("the earlier draft was finished", {1: drafted("success", **RAN)}, "2", "2", False),
        ("a finished draft two attempts ago", {1: drafted("success", **RAN), 2: drafted("failure", **RAN)}, "3", "3", False),
        ("the earlier draft was cut off", {1: drafted("cancelled", **RAN)}, "2", "2", True),
        ("the earlier draft failed", {1: drafted("failure", **RAN)}, "2", "2", True),
        ("the same finished draft, only its publish job was never run", {1: drafted("success", **RAN)}, "1", "2", True),
    ]
    published = 0
    for number, (label, before, draft_attempt, attempt, publishes) in enumerate(rows):
        folder = tmp_path / f"again-{number}"
        fake, done, digest = publish_world(folder)
        for earlier, listed in before.items():
            fake.jobs[(700, earlier)] = listed
        capsys.readouterr()
        code = run_cli(["publish"], publish_environment(folder, done, digest, GITHUB_RUN_ATTEMPT=attempt, DRAFT_ATTEMPT=draft_attempt),
                       tmp_path, transport=fake, run_gh=fake_gh(folder, digest, name))
        assert code == (0 if publishes else 1), (label, capsys.readouterr().err)
        assert fake.releases[done["id"]]["draft"] is (not publishes) and bool(fake.patches) is publishes, label
        published += publishes
    assert published == 3 and len(rows) == 5
    # The draft's attempt is a number no higher than this attempt, or nothing is read and nothing is published.
    for number, wrong in enumerate((None, "", "0", "x", "2")):
        folder = tmp_path / f"wrong-{number}"
        fake, done, digest = publish_world(folder)
        assert run_cli(["publish"], publish_environment(folder, done, digest, DRAFT_ATTEMPT=wrong), tmp_path, transport=fake,
                       run_gh=fake_gh(folder, digest, name)) == 1
        assert fake.calls == [] and fake.patches == [], wrong


def test_a_message_that_reaches_a_log_never_holds_either_token(tmp_path, capsys):
    gh_token = "MU-" + "gh-" + "y" * 12
    folder = tmp_path / "masked"
    fake, done, digest = publish_world(folder)
    leaking = lambda args: subprocess.CompletedProcess(args, 1, "", f"error: used {gh_token} and {TOKEN_VALUE}")  # noqa: E731
    env = publish_environment(folder, done, digest, GH_TOKEN=gh_token)
    assert run_cli(["publish"], env, tmp_path, transport=fake, run_gh=leaking) == 1
    printed = capsys.readouterr()
    assert "release-guard:" in printed.err and gh_token not in printed.err + printed.out and TOKEN_VALUE not in printed.err + printed.out


def test_the_make_tag_and_start_site_commands(tmp_path, capsys):
    fake = FakeGitHub()
    env = {"GITHUB_TOKEN": TOKEN_VALUE, "GITHUB_REPOSITORY": REPO, "TAG": "v0.2.0", "SOURCE": SOURCE_A}
    assert run_cli(["make-tag"], env, tmp_path, transport=fake) == 0 and fake.tag_refs["v0.2.0"]["sha"] == SOURCE_A
    assert "v0.2.0" in capsys.readouterr().out
    fake.tag_creation = (422, "Reference update failed")
    fake.tag_refs.clear()
    assert run_cli(["make-tag"], env, tmp_path, transport=fake) == 1
    printed = capsys.readouterr().err
    assert "could not be made" in printed and TOKEN_VALUE not in printed
    for change in ({"TAG": "main"}, {"SOURCE": "abc"}, {"SOURCE": None}, {"TAG": None}):
        fresh = FakeGitHub()
        assert run_cli(["make-tag"], {k: v for k, v in (env | change).items() if v is not None}, tmp_path, transport=fresh) == 1
        assert fresh.calls == []
    fake = FakeGitHub()
    site_env = {"GITHUB_TOKEN": TOKEN_VALUE, "GITHUB_REPOSITORY": REPO}
    assert run_cli(["start-site"], site_env, tmp_path, transport=fake) == 0
    assert fake.dispatches == [("site.yml", {"ref": "main"})]
    fake.dispatch_status = 404
    capsys.readouterr()
    assert run_cli(["start-site"], site_env, tmp_path, transport=fake) == 1
    assert "404" in capsys.readouterr().err


def test_the_draft_command_takes_its_text_from_the_notes_file_and_refuses_a_missing_or_empty_one(tmp_path):
    fake, folder, digest = draft_world(tmp_path)
    notes_file = tmp_path / "release-notes.md"
    notes_file.write_text(NOTES + "\n", encoding="utf-8", newline="\n")
    env = {"GITHUB_TOKEN": TOKEN_VALUE, "GITHUB_REPOSITORY": REPO, "TAG": "v0.2.0", "SOURCE": SOURCE_A, "VERSION": "0.2.0",
           "GITHUB_RUN_ID": "123456", "GITHUB_RUN_ATTEMPT": "1", "EXPECTED_SHA256": digest, "INSTALLER_DIR": str(folder),
           "DRAFT_ID_FILE": str(tmp_path / "draft-id.txt"), "NOTES_FILE": str(notes_file), "GITHUB_OUTPUT": str(tmp_path / "out.txt")}
    assert run_cli(["draft"], env, tmp_path, transport=fake) == 0
    (release,) = fake.releases.values()
    assert release["body"].startswith(NOTES + "\n\n") and release["body"].count(NOTES) == 1
    written = (tmp_path / "out.txt").read_text(encoding="utf-8")
    assert f"draft-id={release['id']}\n" in written and "draft-attempt=1\n" in written
    # No notes file, or an empty one, makes no draft at all.
    for change in ({"NOTES_FILE": str(tmp_path / "missing.md")}, {"NOTES_FILE": None}):
        fresh, folder, digest = draft_world(tmp_path / "again")
        assert run_cli(["draft"], {k: v for k, v in (env | change | {"INSTALLER_DIR": str(folder), "EXPECTED_SHA256": digest}).items() if v is not None},
                       tmp_path, transport=fresh) == 1
        assert fresh.mutating_calls() == [] and fresh.releases == {}
    notes_file.write_text("", encoding="utf-8")
    fresh, folder, digest = draft_world(tmp_path / "empty")
    assert run_cli(["draft"], env | {"INSTALLER_DIR": str(folder), "EXPECTED_SHA256": digest}, tmp_path, transport=fresh) == 1
    assert fresh.mutating_calls() == []


# ---- the command line --------------------------------------------------------------------------------------------------------------

def run_cli(args: list[str], env: dict, cwd: Path, transport=None, run_gh=None):
    """The guard's entry point, in this process (stdout and stderr captured by the caller)."""
    return rg().main(args, env=env, transport=transport, run_gh=run_gh)


def test_the_command_line_reads_only_the_environment_and_writes_outputs_safely(shelf, tmp_path, capsys):
    fake, source = ready(shelf)
    output = tmp_path / "github-output.txt"
    env = shelf.environ(GITHUB_OUTPUT=str(output), NOTES_FILE=str(tmp_path / "kit" / "release-notes.md"))
    cwd = os.getcwd()
    os.chdir(shelf.path)
    try:
        assert run_cli(["authorize"], env, shelf.path, transport=fake) == 0
    finally:
        os.chdir(cwd)
    assert output.read_text(encoding="utf-8") == f"tag=v0.2.0\nsource={source}\nversion=0.2.0\ntag-existed=true\n"
    printed = capsys.readouterr()
    assert "v0.2.0" in printed.out and TOKEN_VALUE not in printed.out + printed.err
    # Outputs: a name of safe characters, a one-line text value (a newline could add another output).
    for name, value in (("Tag", "x"), ("a b", "x"), ("a=b", "x"), ("tag", "x\ny=1"), ("tag", "x\r"), ("tag", 5), ("", "x")):
        with pytest.raises(rg().Refused):
            rg().write_outputs(tmp_path / "never.txt", {name: value})
    assert not (tmp_path / "never.txt").exists()
    # Not understood: an unknown command, extra words, none (exit 2); a refusal is exit 1 with the reason on stderr, token masked.
    assert run_cli(["nothing"], {}, tmp_path) == 2 and run_cli(["authorize", "extra"], {}, tmp_path) == 2 and run_cli([], {}, tmp_path) == 2
    assert {"ship", "make-tag", "publish", "start-site"} <= set(rg().COMMANDS)  # the commands the new workflows run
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
