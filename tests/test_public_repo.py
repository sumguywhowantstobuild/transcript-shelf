"""Release plan Task 1: the repository is ready to be public.

Making a repository public shows every commit on every branch and tag, so what is checked here is the whole history,
not only today's files: only GitHub's no-reply addresses in it, no secret in it (gitleaks), none of the maintainer's
private markers in it (a list kept outside the repository), no tool files tracked, and a CI gate that passes only when
every job did. Each check counts what it looked at and is shown to fire on a made-up bad input."""

import ast
import importlib.util
import inspect
import json
import os
import re
import secrets
import shutil
import string
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import yaml

from transcript_shelf import credential, net, settings

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
MARKERS_VARIABLE = "TRANSCRIPT_SHELF_PRIVATE_MARKERS"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_script():
    """The local checks' script (scripts/check.py)."""
    return _load("check_script_for_public_repo", ROOT / "scripts" / "check.py")


def ci_gate():
    """The gate's decision script (loaded when a test needs it, so a missing script fails those tests only)."""
    return _load("ci_gate_script", ROOT / "scripts" / "ci_gate.py")


# ---- git, read and written in a place of its own -------------------------------------------------------------------

def clean_env() -> dict[str, str]:
    """The caller's environment without any GIT_* variable (a hook or a shell may name another repository or index)."""
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def git_out(repo: Path, *args: str, env: dict[str, str] | None = None, check: bool = True) -> bytes:
    done = subprocess.run(["git", "-C", str(repo), "-c", "log.showSignature=false", *args], env=env or clean_env(),
                          capture_output=True, stdin=subprocess.DEVNULL, check=check, timeout=300)
    return done.stdout


@pytest.fixture
def git_env(tmp_path):
    """An environment for the throwaway repositories: a global config of the test's own (an identity, no signing, no hooks,
    no line-ending change), no system config, no GIT_* variable from the caller."""
    config = tmp_path / "gitconfig"
    config.write_text("[user]\n\tname = MU Author\n\temail = mu-author@example.invalid\n[commit]\n\tgpgsign = false\n"
                      "[tag]\n\tgpgsign = false\n[core]\n\tautocrlf = false\n\thooksPath = " + (tmp_path / "no-hooks").as_posix()
                      + "\n[init]\n\tdefaultBranch = main\n", encoding="utf-8")
    env = clean_env()
    env["GIT_CONFIG_GLOBAL"] = str(config)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env


def new_repo(tmp_path: Path, env: dict[str, str], name: str = "repo") -> Path:
    repo = tmp_path / name
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], env=env, check=True, capture_output=True)
    return repo


def commit(repo: Path, env: dict[str, str], files: dict[str, str | bytes | None], message: str,
           author: str | None = None) -> None:
    """Write (or, for None, delete) the files and commit them. ``author`` overrides the author's name."""
    for name, text in files.items():
        if text is None:
            git_out(repo, "rm", "-q", "--", name, env=env)
        else:
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
            git_out(repo, "add", "--", name, env=env)
    git_out(repo, "commit", "-q", "-m", message, env=env | ({"GIT_AUTHOR_NAME": author} if author else {}))


# ---- 1. only no-reply addresses in the history -------------------------------------------------------------------------

NOREPLY_SUFFIX = "@users.noreply.github.com"
WEB_MERGE_ADDRESS = "noreply@github.com"  # the committer of a merge made on github.com


def masked(value: str) -> str:
    """How a private value is named in a failure message: its first three characters and its length, never the value."""
    return f"{value[:3]}... ({len(value)} characters)" if len(value) > 3 else f"({len(value)} characters)"


def address_problems(rows: list[tuple[str, str, str]]) -> list[str]:
    """``rows`` are (what, who, address). The ones whose address is neither a GitHub no-reply address nor the web merge's own,
    each named by what it belongs to and a masked address."""
    problems = []
    for what, who, address in rows:
        low = address.strip().lower()
        if not (low.endswith(NOREPLY_SUFFIX) and len(low) > len(NOREPLY_SUFFIX)) and low != WEB_MERGE_ADDRESS:
            problems.append(f"{what}: {who} address {masked(address)}")
    return problems


def history_addresses(repo: Path) -> list[tuple[str, str, str]]:
    """Every author and committer address of every commit on every ref, and every annotated tag's tagger."""
    rows = []
    log = git_out(repo, "log", "--all", "--no-mailmap", "--format=%h%x09%ae%x09%ce").decode("utf-8", errors="replace")
    for line in log.splitlines():
        short, author, committer = line.split("\t")
        rows += [(f"commit {short}", "author", author), (f"commit {short}", "committer", committer)]
    tags = git_out(repo, "for-each-ref", "--format=%(refname)%09%(taggeremail)", "refs/tags").decode("utf-8", errors="replace")
    for line in tags.splitlines():
        ref, _, tagger = line.partition("\t")
        if tagger:
            rows.append((ref, "tagger", tagger.strip("<>")))
    return rows


def test_history_has_only_noreply_addresses():
    rows = history_addresses(ROOT)
    commits = int(git_out(ROOT, "rev-list", "--all", "--count").decode().strip())
    assert commits > 0 and len([row for row in rows if row[1] == "author"]) == commits  # every commit was read
    assert address_problems(rows) == []


def test_the_address_check_fires_on_a_real_address_and_lets_the_noreply_ones_pass():
    good = [("commit a", "author", "12345+MU-name@users.noreply.github.com"), ("commit a", "committer", "noreply@github.com"),
            ("commit b", "author", "MU-name@Users.NoReply.GitHub.com")]
    assert address_problems(good) == []
    bad = address_problems([*good, ("commit c", "author", "mu-person@example.invalid"),
                            ("commit d", "committer", "mu@users.noreply.github.com.example.invalid"),
                            ("commit e", "author", "@users.noreply.github.com"), ("commit f", "author", "")])
    assert [line.split(":")[0] for line in bad] == ["commit c", "commit d", "commit e", "commit f"]
    assert "mu-person@example.invalid" not in bad[0] and "mu-..." in bad[0]  # masked: three characters and a length


def test_the_address_check_reads_a_throwaway_history(tmp_path, git_env):
    """The reader finds a committer address that is not a no-reply one, on a branch that is not checked out."""
    repo = new_repo(tmp_path, git_env)
    clean = git_env | {"GIT_AUTHOR_EMAIL": "1+MU@users.noreply.github.com", "GIT_COMMITTER_EMAIL": "noreply@github.com"}
    commit(repo, clean, {"a.txt": "one\n"}, "MU: one")
    assert address_problems(history_addresses(repo)) == []
    git_out(repo, "checkout", "-q", "-b", "side", env=clean)
    commit(repo, clean | {"GIT_COMMITTER_EMAIL": "mu-person@example.invalid"}, {"b.txt": "two\n"}, "MU: two")
    git_out(repo, "checkout", "-q", "main", env=clean)
    problems = address_problems(history_addresses(repo))
    assert len(problems) == 1 and "committer" in problems[0]


# ---- 2. the secret scan reads every ref ---------------------------------------------------------------------------------

needs_gitleaks = pytest.mark.skipif(
    shutil.which("gitleaks") is None,
    reason="gitleaks is not on PATH here; CI's scan job runs the full-history scan, and scripts/check.py runs it on the laptop")


def gitleaks_all_refs(repo: Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(["gitleaks", "git", str(repo), "--no-banner", "--no-color", "--redact", "--log-opts=--all", *extra],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
                          timeout=600)


@needs_gitleaks
def test_full_history_secret_scan_is_clean():
    done = gitleaks_all_refs(ROOT)
    output = done.stdout + done.stderr
    assert done.returncode == 0, output[-3000:]
    assert "no leaks found" in output and re.search(r"(?<![0-9])[1-9][0-9]* commits scanned", output), output[-3000:]  # it did read commits


@needs_gitleaks
def test_the_full_history_scan_sees_a_secret_on_another_branch(tmp_path, git_env):
    """A token made up now (never a literal in the repository) committed on a branch that is not checked out: the scan with
    ``--log-opts=--all`` finds it, and finds nothing wrong with the same repository once the branch holds no token."""
    token = "ghp_" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(36))
    repo = new_repo(tmp_path, git_env)
    commit(repo, git_env, {"a.txt": "nothing private\n"}, "MU: first")
    git_out(repo, "checkout", "-q", "-b", "side", env=git_env)
    commit(repo, git_env, {"settings.env": f"GITHUB_TOKEN={token}\n"}, "MU: a token on a side branch")
    git_out(repo, "checkout", "-q", "main", env=git_env)
    found = gitleaks_all_refs(repo)
    assert found.returncode == 1 and "leaks found" in found.stdout + found.stderr
    assert token not in found.stdout + found.stderr  # --redact
    clean = new_repo(tmp_path, git_env, "clean")
    commit(clean, git_env, {"a.txt": "nothing private\n"}, "MU: first")
    assert gitleaks_all_refs(clean).returncode == 0


# ---- 3. no private marker anywhere in the history ------------------------------------------------------------------------

def fenced_lines(path: Path, block: str) -> list[str]:
    """The lines inside every fenced block of a Markdown file marked ``block``, without blank lines and ``#`` lines."""
    found: list[str] = []
    inside = False
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        stripped = line.strip()
        if not inside:
            inside = stripped.lower() == f"```{block}"
        elif stripped.startswith("```"):
            inside = False
        elif stripped and not stripped.startswith("#"):
            found.append(stripped)
    if inside:
        raise ValueError(f"the {block} block in the list is never closed")
    return found


def read_markers(path: Path) -> list[str]:
    """The markers in a Markdown file: the lines inside its fenced block marked ``markers``. A list that holds none is refused
    (a check with nothing to look for would pass for anything)."""
    markers = fenced_lines(path, "markers")
    if not markers:
        raise ValueError("the private marker list holds no markers (a fenced block marked 'markers' with one per line)")
    return markers


def read_accepted(path: Path) -> list[tuple[str, str]]:
    """The (blob id, marker) pairs in the file's optional block marked ``accepted`` (old blobs the maintainer chose to publish as
    they are, for that marker only): one line each, ``<40 hex characters> <the marker as the markers block writes it>``, the id
    in either case; anything else is refused. No block is no accepted blob."""
    accepted = []
    for line in fenced_lines(path, "accepted"):
        found = re.fullmatch(r"([0-9a-fA-F]{40})\s+(\S.*)", line)
        if not found:
            raise ValueError(f"an accepted line is not '<40 hex characters> <marker>' ({masked(line)})")
        accepted.append((found.group(1).lower(), found.group(2).strip()))
    return accepted


def fold(text: str) -> str:
    """Plain text compared without case, and with a Windows path written however it is stored: doubled backslashes (JSON,
    Python strings) read as single ones, and backslashes as forward slashes."""
    return text.casefold().replace("\\\\", "\\").replace("\\", "/")


@dataclass
class Scan:
    hits: list[str] = field(default_factory=list)
    commits: int = 0
    objects: int = 0
    names: int = 0
    binary: int = 0  # blobs with a NUL byte that are not UTF-16LE text: searched as raw bytes only

    def summary(self) -> str:
        return (f"{self.commits} commits, {self.objects} objects and {self.names} file names read; {self.binary} binary "
                f"blob{'' if self.binary == 1 else 's'} (a NUL byte, not UTF-16LE text) searched as bytes only, so compressed "
                f"content inside them (PNG chunks, PDF streams, zip files) was not looked into")


def is_utf16le_text(body: bytes) -> bool:
    """Text saved as UTF-16LE (with or without a byte-order mark): it decodes, and nearly every character is printable."""
    try:
        text = body[:len(body) // 2 * 2].decode("utf-16-le")
    except UnicodeDecodeError:
        return False
    return bool(text) and sum(char.isprintable() or char in "\r\n\t" for char in text) >= 0.9 * len(text)


def search_history(repo: Path, markers: list[str], accepted: list[tuple[str, str]] | tuple[tuple[str, str], ...] = ()) -> Scan:
    """Every marker, as plain text without case, in: every blob (as UTF-8, and as UTF-16LE with or without a byte-order mark),
    commit (author, committer, message) and tag object reachable from any ref; every file name that ever existed; every ref
    name; every tracked file name. A hit names where it is (a commit or a path, its private value masked) and which marker
    (first three characters and length). Compressed content is not looked into: the scan counts the binary blobs.

    ``accepted`` are (blob id, marker) pairs: that blob's *content* is not searched for that marker only, for old blobs the
    maintainer chose to publish as they are. Any other marker in the blob is still reported, and so are the blob's file name
    and every commit's metadata. An accepted id that is not a blob reachable from some ref is a stale entry and is reported as
    a hit, so it can never hide anything; an id that is not 40 hex, or a marker that is not in the list, is refused."""
    if not markers:
        raise ValueError("no markers to search for")
    wanted = [(marker, fold(marker)) for marker in markers]
    skip: dict[str, set[str]] = {}
    for blob_id, marker in accepted:
        if not re.fullmatch(r"[0-9a-f]{40}", blob_id):
            raise ValueError(f"an accepted blob id is not 40 hex characters ({masked(blob_id)})")
        if fold(marker) not in {folded for _, folded in wanted}:
            raise ValueError(f"an accepted line names a marker that is not in the list ({masked(marker)})")
        skip.setdefault(blob_id, set()).add(fold(marker))
    skipped: set[str] = set()

    def hide(text: str) -> str:
        for marker, _ in wanted:
            text = re.sub(re.escape(marker), lambda found: masked(found.group(0)), text, flags=re.IGNORECASE)
        return text

    scan = Scan()
    seen: set[tuple[str, str, str]] = set()

    def hit(kind: str, where: str, marker: str, text: str) -> None:
        key = (kind, where, marker)
        if key not in seen:
            seen.add(key)
            scan.hits.append(f"{kind} {text}: marker {masked(marker)}")

    def search_name(kind: str, name: str) -> None:
        for marker, folded in wanted:
            if folded in fold(name):
                hit(kind, name, marker, hide(name))

    listed = git_out(repo, "rev-list", "--all", "--objects").decode("utf-8", errors="replace").splitlines()
    paths: dict[str, str] = {}
    for line in listed:
        sha, _, path = line.partition(" ")
        paths.setdefault(sha, path)
        if path:
            scan.names += 1
            search_name("file name", path)
    refs = git_out(repo, "for-each-ref", "--format=%(refname)").decode("utf-8", errors="replace").splitlines()
    for ref in refs:
        search_name("ref name", ref)
    for name in git_out(repo, "ls-files", "-z").decode("utf-8", errors="replace").split("\0"):
        if name:
            search_name("file name", name)  # (the same kind: a name found both ways is one hit)

    def where_blob(sha: str) -> str:
        commits = git_out(repo, "log", "--all", "--format=%h", "-3", f"--find-object={sha}").decode().split()
        return f"in {hide(paths.get(sha) or sha[:7])} (commits {', '.join(commits) or 'none found'})"

    command = ["git", "-C", str(repo), "cat-file", "--batch"]
    with subprocess.Popen(command, env=clean_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process:
        ids = [line.partition(" ")[0] for line in listed]

        def feed() -> None:
            try:
                process.stdin.write(("\n".join(ids) + "\n").encode("ascii"))
            finally:
                process.stdin.close()

        writer = threading.Thread(target=feed, daemon=True)
        writer.start()
        while header := process.stdout.readline():
            parts = header.split()
            if len(parts) != 3:
                raise RuntimeError(f"git could not read an object ({header[:60]!r}): the history is incomplete here")
            sha, kind, size = parts[0].decode("ascii"), parts[1].decode("ascii"), int(parts[2])
            body = process.stdout.read(size)
            process.stdout.read(1)  # the newline git writes after each object
            scan.objects += 1
            if kind == "commit":
                scan.commits += 1
            if kind == "tree":
                continue  # its names were searched with the paths above
            if kind == "blob":
                if sha in skip:
                    skipped.add(sha)
                if b"\0" in body and not is_utf16le_text(body):
                    scan.binary += 1
            readings = [body.decode("utf-8", errors="replace"), body[:len(body) // 2 * 2].decode("utf-16-le", errors="replace")]
            if body[:2] == b"\xfe\xff":
                readings.append(body[:len(body) // 2 * 2].decode("utf-16-be", errors="replace"))
            folded_text = "\n".join(fold(text) for text in readings)
            for marker, folded in wanted:
                if kind == "blob" and folded in skip.get(sha, ()):
                    continue  # accepted for this marker (its file name was searched above)
                if folded in folded_text:
                    where = where_blob(sha) if kind == "blob" else f"{sha[:7]} (an author, committer, tagger or message)"
                    hit(kind, sha, marker, where)
        writer.join(timeout=60)
    for blob_id in sorted(skip.keys() - skipped):
        scan.hits.append(f"accepted id {blob_id[:7]}... is not a blob reachable from any ref (a stale entry hides nothing)")
    return scan


def marker_file(tmp_path: Path, *markers: str) -> Path:
    path = tmp_path / "markers.md"
    path.write_text("# A made-up list\n\nProse about the list, which is not a marker.\n\n```markers\n# comments and blanks are skipped\n\n"
                    + "\n".join(markers) + "\n```\n\n```text\nnot-a-marker-either\n```\n", encoding="utf-8")
    return path


def test_the_marker_list_is_read_from_its_fenced_block(tmp_path):
    path = marker_file(tmp_path, "MU-Marker-One", "  MU-Marker-Two  ", r"C:\Users\MU-Name")
    assert read_markers(path) == ["MU-Marker-One", "MU-Marker-Two", r"C:\Users\MU-Name"]
    (tmp_path / "bom.md").write_bytes(b"\xef\xbb\xbf```markers\nMU-After-A-Byte-Order-Mark\n```\n")
    assert read_markers(tmp_path / "bom.md") == ["MU-After-A-Byte-Order-Mark"]


@pytest.mark.parametrize("text", [
    "", "# only prose\n\nMU-Not-In-A-Block\n", "```markers\n```\n", "```markers\n# only a comment\n\n```\n",
    "```text\nMU-In-A-Different-Block\n```\n", "```markers\nMU-Never-Closed\n"])
def test_an_empty_or_unreadable_marker_list_is_refused(tmp_path, text):
    """An empty list must fail, not pass: nothing to look for would let any history through."""
    path = tmp_path / "list.md"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        read_markers(path)
    with pytest.raises(ValueError):
        search_history(ROOT, [])


def build_clean(repo, env):
    commit(repo, env, {"a.txt": "nothing private\n", "docs/b.md": "nor here\n"}, "MU: first")
    commit(repo, env, {"a.txt": "still nothing\n"}, "MU: second")


def build_blob_deleted_again(repo, env):
    commit(repo, env, {"a.txt": "see MU-Marker-One here\n"}, "MU: one")
    commit(repo, env, {"a.txt": None}, "MU: it is gone from today's files")


def build_blob_on_another_branch_any_case(repo, env):
    commit(repo, env, {"a.txt": "nothing private\n"}, "MU: first")
    git_out(repo, "checkout", "-q", "-b", "side", env=env)
    commit(repo, env, {"b.txt": "spelt mu-MARKER-one in another case\n"}, "MU: side")
    git_out(repo, "checkout", "-q", "main", env=env)


def build_json_escaped_path(repo, env):
    commit(repo, env, {"a.json": '{"path": "C:\\\\Users\\\\MU-Name\\\\notes"}\n'}, "MU: a path as JSON writes it")


def build_commit_message(repo, env):
    commit(repo, env, {"a.txt": "x\n"}, "MU: a note for MU-Marker-One")


def build_author_name(repo, env):
    commit(repo, env, {"a.txt": "x\n"}, "MU: first", author="MU-Marker-One Someone")


def build_file_name(repo, env):
    commit(repo, env, {"notes-MU-Marker-One.txt": "x\n"}, "MU: first")


def build_deleted_file_name(repo, env):
    commit(repo, env, {"notes-MU-Marker-One.txt": "x\n"}, "MU: first")
    commit(repo, env, {"notes-MU-Marker-One.txt": None}, "MU: gone from today's files")


def build_branch_name(repo, env):
    commit(repo, env, {"a.txt": "x\n"}, "MU: first")
    git_out(repo, "branch", "MU-Marker-One", env=env)


def build_tag_message(repo, env):
    commit(repo, env, {"a.txt": "x\n"}, "MU: first")
    git_out(repo, "tag", "-a", "v0", "-m", "for MU-Marker-One", env=env)


def build_utf16_without_a_byte_order_mark(repo, env):
    commit(repo, env, {"a.txt": "see MU-Marker-One here\n".encode("utf-16-le")}, "MU: a text saved as UTF-16LE")


HIT_CASES = {"a blob deleted again": build_blob_deleted_again, "a blob on another branch, in another case":
             build_blob_on_another_branch_any_case, "a path written as JSON writes it": build_json_escaped_path,
             "a commit message": build_commit_message, "an author's name": build_author_name,
             "a file name": build_file_name, "a file name that is gone from today's files": build_deleted_file_name,
             "a branch name": build_branch_name, "a tag's message": build_tag_message,
             "a text in UTF-16LE with no byte-order mark": build_utf16_without_a_byte_order_mark}


@pytest.mark.parametrize("name", list(HIT_CASES))
def test_the_marker_search_finds_one_planted_marker_and_hides_its_value(tmp_path, git_env, name):
    markers = read_markers(marker_file(tmp_path, "MU-Marker-One", r"C:\Users\MU-Name"))
    repo = new_repo(tmp_path, git_env)
    HIT_CASES[name](repo, git_env)
    scan = search_history(repo, markers)
    assert len(scan.hits) == 1, scan.hits
    assert scan.commits == int(git_out(repo, "rev-list", "--all", "--count").decode()) > 0 and scan.objects >= scan.commits
    message = scan.hits[0]
    assert re.search(r"marker (MU-|C:\\)\.\.\. \((13|16) characters\)", message), message  # its first three characters, its length
    for private in ("MU-Marker-One", r"C:\Users\MU-Name", "MU-MARKER-ONE"):
        assert private.casefold() not in message.casefold()  # never the whole private value, wherever the hit was


def test_a_clean_history_passes_and_was_read(tmp_path, git_env):
    markers = read_markers(marker_file(tmp_path, "MU-Marker-One", r"C:\Users\MU-Name"))
    repo = new_repo(tmp_path, git_env)
    build_clean(repo, git_env)
    scan = search_history(repo, markers)
    assert scan.hits == []
    assert scan.commits == 2 and scan.objects >= 6 and scan.names >= 2  # two commits, their trees and files were looked at


def test_a_hit_names_its_commit_and_path_in_the_message(tmp_path, git_env):
    repo = new_repo(tmp_path, git_env)
    commit(repo, git_env, {"keep.txt": "fine\n"}, "MU: first")
    build_blob_deleted_again(repo, git_env)
    (hit,) = search_history(repo, ["MU-Marker-One"]).hits
    commits = git_out(repo, "log", "--all", "--format=%h", env=git_env).decode().split()
    assert "a.txt" in hit and any(short in hit for short in commits)


def blob_id(repo: Path, rev_path: str) -> str:
    return git_out(repo, "rev-parse", rev_path).decode().strip()


def accepted_file(tmp_path: Path, *lines: str) -> Path:
    path = tmp_path / "accepted.md"
    path.write_text("```markers\nMU-Marker-One\nMU-Other-Thing\n```\n\n```accepted\n# old blobs, accepted as they are\n\n"
                    + "\n".join(lines) + "\n```\n", encoding="utf-8")
    return path


TWO = ["MU-Marker-One", "MU-Other-Thing"]  # 13 and 14 characters: a hit's masked length says which marker it was


def test_the_accepted_lines_are_read_and_a_malformed_one_is_refused(tmp_path):
    """One line per blob and marker: ``<40 hex blob id> <the marker as the markers block writes it>``."""
    good = "a" * 40
    assert read_accepted(accepted_file(tmp_path, f"{good.upper()} MU-Marker-One", f"{'0123456789' * 4}   MU-Other-Thing  ")) == [
        (good, "MU-Marker-One"), ("0123456789" * 4, "MU-Other-Thing")]
    assert read_accepted(marker_file(tmp_path, "MU-Marker-One")) == []  # no block: no accepted blob
    for bad in (f"{'a' * 39} MU-Marker-One", f"{'a' * 41} MU-Marker-One", f"{'g' * 40} MU-Marker-One", "abc1234 MU-Marker-One",
                "a" * 40, "a" * 40 + "MU-Marker-One", f"{'a' * 40}   "):
        with pytest.raises(ValueError):
            read_accepted(accepted_file(tmp_path, bad))
    for bad_pair in (("a" * 39, "MU-Marker-One"), ("g" * 40, "MU-Marker-One"), ("a" * 40, ""), ("a" * 40, "MU-Not-In-The-List")):
        with pytest.raises(ValueError):
            search_history(ROOT, TWO, [bad_pair])


def test_an_accepted_blob_is_skipped_but_the_same_marker_in_another_blob_still_fails(tmp_path, git_env):
    repo = new_repo(tmp_path, git_env)
    commit(repo, git_env, {"old.txt": "an old line with MU-Marker-One\n"}, "MU: old")
    old = blob_id(repo, "HEAD:old.txt")
    commit(repo, git_env, {"old.txt": None}, "MU: gone from today's files")
    markers = ["MU-Marker-One"]
    assert len(search_history(repo, markers).hits) == 1  # found without the acceptance
    skipped = search_history(repo, markers, read_accepted(accepted_file(tmp_path, f"{old} mu-MARKER-one")))  # (any case)
    assert skipped.hits == [] and skipped.commits == 2  # skipped, and the history was still read
    # The same marker in another blob (other text, so another id) still fails, with the first one accepted.
    accepted = [(old, "MU-Marker-One")]
    commit(repo, git_env, {"new.txt": "a new line with MU-Marker-One\n"}, "MU: another")
    other = search_history(repo, markers, accepted)
    assert len(other.hits) == 1 and other.hits[0].startswith("blob in new.txt")
    # Only a blob's content is skipped: its file name, and every commit's metadata, are still searched.
    commit(repo, git_env, {"MU-Marker-One.txt": "a clean line\n"}, "MU: a marker in a name")
    named = blob_id(repo, "HEAD:MU-Marker-One.txt")
    assert any(hit.startswith("file name") for hit in search_history(repo, markers, [*accepted, (named, "MU-Marker-One")]).hits)
    commit(repo, git_env, {"b.txt": "x\n"}, "MU: a message with MU-Marker-One")
    metadata = search_history(repo, markers, [*accepted, (blob_id(repo, "HEAD:new.txt"), "MU-Marker-One")]).hits
    assert any(hit.startswith("commit") for hit in metadata) and not any(hit.startswith("blob") for hit in metadata)


def test_an_accepted_blob_that_also_holds_a_second_marker_still_produces_a_hit(tmp_path, git_env):
    """A blob is accepted for the markers named on its lines only: a marker added to the list later, or never named, that sits
    in the same blob is reported."""
    repo = new_repo(tmp_path, git_env)
    commit(repo, git_env, {"old.txt": "an old line with MU-Marker-One and, much later, mu-OTHER-thing\n"}, "MU: old")
    both = blob_id(repo, "HEAD:old.txt")
    assert len(search_history(repo, TWO).hits) == 2
    only_one = search_history(repo, TWO, [(both, "MU-Marker-One")]).hits
    assert len(only_one) == 1 and "(14 characters)" in only_one[0] and "(13 characters)" not in only_one[0]
    only_other = search_history(repo, TWO, [(both, "MU-Other-Thing")]).hits
    assert len(only_other) == 1 and "(13 characters)" in only_other[0]
    assert search_history(repo, TWO, [(both, "MU-Marker-One"), (both, "mu-other-thing")]).hits == []  # both named: skipped
    # The same through the file's own lines, as the maintainer writes them.
    path = accepted_file(tmp_path, f"{both} MU-Marker-One")
    assert len(search_history(repo, read_markers(path), read_accepted(path)).hits) == 1


def test_a_stale_accepted_id_fails(tmp_path, git_env):
    """An accepted id that is no blob reachable from a ref (never existed, a commit, a tree, or a blob only a deleted branch
    held) is a failure, so a stale entry cannot hide something later."""
    repo = new_repo(tmp_path, git_env)
    commit(repo, git_env, {"a.txt": "nothing private\n"}, "MU: first")
    real = blob_id(repo, "HEAD:a.txt")
    assert search_history(repo, TWO, [(real, "MU-Marker-One")]).hits == []  # a real, reachable blob: fine
    git_out(repo, "checkout", "-q", "-b", "gone", env=git_env)
    commit(repo, git_env, {"b.txt": "held only by a branch that is deleted\n"}, "MU: on a branch")
    only_there = blob_id(repo, "HEAD:b.txt")
    assert search_history(repo, TWO, [(only_there, "MU-Marker-One")]).hits == []  # reachable while the branch exists
    git_out(repo, "checkout", "-q", "main", env=git_env)
    git_out(repo, "branch", "-D", "gone", env=git_env)
    for stale in ("f" * 40, only_there, blob_id(repo, "HEAD"), blob_id(repo, "HEAD^{tree}")):
        hits = search_history(repo, TWO, [(stale, "MU-Marker-One")]).hits
        assert len(hits) == 1 and "not a blob reachable" in hits[0], (stale, hits)
        assert stale not in hits[0]  # only a short start of the id is shown


def test_text_in_utf16_without_a_byte_order_mark_is_searched_and_binary_blobs_are_counted(tmp_path, git_env):
    repo = new_repo(tmp_path, git_env)
    png_like = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + bytes(range(256)) + b"\x00\xff\x00\xfe"
    commit(repo, git_env, {"plain.txt": "plain text\n", "wide.txt": "wide text, nothing private\n".encode("utf-16-le"),
                           "image.png": png_like}, "MU: a text, a UTF-16 text and an image")
    clean = search_history(repo, TWO)
    assert clean.hits == [] and clean.binary == 1  # the image only: UTF-16 text is text, however its bytes read as UTF-8
    assert "1 binary blob" in clean.summary() and "bytes only" in clean.summary() and "commits" in clean.summary()
    commit(repo, git_env, {"wide.txt": "wide text with mu-MARKER-one in it\n".encode("utf-16-le")}, "MU: a marker, as UTF-16LE")
    (found,) = search_history(repo, TWO).hits
    assert found.startswith("blob in wide.txt") and "(13 characters)" in found
    assert search_history(repo, TWO).binary == 1


def test_a_clean_history_has_no_binary_blobs_and_says_so(tmp_path, git_env):
    repo = new_repo(tmp_path, git_env)
    build_clean(repo, git_env)
    scan = search_history(repo, TWO)
    assert scan.binary == 0 and "0 binary blobs" in scan.summary()


# ---- the pull-request heads GitHub will show -----------------------------------------------------------------------------------

def remote_pull_numbers(repo: Path) -> dict[int, str]:
    """Every pull-request head origin shows, ours and a stranger's: number -> id (git's own list, independent of GitHub's API)."""
    listing = git_out(repo, "ls-remote", "origin", "refs/pull/*/head").decode("utf-8", errors="replace")
    heads = {}
    for line in listing.splitlines():
        sha, _, ref = line.partition("\t")
        found = re.fullmatch(r"refs/pull/([0-9]+)/head", ref.strip())
        if sha and found:
            heads[int(found.group(1))] = sha
    return heads


def remote_pull_heads(repo: Path, own: "set[int] | list[int]") -> dict[str, str]:
    """The pull-request heads on origin of this repository's own branches (``own``: their numbers), by the local name the check
    fetches them under (``refs/remotes/pull/<number>/head``). A stranger's pull request is on origin too, and is never fetched."""
    return {f"refs/remotes/pull/{number}/head": sha for number, sha in remote_pull_numbers(repo).items() if number in set(own)}


def listed_numbers(listing: str) -> set[int]:
    """Every pull-request number in GitHub's listing (the pages one after the other), whoever opened it."""
    decoder, at, numbers = json.JSONDecoder(), 0, set()
    listing = listing.strip()
    while at < len(listing):
        page, at = decoder.raw_decode(listing, at)
        numbers |= {item["number"] for item in page}
        while at < len(listing) and listing[at].isspace():
            at += 1
    return numbers


def unlisted_remote_heads(remote: dict[int, str], listing: str) -> list[str]:
    """The pull-request numbers origin shows that GitHub's listing does not name at all: the listing is empty or cut short, so the
    own-branch list taken from it cannot be trusted (a fork's pull request is in the listing, so it never counts). Numbers alone are
    compared."""
    listed = listed_numbers(listing)
    return [f"pull request {number} is on origin but not in the listing" for number in sorted(remote.keys() - listed)]


def own_listing(own: list[int], forks: tuple[int, ...] | list[int] = (), gone: tuple[int, ...] | list[int] = ()) -> str:
    """GitHub's pull-request listing, made up: ``own`` opened from this repository's branches, ``forks`` from a fork, ``gone``
    from a repository that no longer exists (only the keys the check reads)."""
    base = {"full_name": "MU-owner/MU-repo"}
    pulls = ([{"number": n, "head": {"repo": dict(base)}, "base": {"repo": base}} for n in own]
             + [{"number": n, "head": {"repo": {"full_name": "MU-stranger/MU-repo"}}, "base": {"repo": base}} for n in forks]
             + [{"number": n, "head": {"repo": None}, "base": {"repo": base}} for n in gone])
    return json.dumps(pulls)


def origin_with_pull_heads(tmp_path: Path, env: dict[str, str], marked: dict[int, str]) -> tuple[Path, Path]:
    """A bare origin whose refs/pull/<n>/head hold, for each number, a commit adding a file with the given line (made up), and a
    clone of it that holds none of them. Returns (origin, clone)."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], env=env, check=True, capture_output=True)
    work = new_repo(tmp_path, env, "work")
    commit(work, env, {"a.txt": "one\n"}, "MU: one")
    git_out(work, "remote", "add", "origin", str(origin), env=env)
    git_out(work, "push", "-q", "origin", "main", env=env)
    for number, line in marked.items():
        git_out(work, "checkout", "-q", "-B", f"proposal-{number}", "main", env=env)
        commit(work, env, {f"pull-{number}.txt": line + "\n"}, f"MU: pull request {number}")
        git_out(origin, "fetch", "-q", str(work), f"proposal-{number}:refs/pull/{number}/head", env=env)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], env=env, check=True, capture_output=True)
    return origin, clone


def local_pull_heads(repo: Path) -> dict[str, str]:
    listing = git_out(repo, "for-each-ref", "--format=%(objectname) %(refname)", "refs/remotes/pull/").decode()
    return {ref: sha for sha, _, ref in (line.partition(" ") for line in listing.splitlines())}


def pull_head_problems(remote: dict[str, str], local: dict[str, str]) -> list[str]:
    """How the local copy of the pull-request heads differs from origin's: count, a missing one, an extra one, another id."""
    problems = []
    if len(remote) != len(local):
        problems.append(f"origin has {len(remote)} pull-request heads, this clone has {len(local)}")
    for ref in sorted(remote.keys() - local.keys()):
        problems.append(f"{ref} is not fetched")
    for ref in sorted(local.keys() - remote.keys()):
        problems.append(f"{ref} is no longer on origin")
    for ref in sorted(remote.keys() & local.keys()):
        if remote[ref] != local[ref]:
            problems.append(f"{ref} is at {local[ref][:7]} here and {remote[ref][:7]} on origin")
    return problems


def test_the_pull_head_comparison_fires_on_each_difference():
    same = {"refs/remotes/pull/1": "a" * 40, "refs/remotes/pull/2": "b" * 40}
    assert pull_head_problems(same, dict(same)) == [] and pull_head_problems({}, {}) == []
    assert pull_head_problems(same, {"refs/remotes/pull/1": "a" * 40}) == [
        "origin has 2 pull-request heads, this clone has 1", "refs/remotes/pull/2 is not fetched"]
    assert any("no longer on origin" in line for line in pull_head_problems({}, same))
    assert pull_head_problems(same, same | {"refs/remotes/pull/2": "c" * 40}) == [
        "refs/remotes/pull/2 is at ccccccc here and bbbbbbb on origin"]
    assert pull_head_problems(same, {"refs/remotes/pull/1": "a" * 40, "refs/remotes/pull/3": "b" * 40}) != []  # same count, other numbers


def test_the_checks_fetch_of_the_pull_heads_makes_the_clone_match_origin(tmp_path, git_env):
    """On a local origin (no network): before the fetch the clone lacks the pull heads, and after the check's own fetch
    command it matches origin's, so the search reads them; a head that appears or moves later is a difference again."""
    own, fork, gone = [1, 3], [2], [4]  # pull requests opened from this repository's branches, from a fork, from a deleted fork
    origin, clone = origin_with_pull_heads(tmp_path, git_env, {n: f"MU: head {n}" for n in (1, 2, 3, 4)})
    script = check_script()
    listing = own_listing(own, fork, gone)
    everything = remote_pull_heads(clone, [1, 2, 3, 4])
    assert len(everything) == 4 and len(remote_pull_heads(clone, own)) == 2 and local_pull_heads(clone) == {}
    assert pull_head_problems(remote_pull_heads(clone, own), local_pull_heads(clone)) != []  # a clone without them fails
    assert script.fetch_own_pull_heads(clone, listing=lambda: listing) == 0
    assert sorted(local_pull_heads(clone)) == ["refs/remotes/pull/1/head", "refs/remotes/pull/3/head"]  # the stranger's two are not here
    assert pull_head_problems(remote_pull_heads(clone, own), local_pull_heads(clone)) == []
    assert pull_head_problems(everything, local_pull_heads(clone)) != []  # compared with every head, the clone would "miss" two
    assert search_history(clone, ["MU-Marker-One"]).commits == 3  # main and the two own-branch heads
    second = git_out(origin, "rev-parse", "refs/pull/2/head", env=git_env).decode().strip()
    git_out(origin, "update-ref", "refs/pull/5/head", second, env=git_env)  # a new own-branch pull request appears
    assert pull_head_problems(remote_pull_heads(clone, [1, 3, 5]), local_pull_heads(clone)) != []
    git_out(origin, "update-ref", "-d", "refs/pull/5/head", env=git_env)
    git_out(origin, "update-ref", "refs/pull/1/head", second, env=git_env)  # an own-branch head moves
    assert pull_head_problems(remote_pull_heads(clone, own), local_pull_heads(clone)) != []
    assert script.fetch_own_pull_heads(clone, listing=lambda: listing) == 0  # fetched again: it matches again
    assert pull_head_problems(remote_pull_heads(clone, own), local_pull_heads(clone)) == []
    # With no own-branch pull request there is nothing to fetch, and that is not a failure.
    assert script.fetch_own_pull_heads(clone, listing=lambda: own_listing([], fork, gone)) == 0
    assert local_pull_heads(clone) == {}


def test_the_search_reads_a_fetched_own_branch_head_that_no_branch_holds_but_never_a_strangers(tmp_path, git_env, capsys):
    """A marker only in an own-branch pull request's head (no branch holds it) is found once it is fetched; a marker only in a
    fork's pull request is never fetched, and one left in the clone by an older fetch of every head is removed first."""
    origin, clone = origin_with_pull_heads(tmp_path, git_env, {7: "a line with MU-Marker-One", 8: "a line with MU-Other-Thing"})
    script = check_script()
    assert search_history(clone, TWO).hits == []  # nothing fetched: nothing read
    # What the old fetch of every pull-request head left behind: the stranger's head (8) is in the clone as a ref.
    git_out(clone, "fetch", "-q", "--no-tags", "origin", "+refs/pull/8/head:refs/remotes/pull/8", env=git_env)
    (stale,) = search_history(clone, TWO).hits
    assert stale.startswith("blob in pull-8.txt") and "(14 characters)" in stale  # the control: that head would have been read
    listing = own_listing([7], forks=[8])
    assert script.fetch_own_pull_heads(clone, listing=lambda: listing) == 0
    assert sorted(local_pull_heads(clone)) == ["refs/remotes/pull/7/head"]
    (found,) = search_history(clone, TWO).hits
    assert found.startswith("blob in pull-7.txt") and "(13 characters)" in found  # the own head is read, the stranger's is not
    assert not any("pull-8" in hit for hit in search_history(clone, TWO).hits)
    # A later fork's pull request, even one numbered after the own one, is not fetched either.
    git_out(origin, "update-ref", "refs/pull/9/head", git_out(origin, "rev-parse", "refs/pull/8/head", env=git_env).decode().strip(),
            env=git_env)
    assert script.fetch_own_pull_heads(clone, listing=lambda: own_listing([7], forks=[8, 9])) == 0
    assert sorted(local_pull_heads(clone)) == ["refs/remotes/pull/7/head"]
    # A listing that cannot be read is a failure with its reason, and fetches and removes nothing.
    def broken() -> str:
        raise script.PullListingError("MU: the listing could not be read")

    capsys.readouterr()
    assert script.fetch_own_pull_heads(clone, listing=broken) == 1
    assert "MU: the listing could not be read" in capsys.readouterr().out
    assert sorted(local_pull_heads(clone)) == ["refs/remotes/pull/7/head"]
    assert script.fetch_own_pull_heads(clone, listing=lambda: "not json") == 1  # an unreadable answer is not "none"


def test_the_heads_are_kept_where_a_pull_request_runs_merge_ref_cannot_clash_and_an_old_clone_moves_over(tmp_path, git_env):
    """On a pull request's own CI run, the checkout holds refs/remotes/pull/<n>/merge for that pull request, and git refuses to
    create a ref named refs/remotes/pull/<n> next to it. The heads live at refs/remotes/pull/<n>/head, so the fetch works with the
    merge ref there (the CI step does not remove it), and the laptop's step moves a clone that still holds the old plain
    refs/remotes/pull/<n> files (what the old fetch of every head left) over to the new names, removing the old ones first."""
    origin, clone = origin_with_pull_heads(tmp_path, git_env, {1: "MU: head 1", 2: "MU: head 2", 7: "MU: head 7", 8: "MU: head 8"})
    script = check_script()
    seven = git_out(origin, "rev-parse", "refs/pull/7/head", env=git_env).decode().strip()
    git_out(clone, "update-ref", "refs/remotes/pull/7/merge", seven, env=git_env)  # what the checkout of a pull request run holds
    # CI's way: the fetch command alone, the merge ref left where it is. (The old mapping to refs/remotes/pull/7 fails here.)
    ci_way = subprocess.run(["git", "-C", str(clone), "fetch", "--quiet", "--no-tags", "origin", *script.pull_head_refspecs([7])],
                            env=git_env, capture_output=True, text=True)
    assert ci_way.returncode == 0, ci_way.stderr
    old_way = subprocess.run(["git", "-C", str(clone), "fetch", "--quiet", "--no-tags", "origin", "+refs/pull/7/head:refs/remotes/pull/7"],
                             env=git_env, capture_output=True, text=True)
    assert old_way.returncode != 0 and "could not be updated" in old_way.stderr  # the control: the old name cannot be created here
    # The laptop's way, in a clone like this laptop's: plain refs/remotes/pull/1 and /2 from the old fetch of every head, the merge ref.
    git_out(clone, "fetch", "-q", "--no-tags", "origin", "+refs/pull/1/head:refs/remotes/pull/1", "+refs/pull/2/head:refs/remotes/pull/2",
            env=git_env)
    assert {"refs/remotes/pull/1", "refs/remotes/pull/2", "refs/remotes/pull/7/head", "refs/remotes/pull/7/merge"} <= set(
        local_pull_heads(clone))
    assert script.fetch_own_pull_heads(clone, listing=lambda: own_listing([1, 7], forks=[2, 8])) == 0
    assert sorted(local_pull_heads(clone)) == ["refs/remotes/pull/1/head", "refs/remotes/pull/7/head"]  # old ones and the merge ref gone
    assert pull_head_problems(remote_pull_heads(clone, [1, 7]), local_pull_heads(clone)) == []
    assert script.fetch_own_pull_heads(clone, listing=lambda: own_listing([1, 7], forks=[2, 8])) == 0  # and again: nothing to move


def test_a_fetch_that_fails_makes_the_step_fail(tmp_path, git_env):
    """An own-branch head that origin does not have (a listing ahead of the refs) is a failed fetch, never a pass."""
    origin, clone = origin_with_pull_heads(tmp_path, git_env, {1: "MU: head 1"})
    assert check_script().fetch_own_pull_heads(clone, listing=lambda: own_listing([1, 6])) != 0


def test_the_step_saves_the_listing_it_used_for_the_marker_test_and_a_failed_step_leaves_none(tmp_path, git_env):
    """The marker test never calls gh: every test runs with the person's own settings folder (APPDATA) hidden, and gh keeps its
    sign-in there, so inside a test gh answers as signed out. The step before the test (run outside the tests) saves the listing it
    used inside the clone's git folder, never a file of the project, and the test reads that copy. A step that fails removes an
    older copy first, so the test never reads a stale listing."""
    origin, clone = origin_with_pull_heads(tmp_path, git_env, {1: "MU: head 1", 2: "MU: head 2"})
    script = check_script()
    with pytest.raises(script.PullListingError, match=r"scripts\\check\.py"):
        script.read_saved_pull_listing(clone)  # nothing saved yet: the reason names the command that saves it
    listing = own_listing([1], forks=[2])
    assert script.fetch_own_pull_heads(clone, listing=lambda: listing) == 0
    assert script.read_saved_pull_listing(clone) == listing
    assert script.saved_pull_listing_path(clone).parent == Path(git_out(clone, "rev-parse", "--absolute-git-dir").decode().strip())
    assert git_out(clone, "status", "--porcelain", "--ignored") == b""  # inside the git folder: not a file of the project

    def broken() -> str:
        raise script.PullListingError("MU: the listing could not be read")

    assert script.fetch_own_pull_heads(clone, listing=broken) == 1
    with pytest.raises(script.PullListingError):
        script.read_saved_pull_listing(clone)  # the failed listing left no copy behind
    assert script.fetch_own_pull_heads(clone, listing=lambda: listing) == 0
    assert script.fetch_own_pull_heads(clone, listing=lambda: own_listing([1, 6])) != 0  # a failed fetch leaves none either
    with pytest.raises(script.PullListingError):
        script.read_saved_pull_listing(clone)


def test_the_marker_test_reads_the_saved_listing_and_never_calls_gh():
    source = inspect.getsource(test_history_holds_no_private_marker)
    assert "read_saved_pull_listing(ROOT)" in source and "list_pull_requests" not in source


def test_the_workflow_fetches_only_the_own_branch_heads_before_gitleaks_reads_every_ref():
    """The scan job lists the pull requests with the job's read-only token (as ``GH_TOKEN``, to this one step), keeps the ones
    from this repository's own branches with the same script as the laptop's check, and fetches exactly those heads."""
    text = WORKFLOW.read_text(encoding="utf-8")
    workflow = yaml.safe_load(text)
    scan = workflow["jobs"]["scan"]
    steps = scan["steps"]
    fetches = [index for index, step in enumerate(steps) if "git fetch" in step.get("run", "")]
    scans = [index for index, step in enumerate(steps) if "gitleaks git" in step.get("run", "")]
    assert len(fetches) == 1 and len(scans) == 1 and fetches[0] < scans[0]
    fetch = steps[fetches[0]]
    run = fetch["run"]
    assert "refs/pull/*" not in run and "refs/pull/*" not in text  # never every head, in the command or in a comment about it
    assert "--own-pull-refspecs" in run and "scripts/check.py" in run  # the one rule, shared with the laptop's check
    assert "pulls?state=all&per_page=100" in run and "--paginate" in run  # every state, every page
    assert "${{" not in run  # the token reaches the commands as environment, not inside the script text
    assert fetch["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert text.count("github.token") == 1  # no other step or job holds it
    # Read-only still: the workflow's contents read, and the read scope for pull requests that listing them needs (on a private
    # repository the contents scope alone is refused); nothing writes.
    assert workflow["permissions"] == {"contents": "read"}
    assert scan["permissions"] == {"contents": "read", "pull-requests": "read"}
    assert steps[0]["uses"].startswith("actions/checkout@") and steps[0]["with"]["persist-credentials"] is False
    assert "extraheader" in run and "GIT_CONFIG_VALUE_0" in run  # given to the fetch command, never `git config`
    assert "git config" not in run and "--global" not in run
    assert "::add-mask::" in run
    # No fetch without a listing: a failed listing stops the step (bash -e), and the listing goes through a file, not a pipe that
    # would hide its exit code; no number means no fetch (git fetch with no refspec would fetch something else).
    assert not re.search(r"gh api[^\n]*\|", run) and not re.search(r"\|[^\n]*scripts/check\.py", run)
    assert re.search(r'\[\s*"\$\{#refspecs\[@\]\}"\s+-gt\s+0\s*\]', run)
    assert fetch.get("shell") in (None, "bash")


def bash_of_the_runner() -> str:
    """The bash a Linux runner's ``run:`` step uses (``bash -e``): Git's own on Windows, never the WSL launcher in System32."""
    if sys.platform == "win32":
        git = shutil.which("git")
        homes = [parent for parent in Path(git).resolve().parents if (parent / "usr" / "bin" / "bash.exe").is_file()] if git else []
        assert homes, "Git for Windows' bash was not found next to git"
        return str(homes[0] / "usr" / "bin" / "bash.exe")
    found = shutil.which("bash")
    if found is None:
        pytest.skip("no bash on this machine")
    return found


def run_the_fetch_step(tmp_path: Path, listing: str | None, fail: bool = False) -> tuple[subprocess.CompletedProcess, list[str], str]:
    """The scan job's fetch step, as written in ci.yml, run by bash -e with a made-up token, a pretend ``gh`` that prints the
    given listing (or fails) and a pretend ``git`` that writes down what it was asked; nothing reaches the network.
    Returns (the run, the lines the pretend git wrote, the token)."""
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["scan"]["steps"]
    (step,) = [step for step in steps if "--own-pull-refspecs" in step.get("run", "")]
    shell_bin = tmp_path / "fake-bin"
    shell_bin.mkdir(parents=True)
    log = tmp_path / "git-asked.txt"
    scripts = {
        "gh": 'if [ -n "$FAKE_FAIL" ]; then echo "MU-gh: could not reach the server" >&2; exit 1; fi\ncat "$FAKE_LISTING"\n',
        "git": 'printf "%s\\n" "$@" >> "$FAKE_LOG"\n[ -n "$GIT_CONFIG_VALUE_0" ] && echo header-given >> "$FAKE_LOG"\nexit 0\n',
        "python3": f'exec "{Path(sys.executable).as_posix()}" "$@"\n',
    }
    for name, body in scripts.items():
        (shell_bin / name).write_bytes(("#!/bin/sh\n" + body).encode("utf-8"))
    (tmp_path / "listing.json").write_text(listing or "", encoding="utf-8")
    (tmp_path / "step.sh").write_bytes(step["run"].encode("utf-8"))
    token = "MU-" + secrets.token_hex(8)
    bash = bash_of_the_runner()
    env = {"PATH": os.pathsep.join([str(shell_bin), str(Path(bash).parent)]), "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
           "GH_TOKEN": token, "GITHUB_REPOSITORY": "MU-owner/MU-repo", "RUNNER_TEMP": str(tmp_path),
           "FAKE_LISTING": str(tmp_path / "listing.json"), "FAKE_LOG": str(log)}
    if fail:
        env["FAKE_FAIL"] = "1"
    done = subprocess.run([bash, "-e", str(tmp_path / "step.sh")], cwd=ROOT, env=env, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=120)
    return done, (log.read_text(encoding="utf-8").split("\n") if log.exists() else []), token


def test_the_workflow_step_fetches_exactly_the_own_branch_heads_and_nothing_when_there_are_none_or_the_listing_fails(tmp_path):
    done, asked, token = run_the_fetch_step(tmp_path / "a", own_listing([2, 9], forks=[3], gone=[5]))
    assert done.returncode == 0, done.stdout + done.stderr
    assert [line for line in asked if line] == ["fetch", "--no-tags", "origin", "+refs/pull/2/head:refs/remotes/pull/2/head",
                                                 "+refs/pull/9/head:refs/remotes/pull/9/head", "header-given"]
    assert "::add-mask::" in done.stdout and token not in done.stdout + done.stderr  # the header is masked; the token is never printed
    none, asked, _ = run_the_fetch_step(tmp_path / "b", own_listing([], forks=[3], gone=[5]))
    assert none.returncode == 0 and asked == [] and "nothing to fetch" in none.stdout  # a clean answer of "none": no fetch, no failure
    for name, bad in {"gh fails": dict(listing="[]", fail=True), "garbage": dict(listing="not json"),
                      "an empty answer": dict(listing="")}.items():
        failed, asked, _ = run_the_fetch_step(tmp_path / name.replace(" ", "-"), **bad)
        assert failed.returncode != 0 and asked == [], name  # the step fails, and no fetch ran


def test_a_listing_that_misses_what_origin_shows_is_caught_but_a_forks_pull_request_is_not():
    """The own-branch list comes from GitHub's listing, so a listing of another repository (``gh`` resolving a different remote) or one
    cut short would give a list of nothing, and the check would compare nothing with nothing. Git's own list of origin's heads is the
    second reader: every number it shows must be in the listing, ours or a fork's."""
    origin = {1: "a" * 40, 2: "b" * 40, 3: "c" * 40}
    assert unlisted_remote_heads(origin, own_listing([1], forks=[2], gone=[3])) == []  # a fork's, and a gone one's, are listed
    assert unlisted_remote_heads({}, "[]") == []
    assert unlisted_remote_heads(origin, "[]") == [f"pull request {n} is on origin but not in the listing" for n in (1, 2, 3)]
    assert unlisted_remote_heads(origin, own_listing([], forks=[2])) != []  # a listing of another repository, or cut short
    assert unlisted_remote_heads(origin, own_listing([1, 2]) + own_listing([3])) == []  # pages one after the other
    assert unlisted_remote_heads(origin, own_listing([1, 2, 4])) == ["pull request 3 is on origin but not in the listing"]


@pytest.mark.skipif(not os.environ.get(MARKERS_VARIABLE), reason=(
    "the private marker list lives only on the maintainer's computer; run before the repository is made public"))
def test_history_holds_no_private_marker():
    path = Path(os.environ[MARKERS_VARIABLE])
    markers = read_markers(path)
    # The pull-request heads of this repository's own branches are read too (a stranger's are never fetched, and cannot be
    # changed by us): scripts/check.py's private check fetches them first, and the clone must hold every one origin lists for
    # them, at the same id (a clone without them, or an old copy, fails here).
    script = check_script()
    listing = script.read_saved_pull_listing(ROOT)  # what that step used (gh is never called here: its sign-in is hidden from tests)
    own = script.own_branch_pull_numbers(listing)
    # The own-branch list comes from GitHub's listing alone: git's own list of origin's heads is the second reader, and every head it
    # shows must be in the listing (ours or a fork's), so an empty or cut-off listing fails here. Numbers alone are compared.
    unlisted = unlisted_remote_heads(remote_pull_numbers(ROOT), listing)
    assert unlisted == [], "GitHub's listing does not match origin: " + "; ".join(unlisted[:10])
    behind = pull_head_problems(remote_pull_heads(ROOT, own), local_pull_heads(ROOT))
    assert behind == [], "the pull-request heads are not all fetched (run scripts/check.py): " + "; ".join(behind[:10])
    scan = search_history(ROOT, markers, read_accepted(path))  # (old blobs the maintainer accepted: named markers skipped only)
    count = int(git_out(ROOT, "rev-list", "--all", "--count").decode().strip())
    print(f"private marker search: {scan.summary()}; {len(local_pull_heads(ROOT))} pull-request heads read")
    assert scan.commits == count > 0 and scan.objects > scan.commits  # every commit and what it holds was read
    assert scan.hits == [], f"{len(scan.hits)} hits (values masked):\n" + "\n".join(scan.hits[:20]) + f"\n{scan.summary()}"


# ---- 4. no tool files tracked ------------------------------------------------------------------------------------------------

TOOL_FOLDERS = (".claude", ".superpowers", ".worktrees")


def tool_files_in(names: list[str]) -> list[str]:
    """Tracked names that are a personal tool's: a ``CLAUDE.md`` anywhere, anything under ``.claude``, ``.superpowers`` or
    ``.worktrees`` (anywhere), anything under ``designs`` at the top. Compared without case, as Windows reads names."""
    found = []
    for name in names:
        parts = name.replace("\\", "/").casefold().split("/")
        if parts[-1] == "claude.md" or parts[-1] in TOOL_FOLDERS or any(part in TOOL_FOLDERS for part in parts[:-1]) \
                or parts[0] == "designs":
            found.append(name)
    return found


def test_tracked_files_hold_no_tool_files():
    listed = git_out(ROOT, "ls-files", "-z").decode("utf-8", errors="replace")
    names = [name for name in listed.split("\0") if name]
    assert len(names) > 100  # the whole project was listed
    assert tool_files_in(names) == []


def test_the_tool_file_check_fires_on_each_kind_and_lets_the_others_pass():
    tool = ["CLAUDE.md", "docs/CLAUDE.md", "claude.md", ".claude/settings.json", "src/.claude/x.json", ".superpowers/brainstorm/a.md",
            ".worktrees/branch/a.py", "designs/mark.png", "designs/deep/er/a.svg", "DESIGNS/a.png"]
    assert tool_files_in(tool) == tool
    fine = ["README.md", "docs/design/2026-11-17-desktop-app-design.md", "docs/CLAUDE-notes.md", "src/transcript_shelf/claude.py",
            "designs.md", "docs/designs-index.md", "tests/data/CLAUDE.md.txt"]
    assert tool_files_in(fine) == []


# ---- 5. the CI gate ------------------------------------------------------------------------------------------------------------

JOBS = ["scan", "tests", "engine-pins", "installer", "deps"]  # every job of ci.yml but the gate itself


def needs_json(results: dict[str, str] | None = None, leave_out: tuple[str, ...] = ()) -> str:
    """What ``toJSON(needs)`` gives the gate: each needed job with its result and outputs."""
    results = results or {}
    return json.dumps({job: {"result": results.get(job, "success"), "outputs": {}} for job in JOBS if job not in leave_out})


def gate_says(needs: str, event: str = "push", tag: str = "false", workflow: str | None = None, base: str = "") -> list[str]:
    text = WORKFLOW.read_text(encoding="utf-8") if workflow is None else workflow
    return ci_gate().problems(needs, event, tag, text, base)


def test_ci_gate_passes_only_when_every_job_passed():
    passed = []
    # Every job a success passes, on every kind of run.
    for event, tag in (("push", "false"), ("push", "true"), ("pull_request", "false"), ("workflow_dispatch", "false")):
        assert gate_says(needs_json(), event, tag) == [], (event, tag)
        passed.append((event, tag))
    # One job that is not a success fails, whichever job and whichever way it did not succeed.
    failed = 0
    for job in JOBS:
        for result in ("failure", "cancelled", "skipped"):
            if job == "installer" and result == "skipped":
                continue  # (the one allowed skip, below)
            problems = gate_says(needs_json({job: result}))
            assert problems and any(job in problem and result in problem for problem in problems), (job, result, problems)
            failed += 1
    assert failed == 14
    # The installer may be skipped only on an ordinary push to a branch (the workflow skips it there on purpose).
    skipped = needs_json({"installer": "skipped"})
    assert gate_says(skipped, "push", "false") == []
    for event, tag in (("push", "true"), ("pull_request", "false"), ("pull_request", "true"), ("workflow_dispatch", "false"),
                       ("schedule", "false"), ("", ""), ("push", ""), ("push", "True"), ("push", "yes")):
        problems = gate_says(skipped, event, tag)
        assert problems and any("installer" in problem for problem in problems), (event, tag)
    # ... and on a pull request whose base is not main (the workflow's own `if:` skips it there too), never on one into main.
    assert gate_says(skipped, "pull_request", "false", base="feature") == []
    assert gate_says(skipped, "pull_request", "false", base="release/1") == []
    for event, tag, base in (("pull_request", "false", "main"), ("pull_request", "false", ""), ("pull_request", "true", "feature"),
                             ("pull_request", "", "feature"), ("workflow_dispatch", "false", "feature"),
                             ("push", "true", "feature"), ("schedule", "false", "feature"), ("", "", "feature")):
        problems = gate_says(skipped, event, tag, base=base)
        assert problems and any("installer" in problem for problem in problems), (event, tag, base)
    assert gate_says(needs_json({"installer": "failure"}), "pull_request", "false", base="feature") != []  # only a skip is let off
    assert gate_says(needs_json({"tests": "skipped"}), "pull_request", "false", base="feature") != []
    assert gate_says(needs_json(), "pull_request", "false", base="feature") == []
    # Skipping any other job fails even on a push, and a failed installer fails everywhere.
    assert gate_says(needs_json({"tests": "skipped"}), "push", "false") != []
    assert gate_says(needs_json({"installer": "failure"}), "push", "false") != []
    # A job the workflow has but the needs do not name fails (the gate would otherwise pass without it).
    for job in JOBS:
        problems = gate_says(needs_json(leave_out=(job,)))
        assert problems and any(job in problem and "not in the gate's needs" in problem for problem in problems), job
    # Nothing to judge fails: an empty needs, text that is not the expected JSON, an entry without a result.
    for bad in ("{}", "", "[]", "null", "not json", '"success"', '{"scan": "success"}', '{"scan": {"outputs": {}}}',
                json.dumps({"scan": {"result": ["success"]}})):
        assert gate_says(bad) != [], bad
    assert gate_says(needs_json(), workflow="name: CI\n") != []  # a workflow whose jobs cannot be read
    assert len(passed) == 4


def test_the_gate_reads_the_workflows_jobs_as_yaml_does():
    text = WORKFLOW.read_text(encoding="utf-8")
    from_yaml = list(yaml.safe_load(text)["jobs"])
    assert from_yaml[-1] == "gate" and len(from_yaml) == len(JOBS) + 1
    assert ci_gate().workflow_jobs(text) == from_yaml
    odd = "name: x\njobs:\n  # a comment\n  a:\n    name: A\n    steps:\n      - run: x\n\n  b-c:   # note\n    runs-on: x\nafter:\n  not-a-job:\n"
    assert ci_gate().workflow_jobs(odd) == ["a", "b-c"]
    assert ci_gate().workflow_jobs(odd.replace("\n", "\r\n")) == ["a", "b-c"]
    assert ci_gate().workflow_jobs("name: x\n") == []


def test_ci_gate_job_is_the_one_required_check_and_depends_on_every_other_job():
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    others = [name for name in workflow["jobs"] if name != "gate"]
    gate = workflow["jobs"]["gate"]
    assert sorted(others) == sorted(JOBS)
    # The name is an expression: main's push run and a pull request into main (the runs that test the installer, and the ones the
    # branch rule and the release look for) show exactly `CI gate`; an ordinary branch's own push run, which skips the installer,
    # is `Branch checks`, so it cannot satisfy the rule while the pull request's run is still testing (tests/test_workflows.py
    # proves every kind of run).
    import test_workflows

    shown = {label: test_workflows.evaluate(gate["name"], event_name=event, ref=ref, base_ref=base) for label, (event, ref, base) in {
        "main's push run": ("push", "refs/heads/main", ""), "a pull request into main": ("pull_request", "refs/pull/4/merge", "main"),
        "a branch's push run": ("push", "refs/heads/feature", "")}.items()}
    assert shown == {"main's push run": "CI gate", "a pull request into main": "CI gate", "a branch's push run": "Branch checks"}
    assert gate["if"] == "always()"  # a skipped required check would count as passed
    assert sorted(gate["needs"]) == sorted(others) and len(gate["needs"]) == len(set(gate["needs"]))
    assert gate["runs-on"] == "ubuntu-24.04" and gate["timeout-minutes"] == 5 and gate["permissions"] == {"contents": "read"}
    steps = gate["steps"]
    assert steps and all(re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", step["uses"]) for step in steps if "uses" in step)
    assert any("uses" in step for step in steps)
    (decide,) = [step for step in steps if "scripts/ci_gate.py" in step.get("run", "")]
    assert "${{" not in decide["run"]  # outside text reaches the script as environment, never inside the command line
    assert decide["env"] == {"NEEDS": "${{ toJSON(needs) }}", "EVENT": "${{ github.event_name }}",
                             "IS_TAG": "${{ startsWith(github.ref, 'refs/tags/') }}", "BASE_REF": "${{ github.base_ref }}"}


def test_ci_reads_every_ref_and_the_whole_history_where_the_history_checks_run():
    """The scan job's history scan reads every ref (as scripts/check.py's does), and the tests job, which runs the address
    test, checks out the full history instead of the one commit a default checkout gets."""
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    scans = [step["run"] for step in jobs["scan"]["steps"] if "gitleaks git" in step.get("run", "")]
    assert len(scans) == 1 and "--log-opts=--all" in scans[0]
    checkouts = [step for step in jobs["tests"]["steps"] if step.get("uses", "").startswith("actions/checkout@")]
    assert len(checkouts) == 1
    assert checkouts[0]["with"]["fetch-depth"] == 0 and checkouts[0]["with"]["persist-credentials"] is False


def run_gate_script(needs: str, event: str, tag: str, cwd: Path, base: str = "") -> subprocess.CompletedProcess:
    env = {name: value for name, value in os.environ.items() if name not in ("NEEDS", "EVENT", "IS_TAG", "BASE_REF")}
    env.update(NEEDS=needs, EVENT=event, IS_TAG=tag, BASE_REF=base)
    return subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "ci_gate.py")], env=env, cwd=cwd, capture_output=True,
                          text=True, stdin=subprocess.DEVNULL, timeout=60)


def test_the_gate_runs_as_a_program_from_the_workflows_environment(tmp_path):
    """The way the workflow runs it: needs, event and tag in environment variables, from any folder, exit 0 or 1."""
    ok = run_gate_script(needs_json(), "pull_request", "false", tmp_path)
    assert ok.returncode == 0 and "every job passed" in ok.stdout.lower(), ok.stdout + ok.stderr
    failing = run_gate_script(needs_json({"tests": "failure"}), "push", "false", tmp_path)
    assert failing.returncode == 1 and "tests" in failing.stdout and "failure" in failing.stdout
    assert run_gate_script(needs_json({"installer": "skipped"}), "push", "false", tmp_path).returncode == 0
    assert run_gate_script(needs_json({"installer": "skipped"}), "pull_request", "false", tmp_path).returncode == 1
    assert run_gate_script(needs_json({"installer": "skipped"}), "pull_request", "false", tmp_path, "main").returncode == 1
    assert run_gate_script(needs_json({"installer": "skipped"}), "pull_request", "false", tmp_path, "feature").returncode == 0
    nothing = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "ci_gate.py")], cwd=tmp_path, capture_output=True,
                             text=True, stdin=subprocess.DEVNULL, timeout=60,
                             env={name: value for name, value in os.environ.items() if name not in ("NEEDS", "EVENT", "IS_TAG")})
    assert nothing.returncode == 1  # no environment at all is a failure, not a pass


# ---- the documents ------------------------------------------------------------------------------------------------------------

def test_the_licence_security_policy_and_readme_are_in_place():
    licence = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert licence.startswith("MIT License") and "Copyright (c) 2026 Ariel Maningas" in licence
    assert 'THE SOFTWARE IS PROVIDED "AS IS"' in licence and "Permission is hereby granted, free of charge" in licence
    security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    flat = " ".join(security.split())
    for needed in ("Report a vulnerability", "Security tab**", "Credential Manager", "SHA-256", "unsigned", "latest release",
                   "no analytics", "yt-dlp"):
        assert needed in flat, needed
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", security)  # reports go through GitHub, not to an address
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "(LICENSE)" in readme and "MIT" in readme and "(SECURITY.md)" in readme and "unsigned" in readme
    assert "GitHub issues" in readme and "not yet" in readme  # reports and ideas welcome, code changes not yet
    assert not (ROOT / "CONTRIBUTING.md").exists()  # decided: no contributing guide for the preview


def test_no_promise_says_the_app_never_deletes_the_transcripts_now_that_it_deletes_a_note_on_a_click():
    """Since 0.3.0 the app deletes one note when the person clicks Delete and confirms (into the library's history, or the Recycle
    Bin for a plain folder). What is promised is the folder itself, and uninstalling; no public page says the transcripts are
    never deleted in words a reader takes to cover the notes."""
    security = " ".join((ROOT / "SECURITY.md").read_text(encoding="utf-8").split())
    for needed in ("never deletes the folder itself", "only when you click **Delete…** and confirm", "library's history",
                   "Recycle Bin", "refuses rather than delete it for good", "for example after a Yes to Windows' own warning",
                   "says the note was deleted for good"):
        assert needed in security, needed
    assert "one exception" not in security  # recycle.py's last check catches any way past the refusals, not only that one
    # recycle.py's one way a note goes for good is a Yes to Windows' own warning, so a bare "never for good" is not true
    assert "Recycle Bin (a plain folder), never for good" not in security
    setup = " ".join((ROOT / "docs" / "SETUP.md").read_text(encoding="utf-8").split())
    upkeep = " ".join((ROOT / "docs" / "UPKEEP.md").read_text(encoding="utf-8").split())
    guide = " ".join((ROOT / "site" / "guide" / "index.html").read_text(encoding="utf-8").split())
    # each page says what its promise covers, and the old bare sentence is gone (the check fires on it: it is the old text)
    assert "The app never deletes it." not in security
    assert "never deletes the folder itself" in setup and "Transcript Shelf never deletes it." not in setup
    assert "for example after a Yes to Windows' own warning" in setup and "one exception" not in setup
    assert "Bin (a plain folder), never for good" not in setup
    assert "Uninstalling never deletes them" in upkeep and "Transcript Shelf never deletes them." not in upkeep
    assert "which uninstalling never deletes" in guide and "which is never deleted" not in guide


def test_the_security_policy_states_what_the_code_does():
    """A public privacy statement must not go stale: the names it gives are the code's own constants, the update check does
    what it says, and it does not say nothing leaves the computer (the optional backup sends the transcripts to GitHub)."""
    security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    flat = " ".join(security.split())
    # The working folder and the Credential Manager entry, read from the modules.
    folder = settings.home_dir({"LOCALAPPDATA": "X"}).name
    assert folder == "transcript-shelf" and f"`%LOCALAPPDATA%\\{folder}`" in security
    assert credential.PRODUCTION_TARGET == "transcript-shelf/inbox-key" and f"`{credential.PRODUCTION_TARGET}`" in security
    # The update check: it asks GitHub for the newest release, with no key and no body...
    seen = []

    def fake_github(method, path, key=None, body=None):
        seen.append((method, path, key, body))
        return net.Response(404, None, {})

    assert net.check_release("0.0.1", fake_github).state == "none"
    assert seen == [("GET", net.RELEASES_PATH, None, None)]
    assert "no key" in flat and "newest release" in flat
    # ... and only when the person presses its button: nothing but that button's handler calls it.
    source = Path(ROOT / "src" / "transcript_shelf")
    callers = {path.name for path in source.glob("*.py") if re.search(r"\bcheck_release\(", path.read_text(encoding="utf-8"))}
    assert callers == {"net.py", "settings_screen.py"}
    screen = (source / "settings_screen.py").read_text(encoding="utf-8")
    label = re.search(r'_button\("versionCheck", "([^"]+)"\)', screen).group(1)
    assert f"**{label}**" in security and screen.count("_check_version") == 2  # the definition and the button's connection
    assert len(re.findall(r"\bcheck_release\(", screen)) == 1
    # The two calls the app makes itself, read from the code: X's embed service (an X post's words) and yt-dlp's own
    # update, which the line asks for once each time the app starts working (download.update_ytdlp, run by worker_loop).
    from types import SimpleNamespace
    from urllib.parse import urlsplit
    from transcript_shelf import download, xpost
    embed = xpost.oembed_url("https://x.com/MU_example/status/1234567890")
    assert urlsplit(embed).hostname == "publish.x.com" and "`publish.x.com`" in security
    assert download.update_command(SimpleNamespace(ytdlp=["yt-dlp"]))[-1] == "-U"
    assert "yt-dlp's own update" in flat and "each time the app starts working" in flat
    # The transcripts stay on the computer unless the optional backup is turned on.
    assert "sent anywhere" not in flat
    assert "stay on" in flat and "optional GitHub backup" in flat and "own private repository" in flat


def users_of(name: str, sources: dict[str, str]) -> set[tuple[str, str]]:
    """Every place that names ``name``, as (module, the function or class it stands in, or "" outside any), read with
    ``ast`` so a comment or a plain import line is not one. An import under another name is one, since it can then be
    called without ``name`` appearing. Fails on finding none."""
    found: set[tuple[str, str]] = set()

    def visit(module: str, node: ast.AST, inside: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            inside = node.name
        if (isinstance(node, ast.Name) and node.id == name) or (
                isinstance(node, ast.Attribute) and node.attr == name) or (
                isinstance(node, ast.alias) and node.name.rpartition(".")[2] == name and node.asname not in (None, name)):
            found.add((module, inside))
        for child in ast.iter_child_nodes(node):
            visit(module, child, inside)

    for module, text in sources.items():
        visit(module, ast.parse(text), "")
    assert found, f"nothing names {name}"
    return found


def test_security_says_when_x_is_asked_for_a_posts_words():
    """SECURITY.md says X's embed service is asked for an X post, with or without a video. That holds while its two callers
    are the video route (``_words_of_post``) and the post with no video (``_file_post``): a new caller anywhere fails here
    and sends the reader back to the sentence."""
    security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    items = [" ".join(item.split()) for item in re.split(r"\n(?=- |\n|#)", security) if "X's embed service" in item]
    assert items == ["- **X's embed service**, `publish.x.com`: only for an X post, with or without a video, to read its words."]
    assert "no video" not in items[0]
    sources = {path.name: path.read_text(encoding="utf-8") for path in (ROOT / "src" / "transcript_shelf").glob("*.py")}
    callers = {("worker.py", "_file_post"), ("worker.py", "_words_of_post")}
    assert users_of("fetch_post", sources) == callers
    assert users_of("oembed_url", sources) == {("xpost.py", "fetch_post")}  # the address is built for that call only
    # The scan can fail: a new caller is found, by name, through the module or under another name, and so is a tree that
    # holds none.
    for call in ("fetch_post(url)", "xpost.fetch_post(url)"):
        added = sources | {"mu_new.py": f"def mu_other(url):\n    return {call}\n"}
        assert users_of("fetch_post", added) - callers == {("mu_new.py", "mu_other")}
    renamed = sources | {"mu_new.py": "from transcript_shelf.xpost import fetch_post as mu_get\nmu_get('')\n"}
    assert users_of("fetch_post", renamed) - callers == {("mu_new.py", "")}
    with pytest.raises(AssertionError, match="nothing names fetch_post"):
        users_of("fetch_post", {"mu_new.py": "# fetch_post\n"})


def test_security_says_when_x_itself_is_asked():
    """SECURITY.md says the app's own call goes to ``api.x.com`` only for a link that leads to an X Article, and that
    yt-dlp asks the same address about any X link. The first holds while ``net.x_article`` is named only by the worker
    (the context's default, and ``_file_article``): a new caller anywhere fails here."""
    security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    items = [" ".join(item.split()) for item in re.split(r"\n(?=- |\n|#)", security) if "X itself" in item]
    assert items == [
        "- **X itself**, `api.x.com`: the app's own call goes there only for a link that leads to an X Article, to read "
        "its text. It asks the way X's own page does for a visitor who isn't signed in: with the public key that page "
        "sends for everyone, and a visitor pass it asks X for each time and doesn't keep. No account is used. yt-dlp "
        "asks the same address about any X link."]
    assert net._X_ORIGIN == "https://api.x.com"
    sources = {path.name: path.read_text(encoding="utf-8") for path in (ROOT / "src" / "transcript_shelf").glob("*.py")}
    callers = {("worker.py", "Context"), ("worker.py", "_file_article")}
    assert users_of("x_article", sources) == callers
    added = sources | {"mu_new.py": "def mu_other(number):\n    return net.x_article(number)\n"}
    assert users_of("x_article", added) - callers == {("mu_new.py", "mu_other")}
    # No other module names the host, so no other call of the app's own can go there.
    assert {name for name, text in sources.items() if "api.x.com" in text} == {"net.py"}
