"""Plan 4 Task 10a: what scripts/previous_release.py decides, run against made-up answers shaped like GitHub's own.

The installer build (.github/workflows/build-installer.yml) upgrades from the last published release as well as from its own
build: this script finds that release, downloads its installer once, and verifies every part of it (GitHub's digest, the
sidecar, the tag's commit, both attestations) before the build installs it. Nothing here calls GitHub: a fake transport answers
in the shapes the releases API has (taken from the live listing on 2026-12-09: ``tag_name``, ``draft``, ``prerelease``,
``published_at`` and assets with ``id``, ``name``, ``size``, ``state`` and ``digest``) and a fake ``gh`` stands in for
``gh attestation verify``. Every refusal is shown to refuse on its own way of being wrong, with the count of what was
covered (a count of zero would pass for any rule), and none of them leaves an output behind."""

import hashlib
import importlib
import json
import os
import re
import subprocess
import sys
from functools import cache
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
REPO = "MU-owner/MU-repo"
SOURCE = "a" * 40
TOKEN = "MU-" + "token-" + "x" * 12  # made up at test time; never a real key


@cache
def pr():
    """The script, loaded when a test needs it (so a missing script fails these tests only)."""
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    return importlib.import_module("previous_release")


def guard():
    pr()
    return importlib.import_module("release_guard")


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def installer_bytes(tag: str) -> bytes:
    return b"MU-installer of " + tag.encode() + bytes(range(256)) * 8


def name_of(tag: str) -> str:
    return f"TranscriptShelf-Setup-{tag[1:]}.exe"


class FakeGitHub:
    """api.github.com and the storage it redirects downloads to, as one transport (``Api``'s ``transport``). ``after_list`` is
    called once, after the first page of the releases list was answered (a release can be published while the build runs)."""

    def __init__(self) -> None:
        self.releases: list[dict] = []
        self.blobs: dict[int, bytes] = {}
        self.tag_refs: dict[str, str] = {}
        self.downloaded: list[int] = []
        self.paths: list[str] = []
        self.after_list = None
        self._ids = 1000

    def next_id(self) -> int:
        self._ids += 1
        return self._ids

    def add_asset(self, release: dict, name: str, data: bytes, **over) -> dict:
        asset = {"id": self.next_id(), "name": name, "size": len(data), "state": "uploaded", "digest": f"sha256:{sha256_of(data)}"}
        asset.update(over)
        if over.get("digest", 1) is None:
            del asset["digest"]
        self.blobs[asset["id"]] = data
        release["assets"].append(asset)
        return asset

    def add_release(self, tag: str, *, data: bytes | None = None, draft: bool = False, prerelease: bool = True,
                    sidecar: str | None = None, installer_over: dict | None = None, extra_asset: bool = False,
                    body: str | None = "SHA-256 of the installer: MU-notes\n") -> dict:
        data = installer_bytes(tag) if data is None else data
        release = {"id": self.next_id(), "tag_name": tag, "name": f"Transcript Shelf {tag[1:]}", "draft": draft,
                   "prerelease": prerelease, "published_at": None if draft else "2026-12-07T15:05:50Z", "assets": [], "body": body}
        # An asset listing may describe other bytes than the download serves: ``installer_over`` changes what the listing says.
        self.add_asset(release, name_of(tag), data, **(installer_over or {}))
        line = sidecar if sidecar is not None else f"{sha256_of(data)}  {name_of(tag)}\n"
        self.add_asset(release, name_of(tag) + ".sha256", line.encode("utf-8"))
        if extra_asset:
            self.add_asset(release, "MU-notes.txt", b"MU-notes")
        self.releases.append(release)
        if not draft:
            self.tag_refs[tag] = SOURCE
        return release

    def __call__(self, method: str, url: str, headers: dict, body):
        reply = guard().Reply
        parts = urlsplit(url)
        assert parts.scheme == "https" and method == "GET", (method, url)
        if parts.netloc == "storage.example.invalid":
            assert "authorization" not in headers  # the token never goes to the storage address
            asset = int(re.fullmatch(r"/blob/(\d+)", parts.path)[1])
            self.downloaded.append(asset)
            return reply(200, {}, self.blobs[asset])
        assert parts.netloc == "api.github.com", url
        base = f"/repos/{REPO}/"
        assert parts.path.startswith(base) and headers["authorization"] == f"Bearer {TOKEN}", url
        rest = parts.path[len(base):]
        self.paths.append(rest + (f"?{parts.query}" if parts.query else ""))
        query = parse_qs(parts.query)
        if rest == "releases":
            size, number = int(query["per_page"][0]), int(query["page"][0])
            page = self.releases[(number - 1) * size:number * size]
            answer = reply(200, {}, json.dumps(page).encode())
            if self.after_list is not None and number == 1:
                hook, self.after_list = self.after_list, None
                hook()
            return answer
        found = re.fullmatch(r"git/ref/tags/(.+)", rest)
        if found:
            if found[1] not in self.tag_refs:
                return reply(404, {}, b'{"message": "Not Found"}')
            return reply(200, {}, json.dumps({"ref": f"refs/tags/{found[1]}", "object": {"type": "commit", "sha": self.tag_refs[found[1]]}}).encode())
        found = re.fullmatch(r"releases/assets/(\d+)", rest)
        if found and int(found[1]) in self.blobs:
            return reply(302, {"location": f"https://storage.example.invalid/blob/{found[1]}"}, b"")
        return reply(404, {}, b'{"message": "Not Found"}')


class FakeGh:
    """A stand-in for ``gh attestation verify``: like the real one it reads the file it is given and says what it was attested
    as. ``attested`` holds the digests that have attestations; the release statement names the tag the file's own name says."""

    def __init__(self) -> None:
        self.attested: set[str] = set()
        self.seen: list[dict] = []

    def __call__(self, args):
        g = guard()
        assert args[:2] == ["attestation", "verify"]
        path = Path(args[2])
        data = path.read_bytes()
        digest = sha256_of(data)
        self.seen.append({"path": path, "sha256": digest, "name": path.name})
        if digest not in self.attested:
            return subprocess.CompletedProcess(args, 1, "", "no attestations found for this digest")
        binding = args[args.index("--predicate-type") + 1] == g.BINDING_PREDICATE_TYPE
        version = re.fullmatch(r"TranscriptShelf-Setup-(.+)\.exe", path.name)[1]
        predicate = (g.binding_predicate(tag=f"v{version}", source=SOURCE, version=version, repository=REPO, name=path.name, sha256=digest)
                     if binding else {"buildDefinition": {}})
        certificate = {"sourceRepositoryRef": "refs/heads/main", "githubWorkflowTrigger": "workflow_dispatch",
                       "runnerEnvironment": "github-hosted", "issuer": "https://token.actions.githubusercontent.com",
                       "buildSignerURI": f"https://github.com/{REPO}/.github/workflows/release.yml@refs/heads/main",
                       "sourceRepositoryURI": f"https://github.com/{REPO}"}
        entry = {"attestation": {"bundle": {}}, "verificationResult": {
            "signature": {"certificate": certificate},
            "statement": {"_type": g.STATEMENT_TYPE, "predicateType": g.BINDING_PREDICATE_TYPE if binding else g.PROVENANCE_TYPE,
                          "subject": [{"name": path.name, "digest": {"sha256": digest}}], "predicate": predicate}}}
        return subprocess.CompletedProcess(args, 0, json.dumps([entry]), "")


def next_patch(version: str) -> str:
    major, minor, patch = version.split(".")
    return f"{major}.{minor}.{int(patch) + 1}"


class World:
    """One run of the build's fetch step: the candidate installer (as the build made it), the next-version build beside it, the
    GitHub stand-in with a published release, and the attestation stand-in that knows that release's installer."""

    def __init__(self, tmp_path: Path, candidate: str = "0.3.0", published: str | None = "v0.2.0", with_next: bool = True) -> None:
        self.github = FakeGitHub()
        self.gh = FakeGh()
        self.candidate = tmp_path / "installer" / f"TranscriptShelf-Setup-{candidate}.exe"
        self.candidate.parent.mkdir(parents=True)
        self.candidate.write_bytes(b"MU-candidate " + candidate.encode())
        self.next_dir = tmp_path / "installer-next"
        self.next_dir.mkdir()
        self.next = self.next_dir / f"TranscriptShelf-Setup-{next_patch(candidate)}.exe"
        if with_next:
            self.next.write_bytes(b"MU-next " + candidate.encode())
        self.out = tmp_path / "github-output"
        self.work = tmp_path / "previous-release"
        if published:
            self.publish(published)

    def publish(self, tag: str, **kwargs) -> dict:
        release = self.github.add_release(tag, **kwargs)
        # The attestations are for the real installer; a test that plants another file in the download keeps these.
        self.gh.attested.add(sha256_of(installer_bytes(tag) if kwargs.get("data") is None else kwargs["data"]))
        return release

    def env(self, **over) -> dict:
        env = {"GITHUB_TOKEN": TOKEN, "GITHUB_REPOSITORY": REPO, "CANDIDATE": str(self.candidate), "NEXT_DIR": str(self.next_dir),
               "WORK_DIR": str(self.work), "GITHUB_OUTPUT": str(self.out), "REQUIRE_PREVIOUS": "false"}
        env.update(over)
        return {key: value for key, value in env.items() if value is not None}

    def run(self, capsys, **over) -> tuple[int, str, str]:
        code = pr().main([], env=self.env(**over), transport=self.github, run_gh=self.gh)
        said = capsys.readouterr()
        assert TOKEN not in said.out + said.err  # the token is never printed
        return code, said.out, said.err

    def outputs(self) -> dict:
        if not self.out.exists():
            return {}
        lines = self.out.read_text(encoding="utf-8").splitlines()
        assert all("=" in line for line in lines)
        return dict(line.split("=", 1) for line in lines)


@pytest.fixture
def world(tmp_path):
    made = []

    def make(**kwargs) -> World:
        made.append(World(tmp_path / f"world{len(made)}", **kwargs))
        return made[-1]

    return make


# ---- the pick -----------------------------------------------------------------------------------------------------------------


def test_the_pick_and_the_digest_read_are_the_guards_own_functions_so_the_release_judges_a_version_as_the_build_does():
    """Task 2 moved the rules for versions, the withdrawn mark and GitHub's digest into the guard (``ship`` and ``authorize``
    judge a version with them); this script imports them, so the build's upgrade check and the release cannot disagree."""
    for name in ("version_key", "is_withdrawn", "pick_previous", "github_digest"):
        assert getattr(pr(), name) is getattr(guard(), name), name
    assert guard().version_key("0.2.10") > guard().version_key("0.2.9")
    assert guard().github_digest({"assets": [{"name": "a.exe", "digest": "sha256:" + "a" * 64}]}, "a.exe") == "a" * 64
    for release in ({"assets": []}, {"assets": [{"name": "a.exe"}]}, {"assets": [{"name": "a.exe", "digest": "md5:abc"}]},
                    {"assets": [{"name": "a.exe", "digest": "sha256:" + "a" * 64}] * 2}, {"assets": None}, {}):
        with pytest.raises(guard().Refused):
            guard().github_digest(release, "a.exe")


def test_the_pick_is_the_highest_published_version_by_number(world, capsys):
    w = world(candidate="0.3.0", published=None)
    # Listed in no useful order; a pre-release counts; a draft, however high, never does; tags that are not plainly vX.Y.Z are
    # never picked (a suffix, no leading v, two numbers, a leading zero).
    for tag in ("v0.2.9", "v0.2.10", "v0.1.99"):
        w.publish(tag)
    w.publish("v0.9.0", draft=True)
    for odd in ("v0.8.0-rc1", "0.8.0", "v0.8", "v0.08.0", "release-0.8.0"):
        w.github.releases.append({"id": w.github.next_id(), "tag_name": odd, "draft": False, "prerelease": False,
                                  "published_at": "2026-12-07T15:05:50Z", "assets": []})
    picked = pr().pick_previous(w.github.releases)
    assert picked["tag_name"] == "v0.2.10"  # 10 is higher than 9; a text comparison would pick v0.2.9
    assert pr().pick_previous([r for r in w.github.releases if r["tag_name"] != "v0.2.10"])["tag_name"] == "v0.2.9"
    assert pr().pick_previous([w.github.releases[3]]) is None  # a draft only
    assert pr().pick_previous([w.github.releases[-1]]) is None  # a tag that is not plainly vX.Y.Z only
    assert pr().pick_previous([]) is None
    # A pre-release alone is the pick (today's only release, v0.2.0, is one).
    assert pr().pick_previous([w.github.releases[0] | {"prerelease": True}])["tag_name"] == "v0.2.9"
    code, out, err = w.run(capsys)
    assert code == 0, err
    assert w.outputs()["version"] == "0.2.10"
    assert w.github.downloaded and len(w.github.downloaded) == 2  # the installer and its sidecar, once each


def test_a_withdrawn_release_is_never_the_pick(world, capsys):
    """The project withdraws a release by keeping it as a pre-release with a withdrawn line in its notes (UPKEEP.md, "Going
    back"; the withdrawal rule of the release plan). A withdrawn v0.3.0 beside v0.2.0 picks v0.2.0, so the fix release is not
    held up by installing the very release that was withdrawn, and the withdrawn one is never downloaded."""
    w = world(candidate="0.3.1", published="v0.2.0")
    w.publish("v0.3.0", body="Withdrawn: the clean-up box hangs on a clean machine. Use v0.2.0 until the fix.\n")
    withdrawn = w.github.releases[-1]
    assert pr().pick_previous(w.github.releases)["tag_name"] == "v0.2.0"
    assert pr().pick_previous([withdrawn]) is None
    # The line may be worded and marked up as a person writes it, but it is a line of its own that starts with the word.
    for body in ("withdrawn", "WITHDRAWN - see the notes", "> **Withdrawn** (2026-12-20): do not install", "SHA-256 abc\n\n  Withdrawn.\n",
                 "SHA-256 abc\r\nWithdrawn: bad uninstall\r\n"):
        assert pr().pick_previous([withdrawn | {"body": body}]) is None, body
    # Notes that only mention the word are not a withdrawn line; a missing or non-text body is not one either.
    for body in ("This release is not withdrawn.", "Nothing was withdrawn", "SHA-256 abc\n", "", None, 7):
        assert pr().pick_previous([withdrawn | {"body": body}])["tag_name"] == "v0.3.0", body
    code, out, err = w.run(capsys)
    assert code == 0, err
    assert w.outputs()["version"] == "0.2.0" and Path(w.outputs()["upgrade"]) == w.candidate
    assert [seen["name"] for seen in w.gh.seen] == [name_of("v0.2.0")] * 2
    assert "git/ref/tags/v0.3.0" not in w.github.paths and len(w.github.downloaded) == 2
    # Only a withdrawn release and nothing else: nothing to upgrade from (CI skips; the release refuses).
    only = world(candidate="0.3.1", published=None)
    only.publish("v0.3.0", body="Withdrawn: bad build.\n")
    assert only.run(capsys)[0] == 0 and only.outputs() == {"found": "false"}
    only.out.unlink()
    assert only.run(capsys, REQUIRE_PREVIOUS="true")[0] == 1 and only.outputs() == {}


def test_the_pick_reads_every_page_of_the_list(world, capsys):
    w = world(candidate="0.9.0", published=None)
    for number in range(105):
        w.github.releases.append({"id": w.github.next_id(), "tag_name": f"v0.1.{number}", "draft": True, "prerelease": True,
                                  "published_at": None, "assets": []})
    w.publish("v0.2.0")  # the 106th: only on the second page
    assert len(w.github.releases) == 106
    code, out, err = w.run(capsys)
    assert code == 0, err
    assert w.outputs()["version"] == "0.2.0"
    # Read in full once to pick, and once more when the picked tag's release is fetched by its tag.
    pages = ["releases?per_page=100&page=1", "releases?per_page=100&page=2"]
    assert [p for p in w.github.paths if p.startswith("releases?")] == pages * 2


def test_a_release_published_while_the_build_runs_is_not_the_one_that_was_checked(world, capsys):
    """The record that was picked is the record that is fetched, by its tag: a newer release that appears between the list and
    the download changes nothing about what is verified or installed (and so can never be installed unchecked)."""
    w = world(candidate="0.3.0")
    w.github.after_list = lambda: w.publish("v0.9.0")
    code, out, err = w.run(capsys)
    assert code == 0, err
    assert w.outputs()["version"] == "0.2.0"
    assert [seen["name"] for seen in w.gh.seen] == [name_of("v0.2.0")] * 2  # both statements, on the one file
    assert "git/ref/tags/v0.2.0" in w.github.paths and "git/ref/tags/v0.9.0" not in w.github.paths
    assert any(release["tag_name"] == "v0.9.0" for release in w.github.releases)  # it did appear, and was left alone


# ---- what is written for the build ---------------------------------------------------------------------------------------------


def test_a_verified_release_is_written_for_the_build_to_install(world, capsys):
    w = world(candidate="0.3.0")
    code, out, err = w.run(capsys)
    assert code == 0, err
    values = w.outputs()
    assert set(values) == {"found", "installer", "version", "upgrade", "upgrade-to"}
    assert values["found"] == "true" and values["version"] == "0.2.0" and values["upgrade-to"] == "the candidate"
    # The installer is the verified download, and it is the very file the attestations were checked on.
    installer = Path(values["installer"])
    assert installer.name == name_of("v0.2.0") and installer.read_bytes() == installer_bytes("v0.2.0")
    assert installer.parent == w.work
    assert [(seen["path"], seen["name"]) for seen in w.gh.seen] == [(installer, installer.name)] * 2
    assert {seen["sha256"] for seen in w.gh.seen} == {sha256_of(installer_bytes("v0.2.0"))}
    # A higher candidate is upgraded to itself: the exact bytes that ship.
    assert Path(values["upgrade"]) == w.candidate
    assert "0.2.0" in out and "0.3.0" in out


def test_the_upgrade_goes_to_the_next_build_when_the_candidate_is_the_published_version(world, capsys):
    w = world(candidate="0.2.0")
    code, out, err = w.run(capsys)
    assert code == 0, err
    values = w.outputs()
    assert Path(values["upgrade"]) == w.next and values["upgrade-to"] == "the next build" and values["version"] == "0.2.0"
    assert w.next.name == "TranscriptShelf-Setup-0.2.1.exe"


def test_versions_are_compared_as_numbers(world, capsys):
    # 0.2.10 is higher than 0.2.9; as text it would be lower, and the candidate would be refused as a step down.
    w = world(candidate="0.2.10", published="v0.2.9")
    code, out, err = w.run(capsys)
    assert code == 0, err
    assert Path(w.outputs()["upgrade"]) == w.candidate
    lower = world(candidate="0.2.9", published="v0.2.10")
    code, out, err = lower.run(capsys)
    assert code == 1 and "lower" in err and lower.outputs() == {}


def test_in_the_release_the_candidate_must_be_higher_and_a_release_must_exist(world, capsys):
    on = {"REQUIRE_PREVIOUS": "true"}
    higher = world(candidate="0.3.0")
    code, out, err = higher.run(capsys, **on)
    assert code == 0, err
    assert higher.outputs()["upgrade-to"] == "the candidate"
    same = world(candidate="0.2.0")
    code, out, err = same.run(capsys, **on)
    assert code == 1 and "not higher" in err and same.outputs() == {} and not same.github.downloaded
    lower = world(candidate="0.1.0", published="v0.2.0")
    code, out, err = lower.run(capsys, **on)
    assert code == 1 and "lower" in err and lower.outputs() == {}
    none = world(candidate="0.3.0", published=None)
    code, out, err = none.run(capsys, **on)
    assert code == 1 and "no published release" in err and none.outputs() == {}
    # Anything but the text 'true' leaves the requirement off (as the step back's input does).
    for text in ("false", "", "True", "1", "yes", "true "):
        off = world(candidate="0.2.0", published=None)
        code, out, err = off.run(capsys, REQUIRE_PREVIOUS=text)
        assert code == 0 and off.outputs() == {"found": "false"}, text


def test_a_lower_candidate_is_refused_everywhere_and_nothing_is_downloaded(world, capsys):
    for require in ("true", "false"):
        w = world(candidate="0.1.0", published="v0.2.0")
        code, out, err = w.run(capsys, REQUIRE_PREVIOUS=require)
        assert code == 1 and "lower" in err and w.outputs() == {}
        assert w.github.downloaded == [] and w.gh.seen == []


def test_without_a_published_release_ci_says_so_and_skips(world, capsys):
    """A fork or a new repository has no release: a plain line, found=false, nothing installed. Not a pass that hides a failure:
    the line says nothing was checked, and the release (above) refuses the same case."""
    for case in ("none", "draft only", "odd tags only"):
        w = world(candidate="0.3.0", published=None)
        if case == "draft only":
            w.publish("v0.2.0", draft=True)
        if case == "odd tags only":
            w.github.releases.append({"id": 7, "tag_name": "v0.2.0-rc1", "draft": False, "prerelease": True,
                                      "published_at": "2026-12-07T15:05:50Z", "assets": []})
        code, out, err = w.run(capsys)
        assert code == 0, (case, err)
        assert w.outputs() == {"found": "false"}, case
        assert "no published release" in out and "nothing" in out.lower(), case
        assert w.github.downloaded == [] and w.gh.seen == [], case  # a draft is never downloaded


# ---- a previous installer that fails verification stops the job ---------------------------------------------------------------


def refusal_cases():
    """(label, how to spoil the world, a fragment of the plain-words reason). Each one is wrong in exactly one way."""
    other = b"MU-another file" + bytes(range(200))

    def wrong_digest(w):
        w.github.releases.clear()
        w.publish("v0.2.0", installer_over={"digest": f"sha256:{sha256_of(other)}"})

    def wrong_sidecar(w):
        w.github.releases.clear()
        w.publish("v0.2.0", sidecar=f"{sha256_of(other)}  {name_of('v0.2.0')}\n")

    def no_digest(w):
        w.github.releases.clear()
        w.publish("v0.2.0", installer_over={"digest": None})

    def digest_not_hex(w):
        w.github.releases.clear()
        w.publish("v0.2.0", installer_over={"digest": "sha1:" + "a" * 40})

    def download_is_other_bytes(w):
        # The listing and the sidecar describe the real installer; the download serves another file.
        asset = w.github.releases[0]["assets"][0]
        w.github.blobs[asset["id"]] = other

    def not_attested(w):
        w.gh.attested.clear()

    def attested_other(w):
        w.gh.attested = {sha256_of(other)}

    def tag_missing(w):
        w.github.tag_refs.clear()

    def extra_asset(w):
        w.github.releases.clear()
        w.publish("v0.2.0", extra_asset=True)

    def not_uploaded(w):
        w.github.releases.clear()
        w.publish("v0.2.0", installer_over={"state": "starter"})

    def wrong_size(w):
        w.github.releases.clear()
        w.publish("v0.2.0", installer_over={"size": 12})

    return [
        ("a digest that is not the download's", wrong_digest, "differs from the digest"),
        ("a sidecar that says another digest", wrong_sidecar, "the sidecar says"),
        ("a release with no digest from GitHub", no_digest, "gives no sha256 digest"),
        ("a digest that is not sha256", digest_not_hex, "gives no sha256 digest"),
        ("a download that is another file", download_is_other_bytes, "differs from the digest"),
        ("no attestation for the file", not_attested, "gh attestation verify failed"),
        ("an attestation for another file", attested_other, "gh attestation verify failed"),
        ("a tag GitHub does not know", tag_missing, "not found"),
        ("an extra asset", extra_asset, "assets"),
        ("an asset that is not uploaded", not_uploaded, "not uploaded"),
        ("a size that is not the download's", wrong_size, "size"),
    ]


def test_a_previous_installer_that_fails_verification_stops_the_job(world, capsys):
    cases = refusal_cases()
    covered = 0
    for label, spoil, fragment in cases:
        for require in ("false", "true"):  # the same in CI and in the release
            w = world(candidate="0.3.0")
            # The clean world passes first (so the refusal below is the planted fault, not the setup).
            clean = world(candidate="0.3.0")
            assert clean.run(capsys, REQUIRE_PREVIOUS=require)[0] == 0
            spoil(w)
            code, out, err = w.run(capsys, REQUIRE_PREVIOUS=require)
            assert code == 1, (label, out, err)
            assert fragment.lower() in err.lower(), (label, err)
            assert err.startswith("previous-release: "), (label, err)
            assert w.outputs() == {}, (label, "an output was written for an installer that failed its checks")
            covered += 1
    assert covered == 2 * len(cases) == 22


def test_a_failed_attestation_leaves_no_output_even_when_the_files_matched(world, capsys):
    w = world(candidate="0.3.0")
    w.gh.attested.clear()
    code, out, err = w.run(capsys)
    assert code == 1 and "gh attestation verify failed" in err
    assert w.outputs() == {}
    # The checks before it did pass: both files were downloaded, once each, and the attestation was the one that refused.
    assert len(w.github.downloaded) == 2 and len(set(w.github.downloaded)) == 2
    assert w.gh.seen and w.gh.seen[0]["sha256"] == sha256_of(installer_bytes("v0.2.0"))


def test_the_script_refuses_what_it_does_not_understand(world, capsys, tmp_path):
    missing = {"GITHUB_TOKEN": None}, {"GITHUB_REPOSITORY": None}, {"CANDIDATE": None}, {"WORK_DIR": None}, {"GITHUB_OUTPUT": None}
    for over in missing:
        w = world(candidate="0.3.0")
        code, out, err = w.run(capsys, **over)
        assert code == 1 and err.startswith("previous-release: "), over
        assert w.outputs() == {}
    # A candidate that is not an installer of the project's own name (real files, so the name is what is refused), one that is
    # not a file at all, and a repository that is not owner/name.
    for name in ("MU-setup.exe", "TranscriptShelf-Setup-0.3.exe", "TranscriptShelf-Setup-0.3.0.exe.sha256",
                 "TranscriptShelf-Setup-0.03.0.exe", "TranscriptShelf-Setup-v0.3.0.exe"):
        w = world(candidate="0.3.0")
        odd = w.candidate.parent / name
        odd.write_bytes(b"MU-odd")
        code, out, err = w.run(capsys, CANDIDATE=str(odd))
        assert code == 1 and w.outputs() == {} and w.github.downloaded == [], name
        assert "installer" in err, (name, err)
    for over in ({"CANDIDATE": str(tmp_path / "TranscriptShelf-Setup-0.3.0.exe")}, {"GITHUB_REPOSITORY": "MU-owner"},
                 {"GITHUB_REPOSITORY": "../MU-repo"}):
        w = world(candidate="0.3.0")
        code, out, err = w.run(capsys, **over)
        assert code == 1 and w.outputs() == {} and w.github.downloaded == [], over
    # The equal case with no next-version build to upgrade to.
    w = world(candidate="0.2.0", with_next=False)
    code, out, err = w.run(capsys)
    assert code == 1 and "next" in err and w.outputs() == {}
    # More than one file where the next build should be.
    w = world(candidate="0.2.0")
    (w.next_dir / "TranscriptShelf-Setup-0.2.2.exe").write_bytes(b"MU-another")
    code, out, err = w.run(capsys)
    assert code == 1 and "next" in err and w.outputs() == {}
    # The next build must be higher than the candidate.
    w = world(candidate="0.2.0", with_next=False)
    (w.next_dir / "TranscriptShelf-Setup-0.1.9.exe").write_bytes(b"MU-older")
    code, out, err = w.run(capsys)
    assert code == 1 and "higher" in err and w.outputs() == {}


def test_the_script_runs_on_its_own_and_exits_one_when_refused(tmp_path):
    """The real command line: a refusal is exit status 1 with the reason on stderr and nothing on stdout, and the script finds
    its sibling modules when run as a file (as the workflow runs it)."""
    env = {"PATH": "", "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")}
    done = subprocess.run([sys.executable, str(SCRIPTS / "previous_release.py")], capture_output=True, text=True, env=env,
                          stdin=subprocess.DEVNULL, timeout=60, cwd=tmp_path)
    assert done.returncode == 1 and done.stdout == ""
    assert done.stderr.startswith("previous-release: ") and "Traceback" not in done.stderr
