"""Plan 3 Task 7: the pages (site/) and the build that fills them (scripts/site_build.py).

What strangers read before they run an unsigned file: a wrong link or fingerprint sends them something else, and the page
promises to run nothing and load nothing from elsewhere. So the build takes the release's values from one verified download
only, and these tests prove each promise: against a local server that stands in for GitHub (real HTTP over 127.0.0.1), against
the built files, and in a sealed headless Edge (tests/edge_webdriver.py) with axe-core. Every check counts what it found and
fails on zero, and each is shown to fire on a planted fault.
"""

import hashlib
import http.client
import http.server
import importlib
import json
import re
import shutil
import socket
import socketserver
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from functools import cache
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

import pytest

import edge_webdriver

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
SCRIPTS = ROOT / "scripts"
DESIGN = ROOT / "docs" / "design" / "2026-12-05-download-page"
AXE = ROOT / "tests" / "data" / "axe-core" / "axe.min.js"
AXE_SHA256 = "29348999450cdf2849a8e70b7912fc2da85a849da39c0d0d5394f51d4a9ed95c"  # axe-core 4.14.1, checked against the npm registry

REPOSITORY = "sumguywhowantstobuild/transcript-shelf"
REPO_URL = f"https://github.com/{REPOSITORY}"
SITE_URL = "https://transcript-shelf.arielmaningas.com"  # the site's own address: what each page names as its canonical one
SITEMAP_TEXT = ('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                + "".join(f"  <url><loc>{SITE_URL}/{page}</loc></url>\n" for page in ("", "download/", "guide/")) + "</urlset>\n")
TAG, VERSION = "v0.2.0", "0.2.0"
NAME = f"TranscriptShelf-Setup-{VERSION}.exe"
SOURCE = "a" * 40
TOKEN = "MU-" + "token-" + "x" * 12  # made up at test time; never a real key
INSTALLER = b"MU-installer bytes " + bytes(range(256)) * 400  # about 100 KB
OTHER = b"MU-another build of the installer " + bytes(range(255, -1, -1)) * 400
PAGES = {"index": "index.html", "download": "download/index.html", "guide": "guide/index.html", "not-found": "404.html"}

# The Global Constraints' "The site" line, word for word.
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; img-src 'self'; font-src 'self'; media-src 'self'; base-uri 'none'; "
                               "form-action 'none'; frame-ancestors 'none'",
    "Strict-Transport-Security": "max-age=31536000",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


@cache
def sb():
    """The build, loaded when a test needs it (so a missing script fails these tests only)."""
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    return importlib.import_module("site_build")


@cache
def guard():
    sb()
    return importlib.import_module("release_guard")


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---- a stand-in for GitHub: real HTTP on 127.0.0.1 ----------------------------------------------------------------------------

class GitHubFixture:
    """api.github.com and the storage GitHub redirects downloads to, served from one local port: the first path segment is the
    host the code asked for. An asset's bytes come from a function of how many times they were fetched, so a test can serve
    other bytes the second time."""

    def __init__(self) -> None:
        self.releases: list[dict] = []
        self.blobs: dict[int, object] = {}  # asset id -> function(n-th fetch, from 1) -> bytes
        self.fetches: dict[int, int] = {}
        self.tag_refs: dict[str, dict] = {}
        self.tag_objects: dict[str, dict] = {}
        self.unexpected: list[str] = []
        self.authorized: list[tuple[str, bool]] = []  # (host asked, whether the request carried the token)
        self._ids = 1000
        self._lock = threading.Lock()
        self._held: socket.socket | None = None
        fixture = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                fixture._answer(self)

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def unplug(self) -> None:
        """GitHub cannot be reached. The requests go to a port this fixture holds and never listens on. (Closing the server would
        free its port, and the server of a test running beside this one could be given it and answer.)"""
        self._held = socket.socket()
        self._held.bind(("127.0.0.1", 0))
        self.port = self._held.getsockname()[1]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        if self._held is not None:
            self._held.close()

    # -- setting up
    def next_id(self) -> int:
        with self._lock:
            self._ids += 1
            return self._ids

    def add_asset(self, release: dict, name: str, data, listed: bytes | None = None) -> dict:
        """An asset on a release; ``data`` is its bytes, or a function of the fetch number; ``listed`` is what the listing's
        size and digest describe (the first bytes by default)."""
        function = data if callable(data) else (lambda n, data=data: data)
        first = listed if listed is not None else function(1)
        asset = {"id": self.next_id(), "name": name, "size": len(first), "state": "uploaded", "digest": f"sha256:{sha256_of(first)}"}
        self.blobs[asset["id"]] = function
        release["assets"].append(asset)
        return asset

    def add_release(self, tag: str = TAG, installer: bytes = INSTALLER, sidecar: str | None = None, draft: bool = False,
                    prerelease: bool = False, published_at: str | None = "2026-12-12T09:30:00Z", assets: bool = True) -> dict:
        version = tag[1:]
        name = f"TranscriptShelf-Setup-{version}.exe"
        release = {"id": self.next_id(), "tag_name": tag, "name": f"Transcript Shelf {version}", "draft": draft,
                   "prerelease": prerelease, "published_at": published_at, "assets": []}
        if assets:
            self.add_asset(release, name, installer)
            line = sidecar if sidecar is not None else f"{sha256_of(installer)}  {name}\n"
            self.add_asset(release, name + ".sha256", line.encode("utf-8"))
        self.releases.append(release)
        return release

    def tag_at(self, tag: str, commit: str = SOURCE) -> None:
        self.tag_refs[tag] = {"type": "commit", "sha": commit}

    # -- answering
    def _answer(self, request) -> None:
        parts = urlsplit(request.path)
        host, _, path = parts.path.lstrip("/").partition("/")
        path = "/" + path
        self.authorized.append((host, request.headers.get("authorization") == f"Bearer {TOKEN}"))

        def send(status: int, body: bytes = b"", headers: dict | None = None) -> None:
            request.send_response(status)
            for name, value in (headers or {}).items():
                request.send_header(name, value)
            request.send_header("Content-Length", str(len(body)))
            request.end_headers()
            request.wfile.write(body)

        def send_json(data, status: int = 200) -> None:
            send(status, json.dumps(data).encode(), {"Content-Type": "application/json"})

        query = dict(item.split("=", 1) for item in parts.query.split("&") if "=" in item)
        base = f"/repos/{REPOSITORY}/"
        if host == "storage.example.invalid":
            found = re.fullmatch(r"/blob/(\d+)", path)
            if found and int(found[1]) in self.blobs:
                asset = int(found[1])
                with self._lock:
                    self.fetches[asset] = self.fetches.get(asset, 0) + 1
                    count = self.fetches[asset]
                return send(200, self.blobs[asset](count), {"Content-Type": "application/octet-stream"})
        elif host == "api.github.com" and path.startswith(base):
            rest = path[len(base):]
            if rest == "releases":
                size, number = int(query.get("per_page", 30)), int(query.get("page", 1))
                return send_json(self.releases[(number - 1) * size:number * size])
            found = re.fullmatch(r"git/ref/tags/(.+)", rest)
            if found:
                ref = self.tag_refs.get(found[1])
                return send_json({"ref": f"refs/tags/{found[1]}", "object": ref}) if ref else send_json({"message": "Not Found"}, 404)
            found = re.fullmatch(r"git/tags/([0-9a-f]{40})", rest)
            if found and found[1] in self.tag_objects:
                return send_json({"object": self.tag_objects[found[1]]})
            found = re.fullmatch(r"releases/assets/(\d+)", rest)
            if found and int(found[1]) in self.blobs:
                assert request.headers.get("accept") == "application/octet-stream"
                return send(302, b"", {"Location": f"https://storage.example.invalid/blob/{found[1]}"})
        self.unexpected.append(request.path)
        send_json({"message": "Not Found"}, 404)

    def transport(self):
        """The ``Api`` transport: the same request, sent to this server, with a redirect handed back as the answer."""
        reply = guard().Reply
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirects)

        def send(method: str, url: str, headers: dict, body: bytes | None):
            parts = urlsplit(url)
            assert parts.scheme == "https", url  # the code only ever asks for https; this server answers for it
            local = f"http://127.0.0.1:{self.port}/{parts.netloc}{parts.path}" + (f"?{parts.query}" if parts.query else "")
            request = urllib.request.Request(local, data=body, headers=headers, method=method)
            try:
                with opener.open(request, timeout=30) as answer:
                    return reply(answer.status, {k.lower(): v for k, v in answer.headers.items()}, answer.read())
            except urllib.error.HTTPError as error:
                with error:
                    return reply(error.code, {k.lower(): v for k, v in error.headers.items()}, error.read())
            except (urllib.error.URLError, OSError):
                raise guard().Refused(f"{method} {parts.path} could not reach GitHub") from None  # as the real transport says it

        return send


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def certificate() -> dict:
    return {"sourceRepositoryRef": "refs/heads/main", "githubWorkflowTrigger": "workflow_dispatch", "runnerEnvironment": "github-hosted",
            "buildSignerURI": f"https://github.com/{REPOSITORY}/.github/workflows/release.yml@refs/heads/main",
            "sourceRepositoryURI": REPO_URL, "issuer": "https://token.actions.githubusercontent.com"}


class FakeGh:
    """A stand-in for ``gh attestation verify``: like the real one it reads the file it is given, and says what it was
    attested as. ``attested`` is the digest the attestations are for, and ``tag``/``source`` what the release statement binds;
    it records the digest and size of each file it was asked about."""

    def __init__(self, attested: str | None = None, tag: str = TAG, source: str = SOURCE) -> None:
        self.attested, self.tag, self.source = attested, tag, source
        self.seen: list[dict] = []

    def __call__(self, args):
        g = guard()
        assert args[:2] == ["attestation", "verify"]
        path = Path(args[2])
        data = path.read_bytes()
        digest = sha256_of(data)
        self.seen.append({"path": path, "sha256": digest, "size": len(data), "name": path.name})
        if digest != self.attested:
            return subprocess.CompletedProcess(args, 1, "", "no attestations found for this digest")
        binding = args[args.index("--predicate-type") + 1] == g.BINDING_PREDICATE_TYPE
        predicate = (g.binding_predicate(tag=self.tag, source=self.source, version=self.tag[1:], repository=REPOSITORY,
                                         name=path.name, sha256=digest) if binding else {"buildDefinition": {}})
        entry = {"attestation": {"bundle": {}}, "verificationResult": {
            "signature": {"certificate": certificate()},
            "statement": {"_type": g.STATEMENT_TYPE, "predicateType": g.BINDING_PREDICATE_TYPE if binding else g.PROVENANCE_TYPE,
                          "subject": [{"name": path.name, "digest": {"sha256": digest}}], "predicate": predicate}}}
        return subprocess.CompletedProcess(args, 0, json.dumps([entry]), "")


class World:
    """One build: a copy of site/ whose release.json names a release, the GitHub stand-in, and the attestation stand-in."""

    def __init__(self, tmp_path: Path, tag: str | None = TAG, sha256: str | None = None) -> None:
        tmp_path.mkdir(parents=True, exist_ok=True)
        self.root = tmp_path
        self.github = GitHubFixture()
        self.site = tmp_path / "site"
        shutil.copytree(SITE, self.site)
        self.out = tmp_path / "out" / "site"
        self.release = self.github.add_release() if tag else None
        if tag:
            self.github.tag_at(tag)
        self.gh = FakeGh(attested=sha256_of(INSTALLER))
        self.write_release_json({"tag": tag, "sha256": sha256 or sha256_of(INSTALLER)} if tag else {"tag": None})

    def write_release_json(self, value) -> None:
        text = value if isinstance(value, str) else json.dumps(value)
        (self.site / "release.json").write_text(text + "\n", encoding="utf-8", newline="\n")

    def build(self, token: str | None = TOKEN) -> dict:
        return sb().build(self.site, self.out, token=token, transport=self.github.transport(), run_gh=self.gh)

    def refused(self, fragment: str, token: str | None = TOKEN) -> str:
        """The build is refused with ``fragment`` in its message, and leaves no output at all, not even an older one."""
        self.out.mkdir(parents=True, exist_ok=True)
        (self.out / "index.html").write_text("an older build", encoding="utf-8")
        with pytest.raises(guard().Refused) as caught:
            self.build(token)
        assert fragment.lower() in str(caught.value).lower(), (fragment, str(caught.value))
        assert not self.out.exists(), "a refused build left an output folder behind"
        assert [p.name for p in self.out.parent.iterdir()] == [], "a refused build left a half-made folder beside the output"
        return str(caught.value)

    def close(self) -> None:
        self.github.close()


@pytest.fixture
def world(tmp_path):
    made = []

    def make(**kwargs) -> World:
        made.append(World(tmp_path / f"world{len(made)}", **kwargs))
        return made[-1]

    yield make
    for each in made:
        each.close()
    # Each world holds a copy of the site, and the film in it is 9.5 MB, built once more into the output: a run's worlds came to
    # about 2 GB. So a world's folder is removed when its test ends, and one that cannot be removed fails the test. (A copy, never a
    # hard link to the film: a test that changes a byte of it would change the repository's own file.)
    stuck = []
    for each in made:
        shutil.rmtree(each.root, ignore_errors=True)
        if each.root.exists():
            stuck.append(each.root.name)
    assert stuck == [], f"a world's folder could not be removed: {stuck}"


# ---- reading built pages -----------------------------------------------------------------------------------------------

BLOCKS = {"p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "section", "td", "th", "tr", "tbody", "thead", "table", "caption", "br",
          "main", "header", "footer", "nav", "figure", "figcaption", "pre", "button", "body", "html", "head", "meta", "link"}


class Text(HTMLParser):
    """The text a visitor can read: no script or style; a block starts a new word, an inline tag (a link, bold) does not."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "title"):
            self._skip += 1
        if tag in BLOCKS:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "title"):
            self._skip -= 1
        if tag in BLOCKS:
            self.parts.append(" ")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def text_of(html: str) -> str:
    parser = Text()
    parser.feed(html)
    return " ".join("".join(parser.parts).split())


class Collect(HTMLParser):
    """Every tag with its attributes, and every id; and every tag that names an attribute twice (Python's reader keeps the last of
    two equal attributes and a browser the first, so such a tag means two things at once)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, dict]] = []
        self.repeated: list[str] = []

    def handle_starttag(self, tag, attrs):
        names = [key for key, _ in attrs]
        self.repeated += [f"<{tag}> names {name} twice" for name in sorted(set(names)) if names.count(name) > 1]
        self.tags.append((tag, {k: (v or "") for k, v in attrs}))

    handle_startendtag = handle_starttag


def tags_of(html: str) -> list[tuple[str, dict]]:
    parser = Collect()
    parser.feed(html)
    return parser.tags


def repeats_of(html: str) -> list[str]:
    parser = Collect()
    parser.feed(html)
    return parser.repeated


def built_pages(out: Path) -> dict[str, str]:
    return {key: (out / rel).read_text(encoding="utf-8") for key, rel in PAGES.items()}


ADDRESS_START = re.compile(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:|//)")

# The one film, as the page names it (never read from the build: the tests judge the build with their own reading of the rule).
FILM_PATH = "/film/two-fridays-1.mp4"
COVER_PATH = "/film/cover-1.png"
SHARE_URL = f"{SITE_URL}/film/share-1.png"
CANONICALS = (f"{SITE_URL}/", f"{SITE_URL}/download/", f"{SITE_URL}/guide/")
VIDEO_ATTRIBUTES = {"controls", "preload", "playsinline", "width", "height", "poster", "aria-label", "class", "id"}


def reaches_elsewhere(html: str) -> list[str]:
    """What a page, parsed, would run or load from anywhere but its own site. A link a visitor follows (``a href``) may name
    another site (the link test holds the list); nothing else may carry an address, and nothing may run. The one video the page
    holds is read by its own rule: native controls, nothing fetched before play, the cover as its poster, and the one film as its
    one source."""
    found = []
    tags = tags_of(html)
    assert any(tag == "html" for tag, _ in tags), "no page was read"
    for tag, attrs in tags:
        if tag in ("script", "iframe", "object", "embed", "form", "base", "style", "noscript", "audio", "track"):
            found.append(f"<{tag}>")
        if tag == "video" and (set(attrs) - VIDEO_ATTRIBUTES or "controls" not in attrs or attrs.get("preload") != "none"
                               or attrs.get("poster") != COVER_PATH):
            found.append("<video> outside its one shape")
        if tag == "source" and "src" in attrs and (attrs["src"] != FILM_PATH or attrs.get("type") != "video/mp4"):
            found.append(f"<source src={attrs['src'][:80]!r}>")
        if tag == "meta" and ADDRESS_START.match(attrs.get("content", "").strip()) and attrs["content"].strip() not in CANONICALS + (SHARE_URL,):
            found.append(f"<meta content={attrs['content'][:80]!r}>")  # a share tag names the site itself, never another
        if tag == "meta" and "http-equiv" in attrs:
            found.append("<meta http-equiv>")
        canonical = tag == "link" and attrs.get("rel", "").lower() == "canonical"
        if canonical and attrs.get("href") not in (f"{SITE_URL}/", f"{SITE_URL}/download/", f"{SITE_URL}/guide/"):
            found.append(f"<link rel=canonical href={attrs.get('href')!r}>")  # only the site's own three pages, named in full
        if tag == "link" and attrs.get("rel", "").lower() not in ("stylesheet", "icon", "canonical"):
            found.append(f"<link rel={attrs.get('rel')!r}>")
        for name, value in attrs.items():
            if canonical and name == "href":
                continue  # checked above: a link a search engine reads, never a load
            if name.startswith("on"):
                found.append(f"{name}= on <{tag}>")
            if name == "style":
                found.append(f"style= on <{tag}>")
            if "javascript:" in value.lower():
                found.append(f"javascript: in {name}")
            if name in ("src", "srcset", "poster", "data", "action", "formaction", "ping", "manifest", "background", "longdesc"):
                if any(ADDRESS_START.match(piece.strip().split(" ")[0]) for piece in value.split(",") if piece.strip()):
                    found.append(f"{name}={value[:80]!r} on <{tag}>")
            if name == "href" and tag != "a" and ADDRESS_START.match(value.strip()):
                found.append(f"href={value[:80]!r} on <{tag}>")
            if name == "href" and tag == "a" and value.strip().startswith("//"):
                found.append(f"protocol-relative link {value[:80]!r}")
    # One video and one source with a src, or none of either: two correct videos, two correct sources, or a video with no source are not "the one film".
    videos = sum(tag == "video" for tag, _ in tags)
    sources = sum(tag == "source" and "src" in attrs for tag, attrs in tags)
    if videos > 1 or sources != videos:
        found.append(f"{videos} <video> and {sources} <source src>: one of each, or none of either")
    return found


def css_reaches_elsewhere(css: str) -> list[str]:
    found = []
    if re.search(r"@import", css, re.IGNORECASE):
        found.append("@import")
    for match in re.finditer(r"url\(\s*(['\"]?)(.*?)\1\s*\)", css, re.IGNORECASE | re.DOTALL):
        if ADDRESS_START.match(match[2].strip()):
            found.append(f"url({match[2][:80]})")
    for match in re.finditer(r"(?:image-set|src)\(\s*(['\"])(.*?)\1", css, re.IGNORECASE):
        found.append(f"{match[0][:40]}")
    return found


def page_files(out: Path) -> list[Path]:
    return sorted(p for p in out.rglob("*") if p.is_file())


# =============================================================================================================================
# The build: what comes from the release, and from nothing else.
# =============================================================================================================================

def test_the_committed_release_file_is_one_the_build_accepts():
    """One of the three forms: coming soon, one complete release, or the newest good one; the build itself checks it against
    GitHub."""
    selected = sb().read_release(SITE / "release.json")
    assert selected is None or set(selected) in ({"tag", "sha256"}, {"offer"}), selected


def coming_soon_copy(tmp: Path) -> Path:
    """The committed pages with release.json set to coming soon: built with no token and no network, whatever release
    the committed file names."""
    site = tmp / "site-src"
    shutil.copytree(SITE, site)
    (site / "release.json").write_text('{"tag": null}\n', encoding="utf-8", newline="\n")
    return site


def test_site_build_hashes_the_real_installer(world):
    w = world()
    summary = w.build()
    out = w.out
    sha = sha256_of(INSTALLER)
    assert summary["sha256"] == sha and summary["tag"] == TAG and summary["version"] == VERSION
    pages = built_pages(out)
    download = text_of(pages["download"])
    assert sha in download  # the fingerprint on the page is the hash of the bytes the server sent
    assert sha not in text_of(pages["index"])  # (the landing page asks the person to go to the download page for it)
    assert NAME in download and f"Version {VERSION}" in download
    assert "12 December 2026" in download  # the release's own date
    assert f"{len(INSTALLER) / 1_000_000:.1f} MB" in download
    assert f"Get-FileHash .\\{NAME} -Algorithm SHA256" in download
    assert NAME in text_of(pages["guide"])
    # What was checked is what is on the page: the attestation stand-in was asked about the same bytes (twice: two statements).
    assert [s["sha256"] for s in w.gh.seen] == [sha, sha] and {s["size"] for s in w.gh.seen} == {len(INSTALLER)}
    # The token goes to GitHub's API and never to the storage a download is handed off to.
    assert {host for host, _ in w.github.authorized} == {"api.github.com", "storage.example.invalid"}
    assert all(sent == (host == "api.github.com") for host, sent in w.github.authorized) and w.github.unexpected == []
    # A fingerprint in no way tied to the bytes would not equal this one: the check can tell.
    assert sha256_of(OTHER) not in download


def test_the_page_is_built_from_the_one_verified_download(world):
    """The bytes hashed, attested and described are one download; a server that serves other bytes on a second request cannot
    change the page, and one that serves the other bytes first cannot get them past the check."""
    w = world()
    installer_asset = w.release["assets"][0]
    w.github.blobs[installer_asset["id"]] = lambda n: INSTALLER if n == 1 else OTHER  # the second fetch would be a swap
    w.build()
    assert w.github.fetches[installer_asset["id"]] == 1, "the installer was downloaded more than once"
    assert w.github.fetches[w.release["assets"][1]["id"]] == 1
    page = text_of((w.out / "download" / "index.html").read_text(encoding="utf-8"))
    assert sha256_of(INSTALLER) in page and sha256_of(OTHER) not in page
    assert len({s["path"] for s in w.gh.seen}) == 1 and w.gh.seen[0]["size"] == len(INSTALLER)
    assert not w.gh.seen[0]["path"].exists(), "the downloaded installer was left behind"
    assert (w.out / "release.json").exists() is False and not [p for p in w.out.rglob("*") if p.suffix == ".exe"]
    # The other order: the swapped bytes come first. Nothing fetches a second time to rescue the build.
    again = world()
    again.github.blobs[again.release["assets"][0]["id"]] = lambda n: OTHER if n == 1 else INSTALLER
    again.refused("differs from the digest")
    assert again.github.fetches[again.release["assets"][0]["id"]] == 1


def test_coming_soon_only_from_an_explicit_null(world, tmp_path):
    w = world(tag=None)
    summary = w.build(token=None)  # no network, no token: nothing is asked of GitHub
    assert summary["state"] == "coming-soon" and w.github.authorized == []
    pages = built_pages(w.out)
    download = text_of(pages["download"])
    assert "Coming soon" in download
    assert not re.search(r"\b[0-9a-f]{64}\b", download) and "releases/download" not in "".join(pages.values())
    assert not [t for t in tags_of(pages["download"]) if t[0] == "a" and "TranscriptShelf-Setup" in t[1].get("href", "")]
    assert re.search(r"\{\{|<!--", "".join(pages.values())) is None, "a placeholder or a template marker is left in a page"
    # Anything but exactly {"tag": null} (or a complete release) stops the build with no output.
    refusals = 0
    for label, content in {"empty object": "{}", "an empty tag": '{"tag": ""}', "the word null": '{"tag": "null"}',
                           "false": '{"tag": false}', "null with a digest": '{"tag": null, "sha256": "' + "0" * 64 + '"}',
                           "a second key": '{"tag": null, "note": 1}', "a list": "[]", "not json": "tag: null",
                           "empty file": "", "a tag only": '{"tag": "v0.2.0"}', "a digest only": '{"sha256": "' + "0" * 64 + '"}',
                           "a number": "5", "a repeated key": '{"tag": null, "tag": "v0.2.0"}'}.items():
        other = world(tag=None)
        other.write_release_json(content)
        other.refused("release.json")
        refusals += 1
    missing = world(tag=None)
    (missing.site / "release.json").unlink()
    missing.refused("release.json")
    unreadable = world(tag=None)
    (unreadable.site / "release.json").unlink()
    (unreadable.site / "release.json").mkdir()
    unreadable.refused("release.json")
    assert refusals == 13


def test_a_swapped_or_malformed_release_is_refused(world):
    refused = 0

    def check(label, fragment, change, token=TOKEN, **make):
        nonlocal refused
        w = world(**make)
        change(w)
        message = w.refused(fragment, token)
        assert message, label
        refused += 1

    other_sha = sha256_of(OTHER)
    first = lambda w: w.release["assets"][0]
    second = lambda w: w.release["assets"][1]
    sidecar_of = lambda w, text: w.github.blobs.__setitem__(second(w)["id"], lambda n, text=text: text.encode())

    # The control: nothing changed, so the same world builds (the refusals below are about the one thing each changes).
    assert world().build()["tag"] == TAG
    check("a sidecar for other bytes", "sidecar says", lambda w: sidecar_of(w, f"{other_sha}  {NAME}\n"))
    check("a hash that differs from release.json's", "differs from the digest", lambda w: w.write_release_json({"tag": TAG, "sha256": other_sha}))
    check("installer and sidecar swapped together", "differs from the digest", lambda w: (
        w.github.blobs.__setitem__(first(w)["id"], lambda n: OTHER), sidecar_of(w, f"{other_sha}  {NAME}\n")))
    for bad in ("0" * 63, "A" * 64, "g" * 64, " " + "0" * 64, "0" * 65, ""):
        check(f"release.json hash {bad[:6]!r}", "64 lowercase", lambda w, bad=bad: w.write_release_json({"tag": TAG, "sha256": bad}))
    check("a non-text hash", "64 lowercase", lambda w: w.write_release_json({"tag": TAG, "sha256": 7}))
    sha = sha256_of(INSTALLER)
    for label, text in {"capitals": f"{sha.upper()}  {NAME}\n", "one space": f"{sha} {NAME}\n", "a wrong file name": f"{sha}  Other.exe\n",
                        "the name of another version": f"{sha}  TranscriptShelf-Setup-0.2.1.exe\n", "a second line": f"{sha}  {NAME}\n{sha}  {NAME}\n",
                        "extra words": f"{sha}  {NAME} extra\n", "no name": f"{sha}\n", "empty": "", "a path": f"{sha}  .\\{NAME}\n"}.items():
        check(f"a sidecar with {label}", "sidecar", lambda w, text=text: sidecar_of(w, text))
    check("two installers", "assets", lambda w: w.github.add_asset(w.release, "TranscriptShelf-Setup-0.2.1.exe", INSTALLER))
    check("the same installer twice", "assets", lambda w: w.github.add_asset(w.release, NAME, INSTALLER))
    check("an extra file", "assets", lambda w: w.github.add_asset(w.release, "notes.txt", b"x"))
    check("a wrong tag: no such release", "no release", lambda w: w.write_release_json({"tag": "v0.3.0", "sha256": sha}))
    check("a tag of another shape", "release tag", lambda w: w.write_release_json({"tag": "v0.2.0-rc1", "sha256": sha}))
    check("a tag without v", "release tag", lambda w: w.write_release_json({"tag": "0.2.0", "sha256": sha}))
    check("a draft", "draft", lambda w: w.release.update(draft=True))
    check("a release that is not marked a draft either way", "draft", lambda w: w.release.pop("draft"))
    check("no publication date", "published", lambda w: w.release.update(published_at=None))
    check("a date of another shape", "published", lambda w: w.release.update(published_at="12/12/2026"))
    check("the sidecar is missing", "assets", lambda w: w.release["assets"].pop())
    check("the installer is missing", "assets", lambda w: w.release["assets"].pop(0))
    check("an upload that never finished", "uploaded", lambda w: first(w).update(state="starter"))
    check("two releases for the tag", "more than one", lambda w: w.github.add_release())
    check("a size that differs from the download", "size", lambda w: first(w).update(size=first(w)["size"] + 1))
    check("a digest that differs from the download", "digest", lambda w: first(w).update(digest=f"sha256:{other_sha}"))
    check("an attestation for another digest", "gh attestation verify failed", lambda w: setattr(w.gh, "attested", other_sha))
    check("a statement for another tag", "tag", lambda w: setattr(w.gh, "tag", "v0.1.9"))
    check("a statement for another commit", "sourceCommit", lambda w: setattr(w.gh, "source", "b" * 40))
    check("a tag that moved to another commit", "sourceCommit", lambda w: w.github.tag_at(TAG, "c" * 40))
    check("a tag that does not exist on GitHub", "not found", lambda w: w.github.tag_refs.clear())
    check("no token", "token", lambda w: None, token=None)
    check("GitHub unreachable", "could not reach", lambda w: w.github.unplug())
    assert refused == 42, refused
    # A pre-release counts as published; a published one with an annotated tag is read through to its commit.
    pre = world()
    pre.release.update(prerelease=True)
    assert pre.build()["tag"] == TAG
    annotated = world()
    annotated.github.tag_refs[TAG] = {"type": "tag", "sha": "d" * 40}
    annotated.github.tag_objects["d" * 40] = {"type": "commit", "sha": SOURCE}
    assert annotated.build()["source"] == SOURCE


# ---- the page offers the newest good release by itself: {"offer": "newest"} -------------------------------------------------------

NEWEST = {"offer": "newest"}


def newest_world(world, *tags: str, **make):
    """A world with no release named in release.json and one published release per tag (the same installer bytes for each, so
    the one attestation stand-in fits them all; ``gh.tag`` is the one the statement binds, set by the test), asking for the newest."""
    w = world(tag=None)
    for tag in tags:
        w.github.add_release(tag=tag, **make)
        w.github.tag_at(tag)
    w.write_release_json(NEWEST)
    return w


def asset_ids(release: dict) -> set[int]:
    return {asset["id"] for asset in release["assets"]}


def test_release_json_accepts_exactly_the_three_forms(tmp_path):
    def read(text: str):
        path = tmp_path / "release.json"
        path.write_text(text, encoding="utf-8", newline="\n")
        return sb().read_release(path)

    sha = sha256_of(INSTALLER)
    assert read('{"tag": null}') is None
    assert read(json.dumps({"tag": TAG, "sha256": sha})) == {"tag": TAG, "sha256": sha}
    assert read(json.dumps(NEWEST)) == NEWEST
    assert read('{"offer":   "newest"}\n') == NEWEST  # spacing and a final newline are not part of the form
    assert sb().read_release(SITE / "release.json") == NEWEST  # what the repository holds
    refused = 0
    for label, text in {
            "another word": '{"offer": "oldest"}', "capitals": '{"offer": "Newest"}', "a space after": '{"offer": "newest "}',
            "null": '{"offer": null}', "a list": '{"offer": ["newest"]}', "true": '{"offer": true}', "an empty word": '{"offer": ""}',
            "newest beside a tag": json.dumps({"offer": "newest", "tag": TAG}),
            "newest beside a tag and a digest": json.dumps({"offer": "newest", "tag": TAG, "sha256": sha}),
            "newest beside a digest": json.dumps({"offer": "newest", "sha256": sha}),
            "newest beside a null tag": '{"offer": "newest", "tag": null}',
            "newest and a note": '{"offer": "newest", "note": 1}', "a repeated key": '{"offer": "newest", "offer": "newest"}',
            "the key of another name": '{"offers": "newest"}', "newest as the tag": '{"tag": "newest"}',
            "newest under the tag key with a digest": json.dumps({"tag": "newest", "sha256": sha}),
            "a bare word": "newest", "an empty object": "{}", "a list of words": '["newest"]'}.items():
        with pytest.raises(guard().Refused) as caught:
            read(text)
        message = str(caught.value)
        assert "release.json" in message, label
        refused += 1
        # A shape that is none of the three says what the three are. (Text that is not JSON, or repeats a key, says that; a tag
        # form with a wrong value says what is wrong with the value.)
        if label not in ("a repeated key", "a bare word", "newest under the tag key with a digest"):
            assert '{"tag": null}' in message and '{"offer": "newest"}' in message and '"sha256"' in message, (label, message)
    assert refused == 19
    for label, text in {"empty file": "", "not json": "offer: newest"}.items():
        with pytest.raises(guard().Refused):
            read(text)
        refused += 1
    assert refused == 21


def test_newest_picks_the_highest_version_not_the_latest_date(world):
    """0.10.0 is higher than 0.9.0 (as text it is lower), and a release published later is not the newer one if its number is lower."""
    w = world(tag=None)
    chosen = None
    for tag, when in (("v0.9.0", "2026-12-15T10:00:00Z"), ("v0.10.0", "2026-12-01T08:00:00Z"), ("v0.3.0", "2026-12-20T07:00:00Z")):
        release = w.github.add_release(tag=tag, published_at=when)
        w.github.tag_at(tag)
        chosen = release if tag == "v0.10.0" else chosen
    w.write_release_json(NEWEST)
    w.gh.tag = "v0.10.0"
    summary = w.build()
    assert summary["tag"] == "v0.10.0" and summary["version"] == "0.10.0" and summary["state"] == "released"
    download = text_of((w.out / "download" / "index.html").read_text(encoding="utf-8"))
    assert "Version 0.10.0" in download and "1 December 2026" in download and "Version 0.9.0" not in download
    assert "releases/download/v0.10.0/TranscriptShelf-Setup-0.10.0.exe" in (w.out / "download" / "index.html").read_text(encoding="utf-8")
    assert set(w.github.fetches) == asset_ids(chosen), "a release other than the highest was downloaded"
    assert w.github.unexpected == []
    # The same world, the other way round in the list (a listing's order is GitHub's to choose): the same release.
    w.github.releases.reverse()
    assert w.build()["tag"] == "v0.10.0"


def test_newest_never_offers_a_draft_or_a_withdrawn_release(world):
    w = newest_world(world)
    withdrawn = "Withdrawn: this version crashes when it starts.\n\nSee the changelog."
    skipped = {
        "a draft": w.github.add_release(tag="v0.8.0", draft=True),
        "a release that does not say whether it is a draft": w.github.add_release(tag="v0.7.0"),
        "a withdrawn pre-release": w.github.add_release(tag="v0.6.0", prerelease=True),
        "a withdrawn release marked in a quote": w.github.add_release(tag="v0.5.5", prerelease=True),
        "a published release of another tag shape": w.github.add_release(tag="v0.5.0-rc1"),
    }
    skipped["a release that does not say whether it is a draft"].pop("draft")
    skipped["a withdrawn pre-release"]["body"] = withdrawn
    skipped["a withdrawn release marked in a quote"]["body"] = "> **Withdrawn** after the first report\n"
    good = w.github.add_release(tag="v0.4.0", prerelease=True)  # a pre-release is published, and not withdrawn
    older = w.github.add_release(tag="v0.3.0")
    for tag in ("v0.8.0", "v0.7.0", "v0.6.0", "v0.5.5", "v0.5.0-rc1", "v0.4.0", "v0.3.0"):
        w.github.tag_at(tag)
    good["body"] = "A release note that mentions the word withdrawn in the middle of a sentence is not a withdrawal.\n"
    w.gh.tag = "v0.4.0"
    assert w.build()["tag"] == "v0.4.0"
    assert set(w.github.fetches) == asset_ids(good), "only the one offered is downloaded"
    pages = "".join(built_pages(w.out).values())
    assert all(f"0.{minor}" not in pages for minor in ("8.0", "7.0", "6.0", "5.5", "5.0-rc1")) and len(skipped) == 5
    # Marked withdrawn, it steps down to the next good one by itself; unmarked again, it is the one offered.
    good["body"] = "- Withdrawn, use 0.3.0 instead\n"
    w.gh.tag = "v0.3.0"
    assert w.build()["tag"] == "v0.3.0" and asset_ids(older) <= set(w.github.fetches)
    good["body"] = ""
    w.gh.tag = "v0.4.0"
    assert w.build()["tag"] == "v0.4.0"


def test_newest_with_no_good_release_is_refused(world, capsys):
    """Never "coming soon" by accident: nothing good to offer stops the build, with no output and nothing downloaded."""
    made_draft = lambda w: w.github.add_release(tag="v0.2.0", draft=True)
    cases = {
        "no release at all": lambda w: None,
        "only a draft": made_draft,
        "only a withdrawn release": lambda w: w.github.add_release(tag="v0.2.0", prerelease=True).update(body="Withdrawn: it fails."),
        "only a release whose tag is not plain": lambda w: w.github.add_release(tag="v0.2.0-rc1"),
        "only a tag without its v": lambda w: w.github.add_release(tag="0.2.0"),
        "only a release that does not say whether it is a draft": lambda w: w.github.add_release(tag="v0.2.0").pop("draft"),
    }
    for label, make in cases.items():
        w = newest_world(world)
        make(w)
        message = w.refused("no published release")
        assert "newest" in message, label
        assert w.github.fetches == {} and w.github.unexpected == [], label
    assert len(cases) == 6
    # The command says so and exits 1; it is not the "coming soon" build (exit 0).
    w = newest_world(world)
    argv = ["--site", str(w.site), "--out", str(w.out)]
    assert sb().main(argv, env={"GITHUB_TOKEN": TOKEN}, transport=w.github.transport(), run_gh=w.gh) == 1
    seen = capsys.readouterr()
    assert "no published release" in seen.err and "coming soon" not in seen.err.lower() + seen.out.lower() and not w.out.exists()
    # The control: one good release in the same world builds, so each refusal above is about the missing release.
    w.github.add_release(tag="v0.2.0")
    w.github.tag_at("v0.2.0")
    assert w.build()["tag"] == "v0.2.0"


def test_newest_refuses_a_release_this_workflow_did_not_sign(world):
    """An upload by anyone else, or by another workflow, is not offered, and the page does not fall back to an older release."""
    def signed_by(change):
        def wrapped(w):
            real = w.gh

            def run_gh(args):
                done = real(args)
                if done.returncode == 0:
                    found = json.loads(done.stdout)
                    for entry in found:
                        change(entry["verificationResult"]["signature"]["certificate"])
                    return subprocess.CompletedProcess(args, 0, json.dumps(found), "")
                return done
            w.gh = run_gh
        return wrapped

    def swapped_with_everything_it_trusts(w):
        """The attacker's file with its own sidecar and its own digest on GitHub: the first three checks agree, and only the
        statement signed by release.yml can tell."""
        release = w.github.releases[-1]
        installer, sidecar = release["assets"]
        line = f"{sha256_of(OTHER)}  {installer['name']}\n".encode()
        w.github.blobs[installer["id"]] = lambda n: OTHER
        installer.update(size=len(OTHER), digest=f"sha256:{sha256_of(OTHER)}")
        w.github.blobs[sidecar["id"]] = lambda n: line
        sidecar.update(size=len(line), digest=f"sha256:{sha256_of(line)}")

    cases = {
        "no attestation for the file": ("gh attestation verify failed", lambda w: setattr(w.gh, "attested", sha256_of(OTHER))),
        "a file swapped together with its sidecar and GitHub's digest": ("gh attestation verify failed", swapped_with_everything_it_trusts),
        "another workflow's signature": ("signer workflow", signed_by(lambda c: c.update(
            buildSignerURI=f"https://github.com/{REPOSITORY}/.github/workflows/other.yml@refs/heads/main"))),
        "another repository's workflow": ("signer workflow", signed_by(lambda c: c.update(
            buildSignerURI="https://github.com/MU-other/MU-repo/.github/workflows/release.yml@refs/heads/main"))),
        "a branch other than main": ("ref", signed_by(lambda c: c.update(sourceRepositoryRef="refs/heads/other"))),
        "a trigger other than a start by hand": ("triggered by", signed_by(lambda c: c.update(githubWorkflowTrigger="push"))),
        "a runner of its own": ("runner", signed_by(lambda c: c.update(runnerEnvironment="self-hosted"))),
        "a statement for another tag": ("tag", lambda w: setattr(w.gh, "tag", "v0.2.0")),
        "a statement for another commit": ("sourceCommit", lambda w: setattr(w.gh, "source", "b" * 40)),
        "a tag moved to another commit": ("sourceCommit", lambda w: w.github.tag_at("v0.3.0", "c" * 40)),
    }
    for label, (fragment, change) in cases.items():
        w = newest_world(world, "v0.2.0", "v0.3.0")  # the older release is good in every respect
        w.gh.tag = "v0.3.0"
        change(w)
        w.refused(fragment)
        assert not (asset_ids(w.github.releases[0]) & set(w.github.fetches)), f"{label}: the page fell back to the older release"
    assert len(cases) == 10
    # The control: the same two releases, unchanged, offer the higher one.
    w = newest_world(world, "v0.2.0", "v0.3.0")
    w.gh.tag = "v0.3.0"
    assert w.build()["tag"] == "v0.3.0"


def test_newest_runs_every_check_a_named_release_gets(world, monkeypatch):
    """The same faults, in a world named by tag and in one that asks for the newest: both refuse, with no output. Newest has no
    second path: it hands ``fetch_release`` the tag and GitHub's own digest, and that is all it does differently."""
    calls = []
    real_fetch = sb().fetch_release

    def spy(api, tag, sha256, run_gh, work, repository=sb().REPOSITORY):
        calls.append((tag, sha256))
        return real_fetch(api, tag, sha256, run_gh, work, repository)

    monkeypatch.setattr(sb(), "fetch_release", spy)
    other_sha = sha256_of(OTHER)
    sha = sha256_of(INSTALLER)
    first = lambda w: w.release["assets"][0]
    second = lambda w: w.release["assets"][1]
    sidecar_of = lambda w, text: w.github.blobs.__setitem__(second(w)["id"], lambda n, text=text: text.encode())
    # (fragment when named, fragment when newest, the fault). A draft and a missing installer are found sooner when the page picks.
    faults = {
        "a sidecar for other bytes": ("sidecar says", "sidecar says", lambda w: sidecar_of(w, f"{other_sha}  {NAME}\n")),
        "a sidecar with capitals": ("sidecar", "sidecar", lambda w: sidecar_of(w, f"{sha.upper()}  {NAME}\n")),
        "a sidecar of another name": ("sidecar", "sidecar", lambda w: sidecar_of(w, f"{sha}  Other.exe\n")),
        "installer and sidecar swapped together": ("differs from the digest", "differs from the digest", lambda w: (
            w.github.blobs.__setitem__(first(w)["id"], lambda n: OTHER), sidecar_of(w, f"{other_sha}  {NAME}\n"))),
        "two installers": ("assets", "assets", lambda w: w.github.add_asset(w.release, "TranscriptShelf-Setup-0.2.1.exe", INSTALLER)),
        "an extra file": ("assets", "assets", lambda w: w.github.add_asset(w.release, "notes.txt", b"x")),
        "a draft": ("draft", "no published release", lambda w: w.release.update(draft=True)),
        "no publication date": ("published", "published", lambda w: w.release.update(published_at=None)),
        "a date of another shape": ("published", "published", lambda w: w.release.update(published_at="12/12/2026")),
        "the sidecar is missing": ("assets", "assets", lambda w: w.release["assets"].pop()),
        "the installer is missing": ("assets", "digest", lambda w: w.release["assets"].pop(0)),
        "an upload that never finished": ("uploaded", "uploaded", lambda w: first(w).update(state="starter")),
        "two releases for the tag": ("more than one", "more than one", lambda w: w.github.add_release()),
        "a size that differs from the download": ("size", "size", lambda w: first(w).update(size=first(w)["size"] + 1)),
        "a digest that differs from the download": ("digest", "digest", lambda w: first(w).update(digest=f"sha256:{other_sha}")),
        "an attestation for another digest": ("gh attestation verify failed",) * 2 + (lambda w: setattr(w.gh, "attested", other_sha),),
        "a statement for another tag": ("tag", "tag", lambda w: setattr(w.gh, "tag", "v0.1.9")),
        "a statement for another commit": ("sourceCommit", "sourceCommit", lambda w: setattr(w.gh, "source", "b" * 40)),
        "a tag that moved to another commit": ("sourceCommit", "sourceCommit", lambda w: w.github.tag_at(TAG, "c" * 40)),
        "a tag that does not exist on GitHub": ("not found", "not found", lambda w: w.github.tag_refs.clear()),
        "GitHub unreachable": ("could not reach", "could not reach", lambda w: w.github.unplug()),
    }
    refused = 0
    for label, (named, asked, change) in faults.items():
        for form, fragment in (("named", named), ("newest", asked)):
            w = world()
            if form == "newest":
                w.write_release_json(NEWEST)
            change(w)
            w.refused(fragment)
            refused += 1
    no_token = world()
    no_token.write_release_json(NEWEST)
    no_token.refused("token", token=None)
    assert refused == 2 * len(faults) == 42
    # Newest needs GitHub's digest, as it is the only value there is to hold the download to; a named release has release.json's.
    undigested = world()
    undigested.write_release_json(NEWEST)
    first(undigested).pop("digest")
    undigested.refused("digest")
    named_without = world()
    first(named_without).pop("digest")
    assert named_without.build()["tag"] == TAG
    # Unchanged, both forms build the same page byte for byte, and newest got there through fetch_release with GitHub's digest.
    calls.clear()
    named, newest = world(), world()
    newest.write_release_json(NEWEST)
    assert named.build()["tag"] == newest.build()["tag"] == TAG
    assert calls == [(TAG, sha), (TAG, sha)] and newest.github.unexpected == named.github.unexpected == []

    def files(w):
        return {p.relative_to(w.out).as_posix(): p.read_bytes() for p in w.out.rglob("*") if p.is_file()}

    assert files(named) == files(newest) and len(files(named)) >= 15
    assert [s["sha256"] for s in newest.gh.seen] == [sha, sha] and len({s["path"] for s in newest.gh.seen}) == 1


def test_a_named_release_still_builds_as_before(world):
    """A tag and digest in release.json hold the page on that release, though a higher one is published; the same world asking for
    the newest builds the higher one. Coming soon still needs nothing."""
    w = world()
    higher = w.github.add_release(tag="v0.3.0")
    w.github.tag_at("v0.3.0")
    summary = w.build()
    assert summary["tag"] == TAG and summary["state"] == "released" and "Version 0.2.0" in text_of(
        (w.out / "download" / "index.html").read_text(encoding="utf-8"))
    assert not (asset_ids(higher) & set(w.github.fetches)), "a named release must not look at the others"
    w.write_release_json({"tag": TAG, "sha256": sha256_of(OTHER)})
    w.refused("differs from the digest")
    w.write_release_json(NEWEST)
    w.gh.tag = "v0.3.0"
    assert w.build()["tag"] == "v0.3.0"
    soon = world(tag=None)
    assert soon.build(token=None)["state"] == "coming-soon" and soon.github.authorized == []


def test_the_build_refuses_a_site_that_runs_or_loads_anything_from_elsewhere(world):
    """The build's own gate, on the source pages: each planted fault stops it, with nothing written."""
    planted = {
        "a script": ("index.html", "</body>", '<script>alert(1)</script></body>'),
        "a script file": ("index.html", "</body>", '<script src="/x.js"></script></body>'),
        "an on-handler": ("index.html", "<a class=\"skip\"", '<a onclick="x()" class="skip"'),
        "javascript:": ("index.html", "<a class=\"skip\" href=\"#main\"", '<a class="skip" href="javascript:alert(1)"'),
        "an outside image": ("index.html", "</main>", '<img src="https://example.invalid/a.png" alt=""></main>'),
        "a protocol-relative image": ("index.html", "</main>", '<img src="//example.invalid/a.png" alt=""></main>'),
        "an outside srcset": ("index.html", "</main>", '<img src="/shots/read-dark.png" srcset="https://example.invalid/a.png 2x" alt=""></main>'),
        "an outside stylesheet": ("index.html", "</head>", '<link rel="stylesheet" href="https://example.invalid/a.css"></head>'),
        "a canonical link to another site": ("index.html", "</head>", '<link rel="canonical" href="https://example.invalid/"></head>'),
        "a canonical link to a page the site does not have": ("index.html", "</head>", f'<link rel="canonical" href="{SITE_URL}/nowhere/"></head>'),
        "a preload": ("index.html", "</head>", '<link rel="preload" href="/fonts/IBMPlexSans-Regular.ttf" as="font"></head>'),
        "a preconnect": ("index.html", "</head>", '<link rel="preconnect" href="https://example.invalid"></head>'),
        "an inline style element": ("index.html", "</head>", '<style>body{color:red}</style></head>'),
        "an inline style attribute": ("index.html", "<main id=\"main\">", '<main id="main" style="color:red">'),
        "an iframe": ("index.html", "</main>", '<iframe src="/x"></iframe></main>'),
        "a form": ("index.html", "</main>", '<form action="/x"></form></main>'),
        "a refresh": ("index.html", "</head>", '<meta http-equiv="refresh" content="0;url=https://example.invalid"></head>'),
        "an outside font": ("styles.css", "/* ---------- Base", '@font-face { font-family: X; src: url("https://example.invalid/x.woff2"); }\n/* ---------- Base'),
        "an @import": ("styles.css", "/* ---------- Base", '@import "/other.css";\n/* ---------- Base'),
        "a protocol-relative url()": ("styles.css", "/* ---------- Base", 'a { background: url(//example.invalid/x.png); }\n/* ---------- Base'),
        "a data: url()": ("styles.css", "/* ---------- Base", 'a { background: url("data:image/png;base64,AAAA"); }\n/* ---------- Base'),
        "a script file in the site": ("app.js", None, "alert(1)"),
        "a file of a kind the site does not hold": ("page.php", None, "<?php ?>"),
        # XML is an active kind of file (a stylesheet instruction, an XHTML script element), so the build publishes one XML file
        # only, the sitemap at the site's root, and reads it: nothing but urlset, url and loc, each loc one of the three pages.
        "an XML file at the root": ("feed.xml", None, "<rss/>"),
        "an XML file in a folder": ("guide/x.xml", None, "<a/>"),
        "a sitemap in a folder": ("guide/sitemap.xml", None, SITEMAP_TEXT),
        "a sitemap with a lastmod": ("sitemap.xml", "</url>", "<lastmod>2026-12-09</lastmod></url>"),
        "a sitemap with a stylesheet instruction": ("sitemap.xml", "<urlset", '<?xml-stylesheet type="text/xsl" href="/x.xsl"?>\n<urlset'),
        "a sitemap with an XHTML script element": ("sitemap.xml", "</urlset>", '<x:script xmlns:x="http://www.w3.org/1999/xhtml"/></urlset>'),
        "a sitemap with a type declaration": ("sitemap.xml", "<urlset", '<!DOCTYPE urlset [<!ENTITY a "b">]>\n<urlset'),
        "a sitemap with an attribute on a url": ("sitemap.xml", "<url>", '<url id="1">'),
        "a sitemap that lists another site": ("sitemap.xml", f"{SITE_URL}/guide/", "https://example.invalid/guide/"),
        "a sitemap that is not XML": ("sitemap.xml", "</urlset>", ""),
        "a sitemap with a page listed twice": ("sitemap.xml", f"<url><loc>{SITE_URL}/</loc></url>", f"<url><loc>{SITE_URL}/</loc></url><url><loc>{SITE_URL}/</loc></url>"),
        "a sitemap with nothing listed": ("sitemap.xml", None, '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"/>'),
    }
    for label, (name, marker, replacement) in planted.items():
        w = world()
        target = w.site / name
        if marker is None:
            target.write_text(replacement, encoding="utf-8")
        else:
            text = target.read_text(encoding="utf-8")
            assert marker in text, (label, marker)
            target.write_text(text.replace(marker, replacement, 1), encoding="utf-8", newline="\n")
        w.refused("site")
    assert len(planted) == 35
    # Unplanted, the same copy builds, so each refusal above is about its one fault.
    assert world().build()["tag"] == TAG


def test_the_build_writes_nothing_until_everything_passed_and_replaces_an_older_output(world):
    w = world()
    w.out.mkdir(parents=True)
    (w.out / "index.html").write_text("an older build", encoding="utf-8")
    (w.out / "stale.html").write_text("older", encoding="utf-8")
    w.build()
    assert not (w.out / "stale.html").exists() and (w.out / "index.html").is_file()
    assert [p.name for p in w.out.parent.iterdir()] == ["site"], "a temporary folder was left beside the output"
    assert sorted(p.relative_to(w.out).as_posix() for p in w.out.rglob("*") if p.is_file()) == sorted(
        p.relative_to(w.site).as_posix() for p in w.site.rglob("*")
        if p.is_file() and p.name not in ("release.json", "package.json", "package-lock.json"))
    # The deploy tool's two files (Task 8) sit in site/ beside release.json, are read by the upload job only, and are never published.
    assert (w.site / "package.json").is_file() and (w.site / "package-lock.json").is_file()
    assert not (w.out / "package.json").exists() and not (w.out / "package-lock.json").exists()
    # The files are the source's, byte for byte, apart from the filled pages.
    for path in w.site.rglob("*"):
        if path.is_file() and path.suffix not in (".html", ".json"):
            assert (w.out / path.relative_to(w.site)).read_bytes() == path.read_bytes(), path


def test_the_build_removes_only_a_folder_that_looks_like_an_earlier_build(world, tmp_path):
    """A wrong --out must never delete anything else: the site itself, a folder around it or inside it, or any folder that holds
    files and no index.html."""
    w = world(tag=None)
    precious = tmp_path / "precious"
    precious.mkdir()
    (precious / "notes.txt").write_text("keep me", encoding="utf-8")
    refusals = 0
    for label, target in {"the site itself": w.site, "a folder inside the site": w.site / "fonts", "the folder holding the site": w.site.parent,
                          "a folder of other files": precious}.items():
        before = sorted(p.relative_to(target).as_posix() for p in target.rglob("*")) if target.exists() else []
        with pytest.raises(guard().Refused):
            sb().build(w.site, target, run_gh=w.gh)
        after = sorted(p.relative_to(target).as_posix() for p in target.rglob("*")) if target.exists() else []
        assert before == after and before, label  # nothing was deleted or added, and there was something to lose
        refusals += 1
    assert refusals == 4 and (precious / "notes.txt").read_text(encoding="utf-8") == "keep me"
    empty = tmp_path / "empty"
    empty.mkdir()
    assert sb().build(w.site, empty)["state"] == "coming-soon" and (empty / "index.html").is_file()


def test_the_build_command_reads_its_token_from_the_environment_and_says_why_it_refused(world, capsys):
    w = world()
    argv = ["--site", str(w.site), "--out", str(w.out)]
    assert sb().main(argv, env={"GITHUB_TOKEN": TOKEN}, transport=w.github.transport(), run_gh=w.gh) == 0
    assert "built" in capsys.readouterr().out and (w.out / "index.html").is_file()
    w.write_release_json({"tag": TAG, "sha256": sha256_of(OTHER)})
    assert sb().main(argv, env={"GITHUB_TOKEN": TOKEN}, transport=w.github.transport(), run_gh=w.gh) == 1
    seen = capsys.readouterr()
    assert "differs from the digest" in seen.err and TOKEN not in seen.err + seen.out and not w.out.exists()
    assert sb().main(argv, env={}, transport=w.github.transport(), run_gh=w.gh) == 1  # a release but no token
    assert sb().main(["--nonsense"], env={}) == 2


def test_the_build_runs_as_a_program_from_any_folder(tmp_path):
    out = tmp_path / "out"
    done = subprocess.run([sys.executable, "-I", str(SCRIPTS / "site_build.py"), "--site", str(coming_soon_copy(tmp_path)), "--out", str(out)],
                          cwd=tmp_path, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    assert done.returncode == 0, done.stderr
    assert (out / "download" / "index.html").is_file() and "Coming soon" in text_of((out / "download" / "index.html").read_text(encoding="utf-8"))


# =============================================================================================================================
# The pages, built.
# =============================================================================================================================

@pytest.fixture(scope="module")
def soon_site(tmp_path_factory):
    """The committed pages, built with the download shown as "coming soon"."""
    tmp = tmp_path_factory.mktemp("soon")
    out = tmp / "site"
    sb().build(coming_soon_copy(tmp), out)
    return out


@pytest.fixture(scope="module")
def released_site(tmp_path_factory):
    """The same pages with a release filled in from the local stand-in for GitHub."""
    tmp = tmp_path_factory.mktemp("released")
    w = World(tmp)
    try:
        w.build()
    finally:
        w.close()
    return w.out


def test_the_site_holds_only_the_files_the_pages_need():
    names = sorted(p.relative_to(SITE).as_posix() for p in SITE.rglob("*") if p.is_file())
    assert names == sorted([
        "404.html", "_headers", "download/index.html", "favicon.svg", "film/LICENCE.txt", "film/cover-1.png", "film/share-1.png",
        "film/two-fridays-1.mp4", "fonts/IBMPlexMono-Medium.ttf", "fonts/IBMPlexMono-Regular.ttf",
        "fonts/IBMPlexSans-Medium.ttf", "fonts/IBMPlexSans-Regular.ttf", "fonts/OFL.txt", "guide/index.html", "index.html",
        "package-lock.json", "package.json", "release.json", "robots.txt", "shots/board-dark.png", "shots/board-light.png", "shots/read-dark.png",
        "shots/read-light.png", "shots/setup-dark.png", "sitemap.xml", "styles.css"]), names
    fonts = ROOT / "src" / "transcript_shelf" / "fonts"
    for font in (SITE / "fonts").iterdir():
        assert font.read_bytes() == (fonts / font.name).read_bytes(), f"{font.name} is not the app's own file"
    assert "SIL OPEN FONT LICENSE" in (SITE / "fonts" / "OFL.txt").read_text(encoding="utf-8").upper()


@pytest.mark.parametrize("state", ["soon", "released"])
def test_site_loads_nothing_from_elsewhere_in_the_files(state, soon_site, released_site):
    out = soon_site if state == "soon" else released_site
    html_files = [p for p in page_files(out) if p.suffix == ".html"]
    css_files = [p for p in page_files(out) if p.suffix == ".css"]
    assert len(html_files) == 4 and len(css_files) == 1
    for path in html_files:
        assert reaches_elsewhere(path.read_text(encoding="utf-8")) == [], path.name
    for path in css_files:
        css = path.read_text(encoding="utf-8")
        assert css_reaches_elsewhere(css) == [] and css.count("url(") == 4, "the stylesheet loads its four font files and nothing else"
    # The source files too (the build refuses a fault, but the committed pages must hold none to begin with).
    for path in (SITE / "index.html", SITE / "download" / "index.html", SITE / "guide" / "index.html", SITE / "404.html"):
        assert reaches_elsewhere(path.read_text(encoding="utf-8")) == [], path
    # The checks above can fail: each fault is found by them.
    for planted, expect in [("<script>x</script>", "<script>"), ('<img src="https://example.invalid/a.png">', "src="),
                            ('<img src="//example.invalid/a.png">', "src="), ('<img srcset="https://example.invalid/a.png 2x">', "srcset="),
                            ('<link rel="preload" href="/x">', "preload"), ('<a onclick="x()">', "onclick"),
                            ('<link rel="stylesheet" href="https://example.invalid/a.css">', "href="),
                            ('<a href="javascript:x()">', "javascript:"), ('<p style="color:red">', "style="),
                            ('<link rel="canonical" href="https://example.invalid/">', "canonical"),
                            (f'<link rel="canonical" href="{SITE_URL}/other/">', "canonical"),
                            ('<video autoplay controls preload="none" poster="/film/cover-1.png"></video>', "<video>"),
                            ('<video controls preload="auto" poster="/film/cover-1.png"></video>', "<video>"),
                            ('<source src="https://example.invalid/f.mp4" type="video/mp4">', "<source"),
                            ('<source src="/film/other.mp4" type="video/mp4">', "<source"),
                            ('<meta property="og:image" content="https://example.invalid/x.png">', "<meta content")]:
        assert expect in " ".join(reaches_elsewhere(f"<html><body>{planted}</body></html>")), planted
    # The count: a second video, a second source, a video with no source and a source with no video are each found, though each is correct alone.
    shape = ('<video controls preload="none" poster="/film/cover-1.png"><source src="/film/two-fridays-1.mp4" type="video/mp4"></video>')
    source = '<source src="/film/two-fridays-1.mp4" type="video/mp4">'
    video = '<video controls preload="none" poster="/film/cover-1.png">'
    for label, planted in {"a second video with its source": shape + shape, "a second source": shape.replace("</video>", source + "</video>"),
                           "a video with no source": video + "</video>", "a source with no video": source}.items():
        assert any("<source src>" in problem for problem in reaches_elsewhere(f"<html><body>{planted}</body></html>")), label
    assert reaches_elsewhere(f"<html><body>{shape}</body></html>") == [] and reaches_elsewhere("<html><body><p>none</p></body></html>") == []
    # The film as the page holds it, and the share tags with the site's own addresses, are not faults.
    assert reaches_elsewhere('<html><body><video controls preload="none" poster="/film/cover-1.png"><source src="/film/two-fridays-1.mp4" '
                             f'type="video/mp4"></video><meta property="og:image" content="{SHARE_URL}"></body></html>') == []
    assert reaches_elsewhere(f'<html><head><link rel="canonical" href="{SITE_URL}/guide/"></head></html>') == []  # the site's own page is not a fault
    for planted in ('@import "x.css";', "a{background:url(https://example.invalid/x.png)}", "a{background:url(//example.invalid/x)}"):
        assert css_reaches_elsewhere(planted), planted
    assert reaches_elsewhere('<html><body><a href="https://github.com/x">y</a><img src="/shots/a.png"></body></html>') == []
    with pytest.raises(AssertionError):
        reaches_elsewhere("no page here")


def test_site_headers_are_exact():
    text = (SITE / "_headers").read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    assert lines[0] == "/*", "the headers are not for every path"
    parsed = {}
    for line in lines[1:]:
        assert line.startswith("  ") and not line.startswith("   "), line
        name, _, value = line.strip().partition(": ")
        assert name not in parsed, f"{name} is set twice"
        parsed[name] = value
    assert parsed == HEADERS
    assert list(parsed) == list(HEADERS), "the order of the headers changed"
    assert "\r" not in text and "unsafe" not in text and "*." not in text
    # The check can fail: a looser policy, a missing header and a header for one path only are each caught.
    assert {**HEADERS, "Content-Security-Policy": HEADERS["Content-Security-Policy"] + " script-src 'self'"} != parsed
    assert {k: v for k, v in HEADERS.items() if k != "Referrer-Policy"} != parsed


DRAWN = {"index": DESIGN / "index.html", "download": DESIGN / "download" / "index.html", "guide": DESIGN / "guide" / "index.html",
         "not-found": DESIGN / "404.html"}

# What each page says, from the approved design (docs/design/2026-12-05-download-page-design.md and its drawing), word for word.
SAID = {
    "index": [
        "From your phone or your laptop, into text notes.",
        "Early preview: unsigned. Windows will warn you.",
        "Go to the download page",
        "Three things to know",
        "Filed for you", "Transcribed on your laptop", "Free and open source",
        "Share from your phone or paste a link, and the transcript is filed for you.",
        "The transcribing runs on your own laptop: your videos and notes are never sent to the app's maker or any service, unless you choose to back up your notes to your own GitHub.",
        "It needs no graphics card or Git, and there's nothing to sign up for to paste links or drop files; sharing from the phone uses your own free GitHub account.",
        "Start on your laptop", "Start on your phone", "Both meet on your laptop",
        "The route never passes through a server of the app's maker, because there isn't one",
        "Every place the app contacts",
        "YouTube, TikTok, Instagram, Facebook, X and the others yt-dlp reads: to download that video, or to read that X post.",
        "Only for an X post, with or without a video, to read its words.",
        "The app's own call: only for a link that leads to an X Article, to read its text, with no account. yt-dlp asks the same address about any X link.",
        "There is no server run by the app's maker, no analytics counting how you use it, and no account to sign up for to paste links or drop files.",
        "For personal study of videos you're allowed to watch, keeping to each site's rules.",
        "Windows only.",
    ],
    "download": [
        "Early preview: unsigned. Windows will warn you, so read the first stop before you press the button.",
        "What Windows will show, and why",
        "This preview isn't signed yet, so Windows doesn't recognise it.",
        "Most PCs: SmartScreen's blue box",
        "Windows protected your PC", "More info", "Run anyway",
        "Smart App Control on, or a work PC that blocks unsigned apps",
        "It will not run, and there is no way past it, so wait for the signed release rather than trying to work around it.",
        "Tested on Windows 11, 64-bit, x64",
        "Windows 11, 64-bit (x64), tested. Windows 10 is expected to work, untested.",
        "About 4 GB free while setting up.",
        "For setup and for downloading videos.",
        "Optional; an NVIDIA card makes it faster.",
        "Optional, only for the study library.",
        "Not needed, because it installs for you only.",
        "Check the fingerprint",
        "The fingerprint shows the file is the one that was released, unchanged.",
        "If it doesn't match, stop: don't run it.",
        "Then run the installer",
        "What happens to your transcripts",
        "Nothing of yours is touched; you pick a folder at first setup.",
        "Your settings, the line of waiting videos, the phone key, the speech engine and your transcripts all stay.",
        "Removes the program, its working folder's own files and the phone key, but never your transcripts folder.",
        "More about this release",
    ],
    "guide": [
        "From download to first transcript, stop by stop",
        "Download it and check the fingerprint",
        "Run the installer past the warning",
        "First setup",
        "Paste a first link, or drop a file, and read it",
        "The phone", "Optional",
        "Uninstalling, and what stays",
        "This early preview is unsigned, so Windows warns you first.",
        "If it doesn't match, stop: don't run it.",
        "it will not run and there is no way past it, so stop here and wait for the signed release.",
        "3 of 3 needed steps done",
        "Uninstalling removes the program, its working folder's own files and the phone key.",
    ],
    "not-found": [
        "Page not found: this stop isn't on the line",
        "The page you asked for doesn't exist here or has moved, so pick the route up again from either stop below.",
        "Back to the home page", "Go to the download page",
    ],
}

# The official-source line is not in the approved drawing (it has none; the build added it, and the wording goes to Ariel), so it is
# pinned here word for word against the built page only, for each state.
OFFICIAL = {
    "soon": "This is the official download page. The first release isn't published yet; when it is, the installer will be on the "
            "project's GitHub releases page and nowhere else.",
    "released": "This is the official download page. The button goes straight to this release on the project's GitHub page, and the "
                "fingerprint below was checked against that file, and against its build record on GitHub, when this page was built.",
}


@pytest.mark.parametrize("state", ["soon", "released"])
def test_the_official_source_line_is_pinned_word_for_word(state, soon_site, released_site):
    out = soon_site if state == "soon" else released_site
    download = text_of(built_pages(out)["download"])
    assert OFFICIAL[state] in download
    other = "released" if state == "soon" else "soon"
    assert OFFICIAL[other] not in download  # each state says its own sentence only
    assert text_of(DRAWN["download"].read_text(encoding="utf-8")).count("official") == 0  # the drawing has none
    assert OFFICIAL[state].replace("official", "unofficial") not in download  # a one-word change is not the same sentence


@pytest.mark.parametrize("state", ["soon", "released"])
def test_pages_say_what_the_design_says(state, soon_site, released_site):
    out = soon_site if state == "soon" else released_site
    pages = {key: text_of(html) for key, html in built_pages(out).items()}
    drawn = {key: text_of(path.read_text(encoding="utf-8")) for key, path in DRAWN.items()}
    checked = 0
    for key, lines in SAID.items():
        for line in lines:
            assert line in pages[key], (key, line)
            assert line in drawn[key], f"{line!r} is not in the approved drawing of {key}"
            checked += 1
    assert checked == sum(len(v) for v in SAID.values()) and checked >= 60
    # Five stops, each said once; the table of places lists the twelve the design names.
    landing = built_pages(out)["index"]
    rows = re.findall(r'<th scope="row">', landing)
    assert len(rows) == 12, len(rows)
    for place in ("YouTube, TikTok, Instagram, Facebook, X", "publish.x.com", "X itself api.x.com", "pypi.org",
                  "files.pythonhosted.org", "huggingface.co", "developer.download.nvidia.com", "Check for a new version",
                  "your own backup repository"):
        assert place in pages["index"], place
    # The line the design's drawing marked as a made-up sample is gone, and so is a claim the page cannot back.
    for text in pages.values():
        assert "Sample version" not in text and "(sample)" not in text and "sample for this drawing" not in text
    # The drawn phone and paste box are pictures with a label, and every picture has a description. (They are the two: the third,
    # the old film's cover, went when the film itself came onto the page.)
    tags = tags_of(landing)
    labelled = [a for t, a in tags if a.get("role") == "img" and a.get("aria-label", "").strip()]
    assert len(labelled) == 2, labelled
    assert labelled[0]["aria-label"].startswith("An Android phone") and labelled[1]["aria-label"].startswith("The paste box"), labelled
    images = [a for t, a in tags if t == "img"]
    assert len(images) >= 4 and all(a.get("alt", "").strip() for a in images)
    # The page's own address for the Windows-shows guide.
    assert f"{REPO_URL}/blob/main/docs/SETUP.md#what-windows-shows" in "".join(built_pages(out)["download"].split())


def test_the_download_page_differs_by_state_only_where_it_should(soon_site, released_site):
    soon = text_of(built_pages(soon_site)["download"])
    released = text_of(built_pages(released_site)["download"])
    assert "Coming soon" in soon and "Coming soon" not in released
    for needed in ("Download for Windows", NAME, f"Version {VERSION}", sha256_of(INSTALLER), "12 December 2026"):
        assert needed in released and needed not in soon, needed
    assert "The first release isn't published yet" in soon


def test_download_link_is_the_fixed_github_release_address(world, soon_site, released_site):
    expected = f"{REPO_URL}/releases/download/{TAG}/{NAME}"
    for out, wanted in ((released_site, 1), (soon_site, 0)):
        links = []
        for key, html in built_pages(out).items():
            links += [a["href"] for t, a in tags_of(html) if t == "a" and "releases/download" in a.get("href", "")]
        assert links == ([expected] * wanted if wanted else []), links
    # A URL the API returned is never the link: the release lists an installer whose address is another one.
    w = world()
    w.release["assets"][0]["browser_download_url"] = "https://example.invalid/evil/" + NAME
    w.release["html_url"] = "https://example.invalid/evil"
    w.release["url"] = "https://example.invalid/evil"
    w.build()
    html = "".join(built_pages(w.out).values())
    assert "example.invalid" not in html and expected in html
    notes = {a["href"] for t, a in tags_of(built_pages(released_site)["download"]) if t == "a" and "/releases/tag/" in a.get("href", "")}
    assert notes == {f"{REPO_URL}/releases/tag/{TAG}"}, notes


ALLOWED_OUTSIDE = [
    re.escape(REPO_URL),
    re.escape(REPO_URL) + r"/releases",
    re.escape(REPO_URL) + r"/releases/tag/v\d+\.\d+\.\d+",
    re.escape(REPO_URL) + r"/releases/download/v(\d+\.\d+\.\d+)/TranscriptShelf-Setup-\1\.exe",
    re.escape(REPO_URL) + r"/blob/main/SECURITY\.md",
    re.escape(REPO_URL) + r"/blob/main/LICENSE",
    re.escape(REPO_URL) + r"/blob/main/docs/SETUP\.md#what-windows-shows",
    re.escape(REPO_URL) + r"/blob/main/docs/PHONE\.md",
    re.escape("https://github.com/sumguywhowantstobuild"),
]


def resolve_internal(out: Path, page_url: str, href: str) -> tuple[Path | None, str]:
    """The built file an internal link lands on, and its fragment. Pages are served the way Cloudflare Pages serves them: a
    folder's index.html, and no .html needed."""
    target = urlsplit(urljoin(page_url, href))
    path = unquote(target.path)
    candidates = [out / path.lstrip("/")] if not path.endswith("/") else []
    candidates.append(out / path.lstrip("/") / "index.html")
    for candidate in candidates:
        if candidate.is_file():
            return candidate, target.fragment
    return None, target.fragment


def repository_file_of(address: str) -> tuple[Path, str] | None:
    """The file in this repository (and the fragment) that a link to ``REPO_URL/blob/main/<path>`` opens; None for other links."""
    found = re.fullmatch(re.escape(REPO_URL) + r"/blob/main/([^#]+)(?:#(.*))?", address)
    return (ROOT / found[1], found[2] or "") if found else None


def heading_slugs(path: Path) -> set[str]:
    """The anchors GitHub gives the headings of a markdown file: lower case, punctuation dropped, spaces to hyphens."""
    slugs = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        heading = re.match(r"#{1,6}\s+(.*?)\s*#*\s*$", line)
        if heading:
            text = re.sub(r"[`*_]", "", heading[1]).lower()
            slugs.add(re.sub(r"\s", "-", re.sub(r"[^\w\s-]", "", text)))
    return slugs


def page_url(rel: str) -> str:
    return "https://page.invalid/" + rel.removesuffix("index.html")


@pytest.mark.parametrize("state", ["soon", "released"])
def test_every_link_resolves(state, soon_site, released_site):
    out = soon_site if state == "soon" else released_site
    ids: dict[Path, set[str]] = {}
    for path in out.rglob("*.html"):
        ids[path] = {a["id"] for t, a in tags_of(path.read_text(encoding="utf-8")) if "id" in a}
    internal = outside = fragments = repo_files = repo_fragments = canonicals = 0
    for path in sorted(ids):
        rel = path.relative_to(out).as_posix()
        for tag, attrs in tags_of(path.read_text(encoding="utf-8")):
            for name in ("href", "src", "srcset"):
                value = attrs.get(name)
                if value is None:
                    continue
                for piece in [p.strip().split(" ")[0] for p in value.split(",")] if name == "srcset" else [value.strip()]:
                    assert piece and piece != "#", f"{rel}: an empty link in <{tag} {name}>"
                    if re.match(r"https://", piece):
                        if tag == "link" and attrs.get("rel") == "canonical":
                            # The page's own address, in full (never another page's, never another site's).
                            assert piece == f"{SITE_URL}/{rel.removesuffix('index.html')}", f"{rel}: canonical is {piece}"
                            canonicals += 1
                            continue
                        assert tag == "a", f"{rel}: <{tag} {name}> reaches another site: {piece}"
                        assert any(re.fullmatch(pattern, piece) for pattern in ALLOWED_OUTSIDE), f"{rel}: {piece} is not an allowed address"
                        outside += 1
                        repo_file = repository_file_of(piece)
                        if repo_file is not None:
                            repo_files += 1
                            assert repo_file[0].is_file(), f"{rel}: {piece} names {repo_file[0]}, which is not in the repository"
                            if repo_file[1]:
                                assert repo_file[1] in heading_slugs(repo_file[0]), f"{rel}: {piece} names no heading #{repo_file[1]}"
                                repo_fragments += 1
                        continue
                    assert not ADDRESS_START.match(piece), f"{rel}: {piece}"
                    target, fragment = resolve_internal(out, page_url(rel) if rel != "404.html" else "https://page.invalid/", piece)
                    assert target is not None, f"{rel}: {piece} resolves to no built file"
                    internal += 1
                    if fragment:
                        assert fragment in ids[target], f"{rel}: {piece} names no element #{fragment}"
                        fragments += 1
    assert internal >= 40 and outside >= 25 and fragments >= 5, (internal, outside, fragments)  # (50, 32 and 7 when written)
    assert canonicals == 3, canonicals  # the home, download and guide pages each name their own address; the 404 page names none
    # Links into the repository's own files land on a file that exists and on a heading that exists in it (a renamed heading in
    # SETUP.md would otherwise drop a reader at the top of the guide).
    assert repo_files >= 8 and repo_fragments >= 1, (repo_files, repo_fragments)
    setup = repository_file_of(f"{REPO_URL}/blob/main/docs/SETUP.md#what-windows-shows")
    assert setup[0].is_file() and "what-windows-shows" in heading_slugs(setup[0])
    assert "no-such-heading" not in heading_slugs(setup[0])  # the check can fail
    assert not repository_file_of(f"{REPO_URL}/blob/main/docs/NO-SUCH-FILE.md")[0].is_file()
    assert repository_file_of(f"{REPO_URL}/releases/tag/{TAG}") is None
    # The 404 page is served at any path, so its links are root-relative: they must not depend on where it is shown.
    for tag, attrs in tags_of((out / "404.html").read_text(encoding="utf-8")):
        for name in ("href", "src"):
            value = attrs.get(name, "")
            if value and not value.startswith(("#", "https://")):
                assert value.startswith("/") and not value.startswith("//"), f"404.html: {name}={value}"
    # The check fires: a link to a page that does not exist, a missing fragment and an address off the list are each found.
    assert resolve_internal(out, page_url("download/index.html"), "/nowhere/")[0] is None
    assert "no-such-id" not in ids[out / "index.html"]
    assert not any(re.fullmatch(p, "https://example.invalid/") for p in ALLOWED_OUTSIDE)
    assert not any(re.fullmatch(p, f"{REPO_URL}/releases/download/v0.2.0/TranscriptShelf-Setup-0.3.0.exe") for p in ALLOWED_OUTSIDE)
    assert not any(re.fullmatch(p, f"{REPO_URL}-other") for p in ALLOWED_OUTSIDE)


def test_every_page_has_one_h1_a_language_a_title_and_a_skip_link(soon_site):
    for key, html in built_pages(soon_site).items():
        tags = tags_of(html)
        names = [t for t, _ in tags]
        assert names.count("h1") == 1, key
        assert [a.get("lang") for t, a in tags if t == "html"] == ["en"], key
        assert names.count("title") == 1 and names.count("main") == 1, key
        assert any(t == "a" and a.get("class") == "skip" and a.get("href") == "#main" for t, a in tags), key
        assert any(t == "meta" and a.get("name") == "viewport" for t, a in tags), key
        for t, a in tags:
            if t == "img":
                assert a.get("alt", "").strip() and a.get("width") and a.get("height"), (key, a)


@pytest.mark.parametrize("state", ["soon", "released"])
def test_one_click_on_the_hash_command_selects_exactly_the_command(state, browser, served):
    """Pasted into PowerShell, a copied prompt would run something else: the prompt is drawn by the stylesheet (generated text is
    never part of a selection), and a real click selects the command and nothing more."""
    name = NAME if state == "released" else "TranscriptShelf-Setup-<version>.exe"
    command = f"Get-FileHash .\\{name} -Algorithm SHA256"
    for width, height in SIZES:
        load(browser, served[state], "download", width, height, "dark")
        browser.execute("getSelection().removeAllRanges()")
        assert browser.execute("return getSelection().toString()") == ""  # nothing is selected before the click
        browser.click(".code-block pre")
        selected = browser.execute("return getSelection().toString()")
        assert selected.strip() == command, repr(selected)
        assert "PS>" not in selected
        shown = browser.execute("return getComputedStyle(document.querySelector('.code-block pre'), '::before').content")
        assert shown == '"PS> "', shown  # the prompt is still drawn for the reader
    # The check can fail: with the prompt as real text inside the block, the same click would copy it.
    assert "PS>" not in (served[state].root / "download" / "index.html").read_text(encoding="utf-8").split('<pre>')[1].split("</pre>")[0]


def test_the_download_command_is_one_click_to_select_and_there_is_no_copy_button(soon_site):
    css = (SITE / "styles.css").read_text(encoding="utf-8")
    assert re.search(r"\.code-block pre\s*\{[^}]*user-select:\s*all", css)
    download = built_pages(soon_site)["download"]
    assert "Copy" not in text_of(download) and "<button" not in download and "data-copy" not in download
    assert 'class="code-block"' in download


# ---- colour: from the stylesheet's own tokens -------------------------------------------------------------------------------

def parse_tokens(css: str, theme: str) -> dict[str, str]:
    root = re.search(r":root\s*\{([^}]*)\}", css)
    tokens = dict(re.findall(r"(--[a-z0-9-]+):\s*([^;]+);", root[1]))
    if theme == "light":
        block = re.search(r"@media \(prefers-color-scheme: light\)\s*\{\s*:root\s*\{([^}]*)\}", css)
        assert block, "no light theme in the stylesheet"
        tokens.update(re.findall(r"(--[a-z0-9-]+):\s*([^;]+);", block[1]))
    return {k: v.strip() for k, v in tokens.items()}


def luminance(color: str) -> float:
    assert re.fullmatch(r"#[0-9A-Fa-f]{6}", color), color
    channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a: str, b: str) -> float:
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_the_line_and_the_drawn_parts_keep_their_contrast_in_both_themes():
    """AA (4.5) for text and 3:1 for the line and the drawn parts, each against every background it sits on, both themes, from
    the stylesheet's own tokens. A pair for each part that shows a state: the route (current page, markers, rings, rail, buttons'
    labels), the dashed off-route outline, the focus ring and the ok tick."""
    css = (SITE / "styles.css").read_text(encoding="utf-8")
    backgrounds = ("--page", "--panel", "--panel-2", "--warn-bg")
    text_pairs = [(fg, bg) for fg in ("--text", "--muted", "--accent-text", "--ok") for bg in backgrounds]
    text_pairs += [("--on-accent", "--accent")]
    graphic_pairs = [("--route", bg) for bg in backgrounds] + [("--off-route", "--page"), ("--off-route", "--panel"),
                                                                ("--accent-text", "--page"), ("--muted", "--page"),
                                                                ("--muted", "--panel"), ("--ok", "--page")]
    checked = 0
    for theme in ("dark", "light"):
        tokens = parse_tokens(css, theme)
        for fg, bg in text_pairs:
            assert contrast(tokens[fg], tokens[bg]) >= 4.5, (theme, fg, bg, tokens[fg], tokens[bg], contrast(tokens[fg], tokens[bg]))
            checked += 1
        for fg, bg in graphic_pairs:
            assert contrast(tokens[fg], tokens[bg]) >= 3.0, (theme, fg, bg, tokens[fg], tokens[bg], contrast(tokens[fg], tokens[bg]))
            checked += 1
    assert checked == 2 * (len(text_pairs) + len(graphic_pairs)) == 54
    # The check can fail: the light amber of a button fill against white is a line that is too faint (2.2), and a wrong
    # background is a different number.
    assert contrast("#E8A23A", "#FFFFFF") < 3.0 and contrast("#E8A23A", "#FFFFFF") != contrast("#E8A23A", "#F6F7F9")
    # The line is amber in both themes (the same colour family as the buttons), never grey.
    assert parse_tokens(css, "dark")["--route"].upper() == "#F2A93B"


def test_the_stylesheet_follows_the_system_theme_and_motion_setting_with_no_script():
    css = (SITE / "styles.css").read_text(encoding="utf-8")
    assert "prefers-color-scheme: light" in css and "data-theme" not in css and "?theme" not in css
    assert "prefers-reduced-motion: reduce" in css and ":focus-visible" in css
    assert re.search(r"prefers-reduced-motion: reduce\)\s*\{.*?animation:\s*none", css, re.DOTALL)
    for page in ("index.html", "download/index.html", "guide/index.html", "404.html"):
        html = (SITE / page).read_text(encoding="utf-8")
        assert "data-theme" not in html and "theme=" not in html and "URLSearchParams" not in html


# =============================================================================================================================
# The pages in a sealed Edge, with the headers the site is served with, and axe.
# =============================================================================================================================

TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml",
         ".ttf": "font/ttf", ".txt": "text/plain; charset=utf-8", ".xml": "application/xml", ".mp4": "video/mp4",
         "": "text/plain; charset=utf-8"}
# The live host answers a request for a piece of a picture (and so of the film) with that piece (206, a strong ETag), and a request for
# a piece of a font or an SVG with the whole file (200). iPhones play a video only from a host that sends pieces.
PIECES = {".png", ".mp4"}


class SiteServer:
    """A built site served from 127.0.0.1 the way Cloudflare Pages serves it: a folder's index.html, the 404 page with a 404
    status for anything missing, and ``_headers`` applied to every answer (``headers=None`` leaves them off, to show what the
    browser would then do). Every request is recorded."""

    def __init__(self, root: Path, headers: dict | None = None) -> None:
        self.root, self.headers, self.requests, self.connections = Path(root), headers, [], 0
        self._open: list[socket.socket] = []
        self._lock = threading.Lock()
        site = self

        class Handler(http.server.BaseHTTPRequestHandler):
            # HTTP/1.1 keeps a connection open for the next file (every answer carries its Content-Length): one connection
            # per file ran a CI runner out of buffer space (net::ERR_NO_BUFFER_SPACE, 2026-12-10 and 2026-12-11).
            protocol_version = "HTTP/1.1"

            def setup(self):
                super().setup()
                with site._lock:
                    site.connections += 1
                    site._open.append(self.request)

            def log_message(self, *args):
                pass

            def do_GET(self):
                site._serve(self)

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.origin = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        """Stops the server and cuts every connection it kept open, so a later server on the same port can never be
        answered by this one's threads over a connection Edge kept."""
        self.server.shutdown()
        self.server.server_close()
        with self._lock:
            kept, self._open = self._open, []
        for connection in kept:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # already closed by the other end
            connection.close()

    def _serve(self, request) -> None:
        path = unquote(urlsplit(request.path).path)
        self.requests.append(path)
        target = (self.root / path.lstrip("/")).resolve()
        status = 200
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file() or self.root.resolve() not in target.parents:
            target, status = self.root / "404.html", 404
        body = target.read_bytes()
        extra = {}
        piece = re.fullmatch(r"bytes=(\d*)-(\d*)", request.headers.get("Range", ""))
        if status == 200 and target.suffix in PIECES and piece and (piece[1] or piece[2]):
            size = len(body)
            start = int(piece[1]) if piece[1] else max(0, size - int(piece[2]))
            end = min(int(piece[2]), size - 1) if piece[1] and piece[2] else size - 1
            if start > end:
                status, body, extra = 416, b"", {"Content-Range": f"bytes */{size}"}
            else:
                status, body, extra = 206, body[start:end + 1], {"Content-Range": f"bytes {start}-{end}/{size}"}
        request.send_response(status)
        request.send_header("Content-Type", TYPES.get(target.suffix, "application/octet-stream"))
        request.send_header("Content-Length", str(len(body)))
        if target.suffix in PIECES:
            request.send_header("Accept-Ranges", "bytes")
        for name, value in {**extra, **(self.headers or {})}.items():
            request.send_header(name, value)
        request.end_headers()
        try:
            request.wfile.write(body)
        except OSError:
            pass  # the browser stopped reading (it asked for the start of the film, then for a later piece)


def axe_source() -> str:
    data = AXE.read_bytes()
    if sha256_of(data) != AXE_SHA256:
        pytest.fail(f"tests/data/axe-core/axe.min.js is not axe-core 4.14.1 (its SHA-256 is {sha256_of(data)}); it is not run")
    return data.decode("utf-8")


RUN_AXE = """
var done = arguments[arguments.length - 1];
axe.run(document, {resultTypes: ['violations', 'incomplete', 'inapplicable', 'passes']}).then(function (r) {
  var slim = function (list) { return list.map(function (v) { return {id: v.id, impact: v.impact, nodes: v.nodes.slice(0, 5).map(function (n) {
      return {target: n.target, html: n.html.slice(0, 160), why: (n.any.concat(n.all, n.none)[0] || {}).message};
    })}; }); };
  done({version: axe.version, violations: slim(r.violations), incomplete: slim(r.incomplete), inapplicable: r.inapplicable.length,
        passes: r.passes.length});
}, function (error) { done({error: String(error)}); });
"""


@pytest.fixture(scope="module")
def browser(tmp_path_factory):
    """One sealed headless Edge for the module. No Edge driver is a failure with a plain message, never a skip."""
    try:
        driver = edge_webdriver.find_driver()
    except edge_webdriver.DriverMissing as error:
        pytest.fail(str(error), pytrace=False)
    with edge_webdriver.Edge(tmp_path_factory.mktemp("edge"), driver) as edge:
        yield edge


@pytest.fixture(scope="module")
def served(soon_site, released_site):
    servers = {"soon": SiteServer(soon_site, HEADERS), "released": SiteServer(released_site, HEADERS)}
    yield servers
    for server in servers.values():
        server.close()


SIZES = [(1280, 800), (390, 844)]
THEMES = ["light", "dark"]
URLS = {"index": "/", "download": "/download/", "guide": "/guide/", "not-found": "/no/such/page/"}


def load(edge, server: SiteServer, key: str, width: int, height: int, theme: str, reduced_motion: bool = False) -> dict:
    """Opens a page at a size and theme with the logs emptied first, and reports what the browser did with it."""
    edge.set_viewport(width, height)
    edge.set_theme(theme, reduced_motion)
    edge.get("about:blank")
    edge.log("performance"), edge.log("browser")
    server.requests.clear()
    edge.get(server.origin + URLS[key])
    for _ in range(100):
        if edge.execute("return document.readyState === 'complete' && document.fonts.status === 'loaded'"):
            break
        time.sleep(0.1)
    requests, statuses, console = [], [], []
    for entry in edge.log("performance"):
        message = json.loads(entry["message"])["message"]
        if message["method"] == "Network.requestWillBeSent":
            requests.append(message["params"]["request"]["url"])
        elif message["method"] == "Network.responseReceived":
            statuses.append((message["params"]["response"]["url"], message["params"]["response"]["status"]))
    for entry in edge.log("browser"):
        console.append((entry["level"], entry["message"]))
    return {"requests": requests, "statuses": statuses, "console": console, "served": list(server.requests)}


def browser_problems(seen: dict, server: SiteServer, key: str) -> list[str]:
    """Everything the load did that the page promises it does not: a request to another origin, an answer that is not what
    the page needed, and any message from the browser (a refused style, script or image)."""
    # One kind of address is not another place: Edge draws the controls of a <video controls> from six pictures of its own, which it
    # lists as requests ("data:image/svg+xml;base64,...", seen in Edge 159 on 2026-12-13) and which ask no one. They are skipped only
    # on a page that holds such a video; a data: address of any other kind, or on any other page, is reported as before.
    own_controls = key in PAGES and any(tag == "video" and "controls" in attrs
                                        for tag, attrs in tags_of((server.root / PAGES[key]).read_text(encoding="utf-8")))
    problems = [f"a request to {url}" for url in seen["requests"] if not url.startswith(server.origin + "/")
                and not (own_controls and url.startswith("data:image/svg+xml;base64,"))]
    for url, status in seen["statuses"]:
        if url.startswith(server.origin) and status != (404 if key == "not-found" and urlsplit(url).path == URLS[key] else 200):
            problems.append(f"{url} answered {status}")
    own_404 = f"{server.origin}{URLS[key]} - Failed to load resource: the server responded with a status of 404"  # the 404 page itself
    problems += [f"the browser said: {level} {message[:200]}" for level, message in seen["console"]
                 if level in ("SEVERE", "WARNING") and not (key == "not-found" and message.startswith(own_404))]
    if not seen["requests"]:
        problems.append("the load recorded no request at all")
    return problems


def run_axe(edge) -> dict:
    result = edge.execute_async(axe_source() + "\n" + RUN_AXE)
    assert "error" not in result, result
    assert result["version"] == "4.14.1"
    return result


def test_the_edge_helper_fails_with_a_plain_message_when_there_is_no_driver(tmp_path):
    with pytest.raises(edge_webdriver.DriverMissing) as caught:
        edge_webdriver.find_driver(environ={}, root=tmp_path)
    assert "EDGEWEBDRIVER" in str(caught.value) and "never skipped" in str(caught.value)
    here = tmp_path / "drivers"
    here.mkdir()
    (here / "msedgedriver.exe").write_bytes(b"")
    assert edge_webdriver.find_driver(environ={"EDGEWEBDRIVER": str(here)}, root=tmp_path) == here / "msedgedriver.exe"
    assert edge_webdriver.find_driver(environ={"EDGEWEBDRIVER": str(here / "msedgedriver.exe")}, root=tmp_path) == here / "msedgedriver.exe"


class _CountingDriver(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """A stand-in for msedgedriver's HTTP end: answers every request with ``{"value": <the path>}`` over HTTP/1.1 keep-alive,
    counts the connections it accepted, and with ``close_after`` set drops each connection after that many replies."""
    daemon_threads = True

    def __init__(self, close_after: int = 0) -> None:
        self.connections = 0
        self.close_after = close_after
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            replies = 0

            def setup(self):
                super().setup()
                outer.connections += 1

            def _answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                status = 404 if self.path.endswith("/missing") else 200
                body = json.dumps({"value": {"message": "no such thing"} if status == 404 else self.path}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
                self.replies += 1
                if outer.close_after and self.replies >= outer.close_after:
                    self.close_connection = True

            do_GET = do_POST = do_DELETE = _answer

            def log_message(self, *args):
                pass

        super().__init__(("127.0.0.1", 0), Handler)


def _talk_to(server: _CountingDriver, tmp_path) -> "edge_webdriver.Edge":
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    edge = edge_webdriver.Edge(tmp_path, driver=tmp_path / "msedgedriver.exe")
    edge._base = f"http://127.0.0.1:{server.server_address[1]}"
    return edge


def test_the_edge_helper_sends_a_sessions_commands_over_one_connection(tmp_path, monkeypatch):
    """A new connection per command ran the CI runner out of socket addresses (WinError 10048, 2026-12-11): every command of
    one session goes over one kept-open connection, an error status is still BrowserError, and a connection the driver
    closed is opened again rather than failing the command."""
    server = _CountingDriver()
    edge = _talk_to(server, tmp_path)
    try:
        answers = [edge._request("POST", f"/session/s/execute/sync/{n}", {"script": "", "args": []}) for n in range(50)]
        assert answers == [f"/session/s/execute/sync/{n}" for n in range(50)]
        with pytest.raises(edge_webdriver.BrowserError, match="no such thing"):
            edge._request("GET", "/session/s/missing")
        assert edge._request("GET", "/status") == "/status"
        assert server.connections == 1, server.connections
    finally:
        edge.close()
        server.shutdown()
        server.server_close()

    dropping = _CountingDriver(close_after=2)
    edge = _talk_to(dropping, tmp_path)
    try:
        assert [edge._request("GET", f"/n/{n}") for n in range(6)] == [f"/n/{n}" for n in range(6)]
        assert dropping.connections == 3, dropping.connections
    finally:
        edge.close()
        dropping.shutdown()
        dropping.server_close()

    # Nothing listening: a fresh connection that fails is an OSError at once, as the callers expect, and is not tried again.
    edge = edge_webdriver.Edge(tmp_path, driver=tmp_path / "msedgedriver.exe")
    edge._base = f"http://127.0.0.1:{edge_webdriver._free_port()}"
    tries = []
    real = http.client.HTTPConnection.connect
    monkeypatch.setattr(http.client.HTTPConnection, "connect", lambda self: (tries.append(1), real(self))[1])
    with pytest.raises(OSError):
        edge._request("GET", "/status")
    assert tries == [1], tries
    edge.close()


def test_the_profile_check_reads_the_accounts_a_profile_holds(tmp_path):
    preferences = tmp_path / "Default" / "Preferences"
    preferences.parent.mkdir()
    with pytest.raises(edge_webdriver.BrowserError):  # no Preferences file: nothing was looked at, so it is not "no account"
        edge_webdriver.signed_in_accounts(tmp_path)
    preferences.write_text(json.dumps({"account_info": [], "browser": {}}), encoding="utf-8")
    assert edge_webdriver.signed_in_accounts(tmp_path) == []
    preferences.write_text(json.dumps({"browser": {}}), encoding="utf-8")
    assert edge_webdriver.signed_in_accounts(tmp_path) == []
    preferences.write_text(json.dumps({"account_info": [{"email": "mu@example.invalid", "account_id": "1"}]}), encoding="utf-8")
    assert len(edge_webdriver.signed_in_accounts(tmp_path)) == 1  # the check fires on a signed-in profile
    preferences.write_text(json.dumps({"signin": {"allowed": True}, "google": {"services": {"signin": {"email": "x"}}}}), encoding="utf-8")
    assert edge_webdriver.signed_in_accounts(tmp_path)  # any sign-in record counts, not only account_info
    preferences.write_text("not json", encoding="utf-8")
    with pytest.raises(edge_webdriver.BrowserError):
        edge_webdriver.signed_in_accounts(tmp_path)


def test_the_page_server_keeps_a_connection_open_for_the_next_file(browser, released_site, tmp_path):
    """The page server hung up after every file, so Edge opened a new connection for each file of each page, thousands a
    run, and a CI runner ran out of buffer space (net::ERR_NO_BUFFER_SPACE loading styles.css, 2026-12-10 and 2026-12-11).
    It now answers over HTTP/1.1 and keeps the connection open, as Cloudflare does: the three pages' files come over far
    fewer connections than there are files."""
    server = SiteServer(released_site, HEADERS)
    files = 0
    try:
        for key in ("index", "download", "guide"):
            page = load(browser, server, key, 1280, 800, "dark")  # load() empties server.requests first, so count per page
            assert all(status == 200 for url, status in page["statuses"] if url.startswith(server.origin)), page["statuses"]
            files += len(page["served"])
        served = server.connections, files
    finally:
        server.close()
    connections, files = served
    assert files >= 8, served  # enough files that one connection each would show
    assert 1 <= connections <= files // 2, served  # 0 would mean nothing was counted, not a good server


def test_the_browser_is_private_and_holds_no_signed_in_account(browser, served):
    """Edge can sign a new profile in with the Windows account by itself; none of a fresh folder, no first run and no sync stops
    that. So it runs in private mode, and the profile it made is read for any account after pages were loaded."""
    assert "--inprivate" in browser.arguments and "--disable-sync" in browser.arguments
    load(browser, served["soon"], "index", 1280, 800, "dark")
    assert browser.profile.is_dir() and browser.profile != edge_webdriver.ROOT
    assert browser.profile.is_relative_to(browser.work), "the profile is not inside the test's own folder"
    assert browser.signed_in_accounts() == []


def test_axe_core_is_the_pinned_file_with_its_licence():
    assert sha256_of(AXE.read_bytes()) == AXE_SHA256
    assert "Mozilla Public License" in (AXE.parent / "LICENSE").read_text(encoding="utf-8")
    assert axe_source().startswith("/*! axe v4.14.1")
    original = AXE.read_bytes()
    assert sha256_of(original + b" ") != AXE_SHA256  # a changed file is not the pinned one


@pytest.mark.parametrize("state", ["soon", "released"])
def test_site_loads_nothing_from_elsewhere_in_the_browser(state, browser, served):
    server = served[state]
    loaded = 0
    for key in URLS:
        for width, height in SIZES:
            seen = load(browser, server, key, width, height, "dark")
            assert browser_problems(seen, server, key) == [], (key, width, seen)
            assert any(url.endswith("/styles.css") for url in seen["requests"]) and any(url.endswith(".ttf") for url in seen["requests"]), key
            loaded += 1
    assert loaded == 8
    # Both screenshots of a page are not downloaded: only the one for the theme is.
    dark = load(browser, server, "index", 1280, 800, "dark")
    light = load(browser, server, "index", 1280, 800, "light")
    assert any("board-dark.png" in u for u in dark["requests"]) and not any("board-light.png" in u for u in dark["requests"])
    assert any("board-light.png" in u for u in light["requests"]) and not any("board-dark.png" in u for u in light["requests"])


def test_the_browser_check_fires_on_a_planted_script_and_an_outside_font(browser, soon_site, tmp_path):
    """The same load, on a copy of the built site with one outside font and one script planted: found both with the headers
    applied (the browser refuses them and says so) and without (it tries, and the request is recorded)."""
    planted = tmp_path / "planted"
    shutil.copytree(soon_site, planted)
    css = planted / "styles.css"
    css.write_text('@font-face { font-family: "Planted"; src: url("https://fonts.example.invalid/x.woff2"); }\n'
                   + css.read_text(encoding="utf-8") + '\nbody, p { font-family: "Planted", sans-serif !important; }\n', encoding="utf-8")
    page = planted / "index.html"
    page.write_text(page.read_text(encoding="utf-8").replace("</body>", '<script>document.title = "x";</script></body>'), encoding="utf-8")
    for headers, expected in ((HEADERS, "the browser said"), (None, "a request to https://fonts.example.invalid/x.woff2")):
        server = SiteServer(planted, headers)
        try:
            seen = load(browser, server, "index", 1280, 800, "dark")
            problems = browser_problems(seen, server, "index")
        finally:
            server.close()
        assert any(expected in problem for problem in problems), (headers is None, problems)
    unplanted = SiteServer(soon_site, HEADERS)
    try:
        assert browser_problems(load(browser, unplanted, "index", 1280, 800, "dark"), unplanted, "index") == []
    finally:
        unplanted.close()
    # The static check finds the same two faults.
    assert css_reaches_elsewhere(css.read_text(encoding="utf-8")) and reaches_elsewhere(page.read_text(encoding="utf-8"))


def test_the_browser_check_still_reports_a_data_picture_that_is_not_the_players_own(browser, soon_site, tmp_path):
    """Edge's own player pictures (data:image/svg+xml;base64, on a page with a <video controls>) are let through by browser_problems and
    nothing else is: the home page with a picture of its own of that kind, and the guide page (no video) with the same one, are served
    from copies of the built site with the page's real rules; the page's rule img-src 'self' refuses the picture, and the check says so."""
    picture = '<img src="data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciLz4=" width="8" height="8" alt="">'
    seen_by = {}
    for key, rel in (("index", "index.html"), ("guide", "guide/index.html")):
        copy = tmp_path / f"data-{key}"
        shutil.copytree(soon_site, copy)
        page = copy / rel
        page.write_text(swap(page.read_text(encoding="utf-8"), "</main>", picture + "</main>"), encoding="utf-8", newline="\n")
        server = SiteServer(copy, HEADERS)
        try:
            seen = load(browser, server, key, 1280, 800, "dark")
            seen_by[key] = (browser_problems(seen, server, key), seen["console"])
        finally:
            server.close()
        problems, console = seen_by[key]
        assert problems, (key, "the planted data: picture was not reported")
        assert any("Content Security Policy" in message and "img-src" in message for level, message in console), (key, console)
    # The helper's own rule, on a stand-in for a load: the players' pictures pass on the page with the video only, and any other
    # data: address is reported there too.
    player = "data:image/svg+xml;base64,AAAA"
    from types import SimpleNamespace
    served = SimpleNamespace(origin="http://127.0.0.1:1", root=soon_site)

    def said(key, *urls):
        return browser_problems({"requests": [served.origin + "/", *urls], "statuses": [], "console": []}, served, key)

    assert said("index", player) == [] and said("index") == []
    assert said("guide", player) == [f"a request to {player}"] and said("download", player) and said("not-found", player)
    assert said("index", "data:text/html;base64,AAAA") and said("index", "data:image/png;base64,AAAA") and said("index", "https://example.invalid/x.png")


@pytest.mark.parametrize("state", ["soon", "released"])
def test_axe_finds_no_violation_on_any_page_at_either_size_in_either_theme(state, browser, served, capsys):
    server = served[state]
    rows, failures = [], []
    for key in URLS:
        for width, height in SIZES:
            for theme in THEMES:
                seen = load(browser, server, key, width, height, theme)
                assert browser_problems(seen, server, key) == [], (key, width, theme)
                assert browser.execute("return matchMedia('(prefers-color-scheme: dark)').matches") == (theme == "dark")
                result = run_axe(browser)
                rows.append(f"axe {state:8} {key:10} {width}x{height} {theme:5}: violations={len(result['violations'])} "
                            f"incomplete={len(result['incomplete'])} skipped={result['inapplicable']} passed={result['passes']}"
                            + (f" incomplete: {sorted({r['id'] for r in result['incomplete']})}" if result["incomplete"] else ""))
                if result["violations"]:
                    failures.append((key, width, theme, result["violations"]))
                assert result["passes"] > 10 and result["inapplicable"] > 10, "axe checked almost nothing"
    with capsys.disabled():
        print("\n" + "\n".join(rows))
    assert len(rows) == 16
    assert failures == [], json.dumps(failures, indent=1)[:6000]


def test_axe_can_fail(browser, tmp_path):
    """A page with a known fault is reported, so a clean result above means something."""
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "index.html").write_text('<!DOCTYPE html><html><head><title></title></head><body><img src="/x.png"><p style="color:#ccc;background:#fff">faint</p></body></html>', encoding="utf-8")
    (bad / "404.html").write_text("<!DOCTYPE html><html><body></body></html>", encoding="utf-8")
    server = SiteServer(bad, None)
    try:
        load(browser, server, "index", 1280, 800, "light")
        found = {v["id"] for v in run_axe(browser)["violations"]}
    finally:
        server.close()
    assert {"image-alt", "color-contrast", "document-title", "html-has-lang"} <= found, found


@pytest.mark.parametrize("state", ["soon", "released"])
def test_no_sideways_scroll_tap_targets_and_visible_focus(state, browser, served):
    server = served[state]
    for key in ("index", "download", "guide", "not-found"):
        for width, height in SIZES:
            load(browser, server, key, width, height, "light")
            wide = browser.execute("return [document.documentElement.scrollWidth, document.body.scrollWidth, innerWidth]")
            assert wide[0] <= wide[2] and wide[1] <= wide[2], (key, width, wide)
            small = browser.execute("""
              return Array.from(document.querySelectorAll('a.btn, .site-nav a, .brand, .foot-links a, .foot-made a, .link-row a'))
                .filter(function (e) { return e.offsetParent !== null; })
                .map(function (e) { var r = e.getBoundingClientRect(); return [e.className || e.textContent.trim(), r.width, r.height]; })
                .filter(function (m) { return m[2] < 43.5; });""")
            assert small == [], (key, width, small)
            assert browser.execute("return document.querySelectorAll('a.btn, .site-nav a').length") >= 2
    # Keyboard focus is drawn: the first stop of the Tab key is the skip link, and it shows an outline of at least 2 px.
    load(browser, server, "download", 1280, 800, "dark")
    browser.press_tab()
    focus = browser.execute("var e = document.activeElement, s = getComputedStyle(e); return [e.className, s.outlineStyle, parseFloat(s.outlineWidth)];")
    assert focus[0] == "skip" and focus[1] == "solid" and focus[2] >= 2, focus
    browser.press_tab()
    focus = browser.execute("var e = document.activeElement, s = getComputedStyle(e); return [e.tagName, s.outlineStyle, parseFloat(s.outlineWidth)];")
    assert focus[0] == "A" and focus[1] == "solid" and focus[2] >= 2, focus


# ---- The page on a phone: nothing squeezed into a sliver, nothing drawn on top of a text ------------------------------------

# The three widths phones commonly have, with a usual height each, and 320 (a small phone, and what 400% zoom of a 1280 px
# window leaves: WCAG's reflow rule is held to it).
PHONE_SIZES = [(320, 568), (360, 740), (390, 844), (412, 915)]

# Run in the page. For every visible element that holds text of its own: a text of 25 characters or more must not sit in a
# box narrower than 120 px (a sentence squeezed into a column of one word per line), and the element the browser draws at
# the middle of each text's first line must be that element, one inside it or one around it (a text under a button or a
# picture is read by no one). The page is scrolled to each text first, so that the point is on screen. The skip link is
# parked above the page on purpose until it has focus; it is counted apart and not measured (a test asserts there is exactly one).
# An element the browser says is not shown (checkVisibility() is false: the lines of a closed list, which Edge keeps laid out) is not
# measured: nobody sees it. (contentVisibilityAuto is left at its default: the page uses no content-visibility.) The page's list of
# what the film shows is measured by a second run with the list open.
# Its limit: the browser's hit test returns the element that owns a pseudo-element and ignores box-shadows and outlines, so a
# cover drawn by a ::before or ::after of the text's own element or of one around it, or by a ring drawn with a box-shadow or
# an outline, is not seen here; those parts are for the look by eye.
PHONE_PROBE = """
var minSqueeze = arguments[0], minHidden = arguments[1], narrow = arguments[2];
document.documentElement.style.scrollBehavior = 'auto';
var vw = document.documentElement.clientWidth, vh = window.innerHeight;
var squeezed = [], covered = [], measured = 0, parked = 0;
var label = function (e) { return e.tagName.toLowerCase() + (typeof e.className === 'string' && e.className ? '.' + e.className.trim().split(/\\s+/).join('.') : ''); };
var all = document.querySelectorAll('body *');
for (var i = 0; i < all.length; i++) {
  var el = all[i], cs = getComputedStyle(el);
  if (cs.visibility === 'hidden' || cs.display === 'none' || /^(script|style|noscript)$/i.test(el.tagName)) continue;
  if (!el.checkVisibility()) continue;
  var nodes = Array.prototype.filter.call(el.childNodes, function (n) { return n.nodeType === 3 && n.textContent.trim().length >= 1; });
  if (!nodes.length) continue;
  var own = nodes.map(function (n) { return n.textContent.trim(); }).join(' ');
  var r = el.getBoundingClientRect();
  if (r.width <= 2 || r.height <= 2) continue;
  if (r.bottom + window.scrollY <= 0) { parked += 1; continue; }
  if (own.length < Math.min(minSqueeze, minHidden)) continue;
  measured += 1;
  if (own.length >= minSqueeze && r.width < narrow) squeezed.push({text: own.slice(0, 40), width: Math.round(r.width), element: label(el)});
  if (own.length < minHidden) continue;
  window.scrollTo(0, Math.max(0, r.top + window.scrollY - 250));
  var first = nodes.filter(function (n) { return n.textContent.trim().length >= 1; })[0];
  var range = document.createRange();
  range.selectNodeContents(first);
  var line = Array.prototype.filter.call(range.getClientRects(), function (z) { return z.width > 2 && z.height > 2; })[0];
  if (!line) continue;
  var x = line.left + line.width / 2, y = line.top + line.height / 2;
  if (x < 0 || x > vw || y < 0 || y > vh) { covered.push({text: own.slice(0, 40), by: 'nothing: it is drawn outside the screen', element: label(el)}); continue; }
  var top = document.elementFromPoint(x, y);
  if (top && top !== el && !el.contains(top) && !top.contains(el)) covered.push({text: own.slice(0, 40), by: label(top), element: label(el)});
}
window.scrollTo(0, 0);
return {measured: measured, parked: parked, squeezed: squeezed, covered: covered, width: vw};
"""


def phone_probe(edge) -> dict:
    return edge.execute(PHONE_PROBE, 25, 4, 120)


def phone_problems(found: dict) -> list[str]:
    """What the probe found wrong, in words. A probe that measured nothing is itself a problem: a clean empty list would then
    mean nothing."""
    problems = [f"measured nothing ({found})"] if found["measured"] <= 0 else []
    problems += [f"squeezed to {s['width']} px: {s['element']} {s['text']!r}" for s in found["squeezed"]]
    problems += [f"covered by {c['by']}: {c['element']} {c['text']!r}" for c in found["covered"]]
    return problems


@pytest.mark.parametrize("state", ["soon", "released"])
def test_nothing_is_squeezed_or_covered_at_phone_size(state, browser, served, capsys):
    server = served[state]
    counts, problems, opened = {}, [], {}
    for key in URLS:
        for width, height in PHONE_SIZES:
            load(browser, server, key, width, height, "light")
            found = phone_probe(browser)
            assert found["width"] == width, (key, width, found["width"])
            counts[(key, width)] = found["measured"]
            assert found["parked"] == 1, (key, width, found["parked"])  # only the skip link is parked; a text moved above the page is not
            problems += [f"{key} at {width}: {p}" for p in phone_problems(found)]
            if key == "index":
                # The list of what the film shows is closed above, so its lines were not measured; the same probe again with it open.
                assert browser.execute("var list = document.querySelector('.film-text'); list.open = true; return list.open") is True
                again = phone_probe(browser)
                assert again["parked"] == 1 and again["width"] == width, (width, again)
                assert again["measured"] == found["measured"] + 7, (width, found["measured"], again["measured"])  # the list's five lines, its licence line and that line's link
                problems += [f"{key} at {width}, the list open: {p}" for p in phone_problems(again)]
                opened[width] = again["measured"]
    with capsys.disabled():
        print("\n" + "\n".join(f"phone check {state:8} {key:10} {width}: measured {n} texts" for (key, width), n in counts.items()))
    assert len(counts) == len(URLS) * len(PHONE_SIZES) == 16 and all(n > 5 for n in counts.values()), counts  # it looked at something on every page
    assert len(opened) == len(PHONE_SIZES), opened
    assert problems == [], "\n".join(problems)


def test_the_phone_check_fires_on_a_squeezed_and_on_a_covered_text(browser, tmp_path):
    """The same probe on small planted pages: one with a sentence squeezed into a narrow column, one with a text under a box,
    each refused; a clean one and an empty one are told apart (the clean one passes, the empty one is refused as 'measured
    nothing')."""
    sentence = "Every place the app contacts, named in full, as the code does it."
    pages = {
        "squeezed": f'<div id="narrow" style="width:70px">{sentence}</div>',
        "covered": f'<p style="margin:40px 0">{sentence}</p><div style="position:absolute;left:0;top:0;width:100%;height:200px;background:#c00"></div>',
        "clean": f'<div id="wide">{sentence}</div><p style="margin:40px 0">{sentence}</p>',
        "empty": "",
    }
    seen = {}
    for name, body in pages.items():
        site = tmp_path / name
        site.mkdir()
        (site / "index.html").write_text(f"<!DOCTYPE html><html lang=\"en\"><head><title>Made-up</title></head><body>{body}</body></html>", encoding="utf-8")
        (site / "404.html").write_text("<!DOCTYPE html><html><body></body></html>", encoding="utf-8")
        server = SiteServer(site, None)
        try:
            load(browser, server, "index", 390, 844, "light")
            seen[name] = phone_probe(browser)
        finally:
            server.close()
    assert any("squeezed to" in p for p in phone_problems(seen["squeezed"])), seen["squeezed"]
    assert any("covered by div" in p for p in phone_problems(seen["covered"])), seen["covered"]
    assert phone_problems(seen["clean"]) == [] and seen["clean"]["measured"] == 2, seen["clean"]
    assert any("measured nothing" in p for p in phone_problems(seen["empty"])), seen["empty"]
    # One found fault of each kind is not the other kind.
    assert not seen["squeezed"]["covered"] and not seen["covered"]["squeezed"]


# Run in the page: a line of text that is not inside a control (a button, a link drawn as a button, a chip, a tag) and whose glyph
# box is under 2 px from it above or below, or overlaps it, while they share some width. The control's box is grown by its outline
# (width plus offset), because that is what is drawn. A control inline in the text's own line is not measured (see below). Text is excluded by its own node, so a sentence that is a bare node in the
# control's parent (a flex box holding text and a button) is measured too.
TOUCH_PROBE = """
var controls = Array.from(document.querySelectorAll('a.btn, .btn, .ss-link, .ss-btns span, .chip, .link-row a, .site-nav a, .foot-links a, .optional-tag'))
  .filter(function (e) { var r = e.getBoundingClientRect(); return r.width > 2 && r.height > 2 && getComputedStyle(e).visibility !== 'hidden'; });
var lines = 0, touching = [];
var all = document.querySelectorAll('body *');
for (var i = 0; i < all.length; i++) {
  var el = all[i];
  Array.prototype.forEach.call(el.childNodes, function (n) {
    if (n.nodeType !== 3 || n.textContent.trim().length < 4) return;
    var range = document.createRange();
    range.selectNodeContents(n);
    Array.prototype.forEach.call(range.getClientRects(), function (z) {
      if (z.width <= 2 || z.height <= 2) return;
      lines += 1;
      controls.forEach(function (c) {
        if (c.contains(n)) return;
        var cs = getComputedStyle(c);
        // A control that flows inside the text's own line (an inline tag in a heading) sits where the line puts it; only a
        // control that is a box of its own (a block, a flex item) has a gap to keep from the text around it.
        if (/^inline/.test(cs.display) && c.parentNode === n.parentNode) return;
        var cr = c.getBoundingClientRect();
        var grow = cs.outlineStyle !== 'none' ? (parseFloat(cs.outlineWidth) || 0) + (parseFloat(cs.outlineOffset) || 0) : 0;
        if (Math.min(cr.right + grow, z.right) - Math.max(cr.left - grow, z.left) <= 2) return;
        var gap = Math.max(cr.top - grow - z.bottom, z.top - cr.bottom - grow);
        if (gap < 2) touching.push((c.className || c.tagName) + ' touches ' + JSON.stringify(n.textContent.trim().slice(0, 30)));
      });
    });
  });
}
return {controls: controls.length, lines: lines, touching: touching};
"""


@pytest.mark.parametrize("state", ["soon", "released"])
def test_no_text_touches_a_button_or_link_at_phone_size(state, browser, served):
    server = served[state]
    problems, looked = [], 0
    for key in URLS:
        for width, height in PHONE_SIZES:
            load(browser, server, key, width, height, "light")
            found = browser.execute(TOUCH_PROBE)
            assert found["controls"] >= 2 and found["lines"] > 5, (key, width, found)  # it looked at something
            looked += 1
            problems += [f"{key} at {width}: {p}" for p in found["touching"]]
    assert looked == len(URLS) * len(PHONE_SIZES) == 16
    assert problems == [], "\n".join(problems)


def test_the_touch_check_fires_on_a_text_against_a_button(browser, tmp_path):
    """Planted pages: a text directly above a button, a text overlapping it by about 5 px, a text 3 px above a button with a 2 px
    outline (drawn touching it), and a sentence that is a bare node in the button's own parent are each refused; the same
    pages with a clear gap pass (and each counts one control and at least one line)."""
    button = 'class="btn" href="#" style="display:block;width:200px;{style}"'
    above = '<p style="margin:20px 0 0">Some text just above a button</p><a ' + button + '>Button</a>'
    bare = '<div style="display:flex;flex-direction:column;width:200px;margin-top:20px">Some text that is a bare node of the box<a ' + button + '>Button</a></div>'
    pages = {
        "touching": above.format(style="margin-top:0"),
        "overlapping": above.format(style="margin-top:-5px"),
        "outlined": above.format(style="margin-top:2px;outline:2px solid #c00"),  # 3 px below the text's own box
        "bare text in the parent": bare.format(style="margin-top:0"),
        "clear": above.format(style="margin-top:16px"),
        "clear and outlined": above.format(style="margin-top:16px;outline:2px solid #c00"),
        "clear bare text in the parent": bare.format(style="margin-top:16px"),
        # A tag that flows in its heading's own line is where the line puts it: not a fault (the page has three of them).
        "clear tag inline in a heading": '<h2 style="width:200px">Some heading that wraps <span class="optional-tag" style="display:inline-block;padding:8px 14px">Tag</span></h2>',
    }
    seen = {}
    for name, body in pages.items():
        site = tmp_path / name.replace(" ", "-")
        site.mkdir()
        (site / "index.html").write_text(f"<!DOCTYPE html><html lang=\"en\"><head><title>Made-up</title></head><body>{body}</body></html>", encoding="utf-8")
        (site / "404.html").write_text("<!DOCTYPE html><html><body></body></html>", encoding="utf-8")
        server = SiteServer(site, None)
        try:
            load(browser, server, "index", 390, 844, "light")
            seen[name] = browser.execute(TOUCH_PROBE)
        finally:
            server.close()
    for name, found in seen.items():
        assert found["controls"] == 1 and found["lines"] >= 1, (name, found)  # each page was looked at
        if name.startswith("clear"):
            assert found["touching"] == [], (name, found)
        else:
            assert found["touching"] and "btn touches" in found["touching"][0], (name, found)


# The parts of the download page that a person must see before running an unsigned file, each as a selector on that page.
DOWNLOAD_MUST_SEE = {"the fingerprint": ".fingerprint", "the download button": ".dl-card .btn-big",
                     "the unsigned warning": ".page-head .lead", "the stop sign": ".stop-sign", "the blocked case": ".case.blocked"}

VISIBLE_AND_UNCOVERED = """
var found = [], parts = arguments[0];
Object.keys(parts).forEach(function (name) {
  var el = document.querySelector(parts[name]);
  if (!el) { found.push([name, 'is not on the page']); return; }
  el.scrollIntoView({behavior: 'instant', block: 'center'});
  var r = el.getBoundingClientRect(), cs = getComputedStyle(el), vw = document.documentElement.clientWidth;
  if (cs.display === 'none' || cs.visibility === 'hidden' || r.width < 2 || r.height < 2) { found.push([name, 'is not visible']); return; }
  if (r.left < -0.5 || r.right > vw + 0.5) { found.push([name, 'goes outside the screen: ' + Math.round(r.left) + ' to ' + Math.round(r.right) + ' of ' + vw]); return; }
  var tried = 0, hidden = [];
  [0.2, 0.5, 0.8].forEach(function (fx) { [0.2, 0.5, 0.8].forEach(function (fy) {
    var x = r.left + r.width * fx, y = r.top + r.height * fy;
    if (y < 0 || y > window.innerHeight) return;
    tried += 1;
    var top = document.elementFromPoint(x, y);
    if (!top || !el.contains(top)) hidden.push(top ? top.tagName.toLowerCase() + '.' + top.className : 'nothing');
  }); });
  if (tried < 3) found.push([name, 'could not be looked at: only ' + tried + ' points are on the screen']);
  else if (hidden.length) found.push([name, 'is covered by ' + hidden[0] + ' at ' + hidden.length + ' of ' + tried + ' points']);
});
window.scrollTo(0, 0);
return found;
"""


@pytest.mark.parametrize("state", ["soon", "released"])
def test_the_download_pages_fingerprint_button_and_warning_are_uncovered_at_phone_size(state, browser, served):
    server = served[state]
    looked = 0
    for width, height in PHONE_SIZES:
        load(browser, server, "download", width, height, "light")
        problems = browser.execute(VISIBLE_AND_UNCOVERED, DOWNLOAD_MUST_SEE)
        assert problems == [], (state, width, problems)
        looked += len(DOWNLOAD_MUST_SEE)
    assert looked == len(PHONE_SIZES) * len(DOWNLOAD_MUST_SEE)
    # The check can fail: a selector that is not on the page, and a box laid over the button, are both reported.
    load(browser, server, "download", 390, 844, "light")
    assert browser.execute(VISIBLE_AND_UNCOVERED, {"the nothing": ".no-such-part"}) == [["the nothing", "is not on the page"]]
    browser.execute("var b = document.querySelector('.dl-card .btn-big').getBoundingClientRect(); var c = document.createElement('div');"
                    "c.id = 'planted-cover'; c.style.cssText = 'position:absolute;background:#c00;left:' + b.left + 'px;top:' + (b.top + scrollY) + 'px;width:' + b.width + 'px;height:' + b.height + 'px'; document.body.appendChild(c);")
    covered = browser.execute(VISIBLE_AND_UNCOVERED, {"the download button": ".dl-card .btn-big"})
    assert covered and "is covered by div" in covered[0][1], covered


def test_motion_stops_when_the_person_asks_for_less(browser, served):
    server = served["soon"]
    load(browser, server, "index", 1280, 800, "dark", reduced_motion=False)
    moving = browser.execute("return Array.from(document.querySelectorAll('.wire-pulse, .tap')).map(function (e) { return getComputedStyle(e).animationName; })")
    assert moving and all(name != "none" for name in moving), moving  # the check can tell a moving page from a still one
    load(browser, server, "index", 1280, 800, "dark", reduced_motion=True)
    still = browser.execute("return Array.from(document.querySelectorAll('.wire-pulse, .tap')).map(function (e) { return [getComputedStyle(e).animationName, getComputedStyle(e).display]; })")
    assert still and all(name == "none" for name, display in still), still
    assert browser.execute("return getComputedStyle(document.documentElement).scrollBehavior") == "auto"


# =============================================================================================================================
# The launch check's fixes (plan 4, Task 11 Step 1a: launch-check-2026-12-09.md): what a search engine and a slow phone see.
# =============================================================================================================================

PUBLIC_PAGES = {"index.html": f"{SITE_URL}/", "download/index.html": f"{SITE_URL}/download/", "guide/index.html": f"{SITE_URL}/guide/"}
SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"


def canonical_links(page: str) -> list[str]:
    """The addresses a page's canonical links name (``rel`` read as a list of words, in any case)."""
    return [a.get("href") for t, a in tags_of(page) if t == "link" and "canonical" in a.get("rel", "").lower().split()]


def test_each_public_page_names_its_own_address_as_canonical_and_the_404_page_none(soon_site, released_site):
    """Cloudflare keeps ``transcript-shelf-site.pages.dev`` live with the same pages; a canonical link names the real address so
    the second copy is not taken for the site. One link per page, in full, its own page's address; the source and both builds."""
    found = 0
    for root in (SITE, soon_site, released_site):
        for rel, address in PUBLIC_PAGES.items():
            assert canonical_links((root / rel).read_text(encoding="utf-8")) == [address], (root, rel)
            found += 1
        assert canonical_links((root / "404.html").read_text(encoding="utf-8")) == []  # served at any address: it cannot name one
    assert found == 9
    # The check can fail: a page with none, with a second one, with another page's address, and a differently spelled rel.
    assert canonical_links("<head></head>") == []
    assert canonical_links(f'<link rel="canonical" href="{SITE_URL}/"><link rel="canonical" href="{SITE_URL}/x/">') == [f"{SITE_URL}/", f"{SITE_URL}/x/"]
    assert canonical_links(f'<LINK REL="Canonical" href="{SITE_URL}/">') == [f"{SITE_URL}/"]


def robots_fields(text: str) -> list[tuple[str, str]]:
    """The fields of a robots.txt in order, comments and blank lines left out, each field name in lower case."""
    fields = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            name, _, value = line.partition(":")
            fields.append((name.strip().lower(), value.strip()))
    return fields


def test_robots_txt_allows_everything_and_names_the_sitemap_in_full(soon_site, released_site):
    """Cloudflare answers /robots.txt itself (comments only, no sitemap line) when the site has none. The site's own file allows
    everything and names the sitemap by its full address, and nothing else: no ``Disallow``, no other agent."""
    wanted = [("user-agent", "*"), ("allow", "/"), ("sitemap", f"{SITE_URL}/sitemap.xml")]
    seen = 0
    for root in (SITE, soon_site, released_site):
        text = (root / "robots.txt").read_text(encoding="utf-8")  # (a checkout may end its lines either way: the fields are what count)
        assert robots_fields(text) == wanted, root
        seen += 1
    assert seen == 3
    # The check can fail: a file that blocks the site, one with no sitemap line and one with a relative sitemap line are each different.
    assert robots_fields("User-agent: *\nDisallow: /\nSitemap: " + f"{SITE_URL}/sitemap.xml") != wanted
    assert robots_fields("User-agent: *\nAllow: /\n") != wanted
    assert robots_fields("User-agent: *\nAllow: /\nSitemap: /sitemap.xml\n") != wanted
    assert robots_fields("# only comments\n") == []


def sitemap_addresses(text: str) -> list[str]:
    """The addresses a sitemap lists, read as XML in the sitemap namespace (any prefix). A ``lastmod`` or any other child of a
    ``url`` is refused: the file names the pages and nothing else."""
    root = ET.fromstring(text)
    assert root.tag == f"{{{SITEMAP_NS}}}urlset", root.tag
    addresses = []
    for url in root:
        assert url.tag == f"{{{SITEMAP_NS}}}url", url.tag
        assert [child.tag for child in url] == [f"{{{SITEMAP_NS}}}loc"], [child.tag for child in url]
        addresses.append(url[0].text.strip())
    return addresses


def test_the_sitemap_lists_the_three_pages_and_agrees_with_their_canonical_links(soon_site, released_site):
    seen = 0
    for root in (SITE, soon_site, released_site):
        listed = sitemap_addresses((root / "sitemap.xml").read_text(encoding="utf-8"))
        canonical = [canonical_links((root / rel).read_text(encoding="utf-8"))[0] for rel in PUBLIC_PAGES]
        assert listed == canonical == list(PUBLIC_PAGES.values()), root  # the same three, none twice, in the pages' order
        seen += 1
    assert seen == 3
    # The check can fail: a missing page, another site's address, a hand-written lastmod and a plain list are each refused or differ.
    one = '<urlset xmlns="%s"><url><loc>%s/</loc></url></urlset>' % (SITEMAP_NS, SITE_URL)
    assert sitemap_addresses(one) != list(PUBLIC_PAGES.values())
    assert sitemap_addresses(one.replace(SITE_URL, "https://example.invalid")) != [f"{SITE_URL}/"]
    with pytest.raises(AssertionError):
        sitemap_addresses(one.replace("</url>", "<lastmod>2026-12-09</lastmod></url>"))
    with pytest.raises(AssertionError):
        sitemap_addresses(f"<urlset><url><loc>{SITE_URL}/</loc></url></urlset>")  # not in the sitemap namespace
    prefixed = f'<s:urlset xmlns:s="{SITEMAP_NS}"><s:url><s:loc>{SITE_URL}/</s:loc></s:url></s:urlset>'
    assert sitemap_addresses(prefixed) == [f"{SITE_URL}/"]  # read by meaning, not by one writer's prefix


def page_title(page: str) -> str:
    found = re.findall(r"<title>(.*?)</title>", page, re.DOTALL)
    assert len(found) == 1
    return unescape(found[0]).strip()


def descriptions_of(page: str) -> list[str]:
    return [a.get("content", "") for t, a in tags_of(page) if t == "meta" and a.get("name", "").lower() == "description"]


def description_problems(text: str) -> list[str]:
    """A description is 120 to 160 characters and ends as a whole sentence (a full stop, never a cut-off or an ellipsis)."""
    problems = []
    if not 120 <= len(text) <= 160:
        problems.append(f"{len(text)} characters, not 120 to 160")
    if not text.endswith(".") or text.endswith("...") or text.endswith("…"):
        problems.append("does not end as a whole sentence")
    return problems


def test_titles_and_descriptions_keep_to_their_lengths_and_the_home_page_keeps_its_caveat(soon_site, released_site):
    checked = 0
    for root in (SITE, soon_site, released_site):
        for rel in PUBLIC_PAGES:
            page = (root / rel).read_text(encoding="utf-8")
            assert 10 <= len(page_title(page)) <= 60, (rel, len(page_title(page)), page_title(page))
            found = descriptions_of(page)
            assert len(found) == 1 and description_problems(found[0]) == [], (root, rel, found, [description_problems(d) for d in found])
            checked += 1
        home = descriptions_of((root / "index.html").read_text(encoding="utf-8"))[0]
        assert "early preview" in home.lower(), home  # a shortened description still says what this is
    assert checked == 9
    assert 10 <= len(page_title((SITE / "404.html").read_text(encoding="utf-8"))) <= 60
    # The check can fail: the lengths the launch check found (183 and 85), a text cut off mid-sentence and one ending in an ellipsis.
    assert description_problems("x" * 183 + ".") and description_problems("x" * 84 + ".")
    assert description_problems("A" * 140 + " and then") and description_problems("A" * 140 + "...")
    assert description_problems("A" * 120 + ".") == [] and description_problems("A" * 159 + ".") == []
    assert description_problems("A" * 160 + ".") != []


def test_the_404_page_asks_search_engines_not_to_index_it_and_no_other_page_does(soon_site, released_site):
    """Cloudflare shows the 404 page at ``/404`` with status 200 too (``/404.html`` redirects there), so it must not be indexed."""
    def robots_of(page: str) -> list[str]:
        return [a.get("content", "").lower().replace(" ", "") for t, a in tags_of(page) if t == "meta" and a.get("name", "").lower() == "robots"]

    seen = 0
    for root in (SITE, soon_site, released_site):
        assert robots_of((root / "404.html").read_text(encoding="utf-8")) == ["noindex"], root
        for rel in PUBLIC_PAGES:
            assert robots_of((root / rel).read_text(encoding="utf-8")) == [], (root, rel)  # the real pages stay indexable
        seen += 1
    assert seen == 3
    assert robots_of("<head></head>") == [] and robots_of('<meta name="ROBOTS" content="NoIndex, nofollow">') == ["noindex,nofollow"]


def loading_problems(page: str, hero: bool) -> list[str]:
    """Every screenshot of a page: the top one (``hero``) loads at once with high priority; every other one waits until it is near
    the screen. ``width`` and ``height`` stay on each."""
    images = [a for t, a in tags_of(page) if t == "img"]
    problems = []
    for at, attrs in enumerate(images):
        top = hero and at == 0
        if attrs.get("loading", "").lower() != ("" if top else "lazy"):
            problems.append(f"image {at + 1} has loading={attrs.get('loading')!r}")
        if attrs.get("fetchpriority", "").lower() != ("high" if top else ""):
            problems.append(f"image {at + 1} has fetchpriority={attrs.get('fetchpriority')!r}")
        if not (attrs.get("width") and attrs.get("height")):
            problems.append(f"image {at + 1} lost its width or height")
    return problems


def test_the_top_screenshot_loads_first_and_every_other_one_waits(soon_site, released_site):
    counts = {}
    for root in (SITE, soon_site, released_site):
        for rel, hero in (("index.html", True), ("download/index.html", False), ("guide/index.html", False), ("404.html", False)):
            page = (root / rel).read_text(encoding="utf-8")
            assert loading_problems(page, hero) == [], (root, rel)
            counts[rel] = len([1 for t, _ in tags_of(page) if t == "img"])
    assert counts == {"index.html": 4, "download/index.html": 0, "guide/index.html": 3, "404.html": 0}, counts
    # The check can fail: an image with no loading, a second one marked high, a lazy hero and a lost size are each found.
    plain = '<img src="/a.png" width="1" height="1" alt="">'
    assert loading_problems(plain, hero=False) and loading_problems(plain, hero=True)
    assert loading_problems(plain.replace("<img", '<img fetchpriority="high" loading="lazy"'), hero=True)
    assert loading_problems(plain.replace("<img", '<img loading="lazy" fetchpriority="high"'), hero=False)
    assert loading_problems('<img loading="lazy" src="/a.png" alt="">', hero=False)
    assert loading_problems('<img fetchpriority="high" src="/a.png" width="1" height="1" alt="">', hero=True) == []


def test_every_inline_icon_names_its_own_size(soon_site):
    """With no stylesheet an inline ``<svg>`` with no size fills the page (the launch check saw the logo draw 1249 px wide), so
    each one carries the width and height the stylesheet gives it."""
    sizes = {}
    for rel in ("index.html", "download/index.html", "guide/index.html", "404.html"):
        page = (soon_site / rel).read_text(encoding="utf-8")
        sizes[rel] = [(a.get("width"), a.get("height")) for t, a in tags_of(page) if t == "svg"]
    assert {rel: len(found) for rel, found in sizes.items()} == {"index.html": 7, "download/index.html": 1, "guide/index.html": 1, "404.html": 1}
    for rel, found in sizes.items():
        for width, height in found:
            assert width and height and re.fullmatch(r"[1-9][0-9]*", width) and re.fullmatch(r"[1-9][0-9]*", height), (rel, width, height)
    # The check can fail: an icon with no size, and one with a size that is not a plain number.
    assert [(a.get("width"), a.get("height")) for t, a in tags_of('<svg viewBox="0 0 24 24"></svg>') if t == "svg"] == [(None, None)]
    assert not re.fullmatch(r"[1-9][0-9]*", "2em")


ICON_PROBE = """
var size = function (s) { var cs = getComputedStyle(s); return [parseFloat(cs.width), parseFloat(cs.height)]; };   // the layout size (a drawing the page scales is still the size it was given)
var icons = Array.from(document.querySelectorAll('svg')).map(function (s) {
  return {attr: [s.getAttribute('width'), s.getAttribute('height')], shown: size(s)};
});
Array.from(document.styleSheets).forEach(function (sheet) { sheet.disabled = true; });
var bare = Array.from(document.querySelectorAll('svg')).map(size);
return {icons: icons, bare: bare};
"""


@pytest.mark.parametrize("state", ["soon", "released"])
def test_the_icons_are_drawn_at_the_size_they_name_with_the_stylesheet_and_without_it(state, browser, served):
    server = served[state]
    looked = 0
    for key in URLS:
        for width, height in SIZES + [(320, 568)]:
            load(browser, server, key, width, height, "light")
            found = browser.execute(ICON_PROBE)
            for icon, bare in zip(found["icons"], found["bare"]):
                named = [float(icon["attr"][0]), float(icon["attr"][1])]
                assert icon["shown"] == named, (key, width, icon)  # the stylesheet gives each icon the size it names
                assert bare == named, (key, width, "without its stylesheet", icon, bare)  # and without it the icon is no larger
                looked += 1
    assert looked == 3 * 10  # ten icons on the four pages, at three sizes (the 404 page's one is in each)


def keyframe_properties(css: str) -> dict[str, set[str]]:
    """Each ``@keyframes`` block's names of properties it sets (read by counting braces, so a nested block is one)."""
    found = {}
    for start in re.finditer(r"@keyframes\s+([\w-]+)\s*\{", css):
        depth, at = 1, start.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(css[at], 0)
            at += 1
        body = css[start.end():at - 1]
        found[start[1]] = set(re.findall(r"([a-z-]+)\s*:", body))
    return found


def test_the_animations_change_only_transform_and_opacity():
    """``left`` and ``top`` lay the page out again every frame; ``transform`` and ``opacity`` do not."""
    found = keyframe_properties((SITE / "styles.css").read_text(encoding="utf-8"))
    assert sorted(found) == ["tap", "travel-x", "travel-y"], sorted(found)
    for name, properties in found.items():
        assert properties and properties <= {"transform", "opacity"}, (name, properties)
    assert keyframe_properties("@keyframes a { 0% { left: 0; opacity: 0; } 100% { left: 100%; } }") == {"a": {"left", "opacity"}}


DOT_PROBE = """
var out = [];
Array.prototype.forEach.call(document.querySelectorAll('.wire'), function (wire) {
  var pulse = wire.querySelector('.wire-pulse'), animation = pulse.getAnimations()[0];
  var vertical = getComputedStyle(pulse).animationName === 'travel-y';
  animation.pause();
  var duration = animation.effect.getComputedTiming().duration;
  var wr = wire.getBoundingClientRect();
  var at = function (fraction) {
    animation.currentTime = duration * fraction;
    var r = pulse.getBoundingClientRect();
    return vertical ? r.top - wr.top : r.left - wr.left;   // where the dot's centre is: the carrier's own start edge
  };
  out.push({name: wire.className, vertical: vertical, length: vertical ? wr.height : wr.width, start: at(0), middle: at(0.5), end: at(0.9999)});
});
return out;
"""


@pytest.mark.parametrize("width, height", [(1280, 800), (1024, 768)])
def test_the_dot_still_travels_the_whole_line_at_its_start_middle_and_end(width, height, browser, served):
    """The dot moves by transform now. Its centre is where it was: at one end, half way (held there), and at the other end, on
    the line across the page at desktop size and down it at tablet size (at phone width the dots are not shown: a route test checks that)."""
    load(browser, served["soon"], "index", width, height, "dark")
    wires = browser.execute(DOT_PROBE)
    assert len(wires) == 2 and all(w["length"] > 40 for w in wires), wires
    assert {w["vertical"] for w in wires} == {width < 1100}, wires
    for wire in wires:
        length = wire["length"]
        assert abs(wire["middle"] - length / 2) <= 1.5, wire
        ends = sorted([wire["start"], wire["end"]])
        assert abs(ends[0]) <= 1.5 and abs(ends[1] - length) <= 3, wire  # one end each (the paste line runs the other way)


UNUSED_PROBE = """
var extra = arguments[0] || [];
var all = [];
var walk = function (rules) {
  Array.prototype.forEach.call(rules, function (rule) {
    if (typeof rule.selectorText === 'string') {
      var depth = 0, current = '';
      for (var i = 0; i < rule.selectorText.length; i++) {
        var c = rule.selectorText[i];
        if (c === '(' || c === '[') depth++; else if (c === ')' || c === ']') depth--;
        if (c === ',' && depth === 0) { all.push(current.trim()); current = ''; } else { current += c; }
      }
      all.push(current.trim());
    } else if (rule.cssRules && !(rule instanceof CSSKeyframesRule) && !(rule instanceof CSSFontFaceRule)) { walk(rule.cssRules); }
  });
};
Array.prototype.forEach.call(document.styleSheets, function (sheet) { walk(sheet.cssRules); });
all = all.concat(extra);
var strip = function (s) { return s.replace(/::?(?:before|after|hover|active|focus-visible|focus-within|focus|visited|selection|placeholder|first-line|first-letter)(?![\\w-])/g, ''); };
var unmatched = [];
all.forEach(function (selector) {
  var s = strip(selector).trim();
  if (!s || /[>+~ ]$/.test(s)) s += '*';
  try { if (!document.querySelector(s)) unmatched.push(selector); } catch (e) { unmatched.push(selector + '  (not readable: ' + e.message + ')'); }
});
return {total: all.length, unmatched: unmatched};
"""


def test_every_selector_in_the_stylesheet_matches_something_on_some_page(browser, served):
    """A selector no page uses is dead weight on every phone (the launch check found five). Each selector, with its state and its
    ``::before``/``::after`` taken off, is looked for on each of the four pages, built both ways (with a release and coming soon:
    the fingerprint's selectors are only in the first); one found on none is reported."""
    unused, total, looked = None, 0, 0
    for state in ("soon", "released"):
        for key in URLS:
            load(browser, served[state], key, 1280, 800, "dark")
            found = browser.execute(UNUSED_PROBE, [])
            total = found["total"]
            unused = set(found["unmatched"]) if unused is None else unused & set(found["unmatched"])
            looked += 1
    assert looked == 8 and total > 150, (looked, total)  # it read the whole sheet, its media queries included
    assert unused == set(), sorted(unused)
    # The check can fire: a selector no page has, and one that is only a pseudo-element of nothing.
    server = served["soon"]
    load(browser, server, "index", 1280, 800, "dark")
    planted = browser.execute(UNUSED_PROBE, [".no-such-class-anywhere", ".no-such-class-anywhere::after"])
    assert [s for s in planted["unmatched"] if "no-such-class-anywhere" in s] == [".no-such-class-anywhere", ".no-such-class-anywhere::after"]


# =============================================================================================================================
# The route lines at phone width (plan 4, Task 11 Step 3): one rail in one place, the phone's line joins it in one rounded
# corner, each branch ends at its stop, and the hero's rail turns into the laptop (one rounded corner) and ends there, with no
# travelling dot. Above 760 px nothing moves.
# =============================================================================================================================

# Run in the page (boxes in page coordinates): the hero's and the route's rails, the legend's lines and circle centres, the hero's
# rail and its turn into the laptop (the laptop's ::before), the phone's turning box, the travelling dots, and every horizontal route-coloured line of each branch (its top border,
# and its ::before when that is drawn), read from the boxes the browser lays out. Anything the page does not have on this page
# comes back as null or an empty list.
ROUTE_PROBE = """
var sx = window.scrollX, sy = window.scrollY;
var box = function (e) { var r = e.getBoundingClientRect(); return {left: r.left + sx, right: r.right + sx, top: r.top + sy, bottom: r.bottom + sy}; };
var px = function (v) { return parseFloat(v) || 0; };
var alpha = function (v) { return v === 'transparent' ? 0 : (v.indexOf('rgba') === 0 ? parseFloat(v.split(',')[3]) : 1); };
var one = function (css) { return document.querySelector(css); };
var out = {hero: null, heroRail: null, cap: null, lid: null, entry: null, pulses: [], legend: null, route: null, corner: null, branches: []};
if (one('.laptop-lid')) out.lid = box(one('.laptop-lid'));
if (one('.dest')) {
  var db = box(one('.dest')), dp = getComputedStyle(one('.dest'), '::before');
  if (dp.content !== 'none') {
    out.entry = {left: db.left + px(dp.left), right: db.left + px(dp.left) + px(dp.width), top: db.top + px(dp.top), bottom: db.top + px(dp.top) + px(dp.height),
                 border: px(dp.borderBottomWidth), side: px(dp.borderLeftWidth), radius: px(dp.borderBottomLeftRadius)};
  }
}
Array.prototype.forEach.call(document.querySelectorAll('.wire-pulse'), function (p) { out.pulses.push(getComputedStyle(p).display); });
if (one('.hero')) {  // the hero's drawing area: its bottom edge without its own 1 px divider line
  out.hero = box(one('.hero'));
  out.hero.bottom -= px(getComputedStyle(one('.hero')).borderBottomWidth);
}
if (one('.hero-map .wire-paste')) out.heroRail = box(one('.hero-map .wire-paste'));
if (one('.dest-cap')) out.cap = box(one('.dest-cap'));
if (one('.legend ol')) {  // every vertical route-coloured line the legend draws (a side border, or a drawn ::before or ::after), and its circles' centres
  var parts = [one('.legend ol')].concat(Array.prototype.slice.call(document.querySelectorAll('.legend li'))), lines = [];
  parts.forEach(function (part) {
    var cs = getComputedStyle(part);
    ['Left', 'Right'].forEach(function (side) {
      if (cs['border' + side + 'Style'] !== 'none' && px(cs['border' + side + 'Width']) > 0 && alpha(cs['border' + side + 'Color']) > 0) lines.push(part.tagName + ' border-' + side.toLowerCase());
    });
    ['::before', '::after'].forEach(function (pseudo) {
      var pcs = getComputedStyle(part, pseudo);
      if (pcs.content !== 'none' && alpha(pcs.backgroundColor) > 0) lines.push(part.tagName + pseudo + ' fill');
    });
  });
  out.legend = {looked: parts.length, lines: lines, circles: Array.prototype.map.call(document.querySelectorAll('.legend .num'), function (n) { var b = box(n); return (b.left + b.right) / 2; })};
}
if (one('.line')) {
  var lb = box(one('.line')), lp = getComputedStyle(one('.line'), '::before');
  out.route = {left: lb.left + px(lp.left), right: lb.left + px(lp.left) + px(lp.width)};
}
if (one('.wire-phone')) {
  var wp = getComputedStyle(one('.wire-phone'), '::before');
  out.corner = {radius: px(wp.borderBottomRightRadius), right: px(wp.borderRightWidth), bottom: px(wp.borderBottomWidth)};
}
Array.prototype.forEach.call(document.querySelectorAll('.branch'), function (b) {
  var cs = getComputedStyle(b), r = box(b), lines = [];
  if (cs.borderTopStyle !== 'none' && px(cs.borderTopWidth) > 0 && alpha(cs.borderTopColor) > 0) {
    lines.push({what: 'top border', left: r.left, right: r.right, top: r.top, bottom: r.top + px(cs.borderTopWidth)});
  }
  var pcs = getComputedStyle(b, '::before');
  if (pcs.content !== 'none' && pcs.position === 'absolute' && alpha(pcs.backgroundColor) > 0) {
    var left = r.left + px(cs.borderLeftWidth) + px(pcs.left), top = r.top + px(cs.borderTopWidth) + px(pcs.top);
    lines.push({what: 'tie', left: left, right: left + px(pcs.width), top: top, bottom: top + px(pcs.height)});
  }
  var ring = b.querySelector('.branch-ring');
  out.branches.push({ring: ring ? box(ring) : null, lines: lines});
});
return out;
"""

RAIL_TOLERANCE = 1  # px


def route_probe(edge) -> dict:
    return edge.execute(ROUTE_PROBE)


def rail_problems(found: dict) -> list[str]:
    """The hero's rail and the route's rail must have one centre."""
    if not (found["heroRail"] and found["route"]):
        return [f"a rail is missing from the page ({found['heroRail']}, {found['route']})"]
    centres = {"the hero's rail": (found["heroRail"]["left"] + found["heroRail"]["right"]) / 2,
               "the route's rail": (found["route"]["left"] + found["route"]["right"]) / 2}
    if max(centres.values()) - min(centres.values()) > RAIL_TOLERANCE:
        return [f"the rails are not on one line: {centres}"]
    return []


def legend_problems(found: dict) -> list[str]:
    """The legend draws no vertical route line (it is not a part of the route, which restarts its numbering), and its three circles
    are centred on the route's rail."""
    legend, route = found["legend"], found["route"]
    if not (legend and route) or legend["looked"] != 4 or len(legend["circles"]) != 3:
        return [f"the legend or the route's rail is missing or incomplete ({legend}, {route})"]
    problems = [f"the legend draws a route-coloured vertical line: {line}" for line in legend["lines"]]
    rail = (route["left"] + route["right"]) / 2
    problems += [f"a legend circle is centred at {centre:.1f}, not on the route's rail at {rail:.1f}" for centre in legend["circles"]
                 if abs(centre - rail) > RAIL_TOLERANCE]
    return problems


def hero_rail_problems(found: dict) -> list[str]:
    """The hero's rail runs down to where its turn into the laptop starts and goes no further: the turn's lowest line (the centre of
    its bottom border) is the laptop's entry, inside the laptop's height and reaching its left edge, and nothing runs on under the caption."""
    rail, entry, lid, cap = found["heroRail"], found["entry"], found["lid"], found["cap"]
    if not (rail and entry and lid and cap):
        return [f"the hero's rail, its turn into the laptop, the laptop or the caption is missing ({rail}, {entry}, {lid}, {cap})"]
    problems = []
    if abs(rail["bottom"] - entry["top"]) > 1:
        problems.append(f"the hero's rail ends at {rail['bottom']:.1f}, not where its turn into the laptop starts ({entry['top']:.1f})")
    if rail["bottom"] > cap["top"]:
        problems.append(f"the hero's rail runs on under the laptop's caption ({rail['bottom']:.1f} against {cap['top']:.1f})")
    entry_line = entry["bottom"] - entry["border"] / 2
    if not lid["top"] <= entry_line <= lid["bottom"]:
        problems.append(f"the turn's lowest line, {entry_line:.1f}, is not at the laptop's height ({lid['top']:.1f} to {lid['bottom']:.1f})")
    if entry["right"] < lid["left"]:
        problems.append(f"the turn stops at {entry['right']:.1f}, short of the laptop at {lid['left']:.1f}")
    return problems


def dot_problems(found: dict) -> list[str]:
    """No travelling dot is shown at phone width (and the page has two, so that none is not a look at an empty list)."""
    if len(found["pulses"]) != 2:
        return [f"expected the two travelling dots on the page, found {found['pulses']}"]
    return [f"a travelling dot is displayed ({display})" for display in found["pulses"] if display != "none"]


def branch_problems(found: dict, expected: int) -> list[str]:
    """No route-coloured horizontal line reaches further right than its ring; each ring sits on a tie that starts at the main rail."""
    branches = found["branches"]
    if len(branches) != expected or not found["route"] and expected:
        return [f"expected {expected} branches and the route's rail, found {len(branches)} ({found['route']})"]
    problems = []
    for number, branch in enumerate(branches, 1):
        ring = branch["ring"]
        for line in branch["lines"]:
            if line["right"] > ring["right"] + 1:
                problems.append(f"branch {number}: a {line['what']} runs to {line['right']:.1f}, past its ring's right edge {ring['right']:.1f}")
        middle = (ring["top"] + ring["bottom"]) / 2
        tied = [ln for ln in branch["lines"] if abs(ln["left"] - found["route"]["right"]) <= 1 and ln["right"] >= ring["left"] - 1
                and ln["top"] - 1 <= middle <= ln["bottom"] + 1]
        if not tied:
            problems.append(f"branch {number}: its ring is not on a line from the main rail ({branch['lines']}, rail edge {found['route']['right']})")
    return problems


def corner_problems(found: dict) -> list[str]:
    corner, entry = found["corner"], found["entry"]
    if not corner or not entry:
        return [f"the phone's line or the hero's turn into the laptop is missing from the page ({corner}, {entry})"]
    problems = []
    if not (corner["radius"] > 0 and corner["right"] > 0 and corner["bottom"] > 0):
        problems.append(f"the phone's line turns at a square corner ({corner})")
    if not (entry["radius"] > 0 and entry["side"] > 0 and entry["border"] > 0):
        problems.append(f"the hero's rail turns into the laptop at a square corner ({entry})")
    return problems


def test_the_hero_and_the_route_share_one_rail_at_phone_size(browser, served):
    for width, height in PHONE_SIZES:
        load(browser, served["soon"], "index", width, height, "light")
        assert rail_problems(route_probe(browser)) == [], width


def test_the_legend_draws_no_rail_and_its_circles_sit_on_the_routes_at_phone_size(browser, served):
    for width, height in PHONE_SIZES:
        load(browser, served["soon"], "index", width, height, "light")
        assert legend_problems(route_probe(browser)) == [], width


def test_the_heros_rail_turns_into_the_laptop_and_ends_there_at_phone_size(browser, served):
    for width, height in PHONE_SIZES:
        load(browser, served["soon"], "index", width, height, "light")
        assert hero_rail_problems(route_probe(browser)) == [], width


def test_no_travelling_dot_is_shown_at_phone_size(browser, served):
    for width, height in PHONE_SIZES:
        load(browser, served["soon"], "index", width, height, "light")
        assert dot_problems(route_probe(browser)) == [], width


def test_no_branch_line_runs_past_its_stop_and_each_ring_sits_on_a_tie_from_the_rail(browser, served):
    seen = 0
    for key in URLS:
        for width, height in PHONE_SIZES:
            load(browser, served["soon"], key, width, height, "light")
            found = route_probe(browser)
            assert branch_problems(found, 2 if key == "index" else 0) == [], (key, width)
            seen += len(found["branches"])
    assert seen == 2 * len(PHONE_SIZES), seen  # the two branches of the home page, at each width, were looked at


def test_the_phones_line_and_the_heros_rail_turn_in_rounded_corners(browser, served):
    for width, height in PHONE_SIZES:
        load(browser, served["soon"], "index", width, height, "light")
        assert corner_problems(route_probe(browser)) == [], width


# Run in the page: the route's rail (the ``::before`` of the line that holds the stops) and the first stop's marker, as boxes in page
# coordinates. Either is null when the page has none (a rail that is not drawn, or no marker, is a finding, never a pass).
START_PROBE = """
var sx = window.scrollX, sy = window.scrollY;
var px = function (v) { return parseFloat(v) || 0; };
var out = {rail: null, marker: null};
var line = document.querySelector('.line'), marker = document.querySelector('.line .stop .marker');
if (line) {
  var lb = line.getBoundingClientRect(), ps = getComputedStyle(line, '::before');
  if (ps.content !== 'none' && ps.position === 'absolute' && px(ps.width) > 0) {
    out.rail = {top: lb.top + sy + px(ps.top), bottom: lb.top + sy + px(ps.top) + px(ps.height)};
  }
}
if (marker) {
  var mb = marker.getBoundingClientRect();
  if (mb.width > 0 && mb.height > 0) out.marker = {top: mb.top + sy, bottom: mb.bottom + sy};  // a marker that takes no room is not drawn
}
return out;
"""

START_SIZES = PHONE_SIZES + [(1280, 800), (1024, 768), (800, 1000)]  # the phones, the laptop, and the tablet's two looks
START_PAGES = ["index", "download", "guide"]


def start_problems(found: dict) -> list[str]:
    """The route's rail starts at the middle of the first stop's marker: none of it shows above circle 1."""
    rail, marker = found["rail"], found["marker"]
    if not (rail and marker):
        return [f"the route's rail or its first marker is missing from the page ({rail}, {marker})"]
    centre = (marker["top"] + marker["bottom"]) / 2
    problems = []
    if rail["top"] < marker["top"] - RAIL_TOLERANCE:
        problems.append(f"the rail is drawn above the first marker: it starts at {rail['top']:.1f}, the marker's top edge is {marker['top']:.1f}")
    if abs(rail["top"] - centre) > RAIL_TOLERANCE:
        problems.append(f"the rail starts at {rail['top']:.1f}, not at the first marker's centre {centre:.1f}")
    return problems


def test_the_routes_rail_starts_at_the_first_stops_marker_on_every_page_and_width(browser, served):
    seen = 0
    for key in START_PAGES:
        for width, height in START_SIZES:
            load(browser, served["soon"], key, width, height, "light")
            assert start_problems(browser.execute(START_PROBE)) == [], (key, width)
            seen += 1
    assert seen == len(START_PAGES) * len(START_SIZES) == 21, seen  # every page at every width was looked at


def test_the_start_check_fires_on_a_rail_from_the_top_and_on_a_missing_rail_or_marker(browser, soon_site, tmp_path):
    """Copies of the built site, each with one change: the rail drawn from ``top: 0`` again (the old stub), no rail at all, and no
    marker. Each is refused by the start check, at every width and on every page, and the rail from the top by no other route check
    (the phone-width ones are read on the home page); the unchanged copy passes."""
    faults = {"none": "", "rail from the top": ".line::before { top: 0; }", "no rail": ".line::before { content: none; }",
              "no marker": ".line .marker { display: none; }"}
    for name, rule in faults.items():
        site = tmp_path / name.replace(" ", "-")
        shutil.copytree(soon_site, site)
        css = site / "styles.css"
        css.write_text(css.read_text(encoding="utf-8") + "\n" + rule + "\n", encoding="utf-8")
        server = SiteServer(site, HEADERS)
        try:
            for key in START_PAGES:
                for width, height in START_SIZES:
                    load(browser, server, key, width, height, "light")
                    problems = start_problems(browser.execute(START_PROBE))
                    assert bool(problems) == bool(rule), (name, key, width, problems)
                    if name == "rail from the top":
                        assert len(problems) == 2 and all("rail" in p for p in problems), (key, width, problems)
                    if name == "no marker":
                        assert "missing" in problems[0], (key, width, problems)
                    if key == "index" and width <= 760:
                        found = route_probe(browser)
                        others = {"rail": rail_problems(found), "legend": legend_problems(found), "hero": hero_rail_problems(found), "branch": branch_problems(found, 2),
                                  "corner": corner_problems(found), "dots": dot_problems(found)}
                        assert not any(others.values()) or name == "no rail", (name, width, others)  # no other route check fires
        finally:
            server.close()


def test_the_route_checks_fire_on_each_planted_fault_and_on_no_other(browser, soon_site, tmp_path):
    """Copies of the built site with one fault each: the hero's rail 15 px off the route's, the legend's rail back (as a side border
    with the circles kept where they are, and as a drawn ``::before`` on each item), a legend circle moved off the route's rail, the
    phone's square corner, the hero's square turn into the laptop, a branch line across its full width again, the hero's rail running
    on below the laptop, and a travelling dot shown. Each is refused by its own check only, at every phone width, and the legend's
    faults by their own message (a rail back is "draws a route-coloured vertical line" and no circle message; a moved circle is the
    circle message and no line message); the unplanted site passes all of them (so each check can tell the two apart)."""
    faults = {
        "moved rail": ".wire-paste { margin-left: 30px !important; }",
        "legend rail back as a border": ".legend ol { border-left: var(--rail-w) solid var(--route) !important; margin-left: calc(var(--rail-w) * -1) !important; }",
        "legend rail back as a drawn line": (".legend li::before { content: \"\"; position: absolute; top: 0; bottom: 0; width: var(--rail-w); background: var(--route);"
                                             " left: calc(var(--rail-x) - var(--rail-w) / 2); }"),
        "moved circle": ".legend .num { left: 15px !important; }",
        "square corner": ".wire-phone::before { border-radius: 0 !important; }",
        "square turn into the laptop": ".dest::before { border-radius: 0 !important; }",
        "long branch line": ".branch, .branch + .branch { border-top-color: var(--route) !important; }",
        "long hero rail": ".wire-paste { grid-row: 1 / 5 !important; margin-bottom: calc(-2 * var(--rail-w)) !important; }",
        "dot shown": ".wire-pulse { display: block !important; }",
    }
    wanted = {"moved rail": "rail", "legend rail back as a border": "legend", "legend rail back as a drawn line": "legend", "moved circle": "legend", "square corner": "corner", "square turn into the laptop": "corner", "long branch line": "branch",
              "long hero rail": "hero", "dot shown": "dots"}
    for name, rule in [("none", None)] + list(faults.items()):
        site = tmp_path / name.replace(" ", "-")
        shutil.copytree(soon_site, site)
        if rule:
            css = site / "styles.css"
            css.write_text(css.read_text(encoding="utf-8") + f"\n@media (max-width: 760px) {{ {rule} }}\n", encoding="utf-8")
        server = SiteServer(site, HEADERS)
        try:
            for width, height in PHONE_SIZES:
                load(browser, server, "index", width, height, "light")
                found = route_probe(browser)
                got = {"rail": rail_problems(found), "legend": legend_problems(found), "hero": hero_rail_problems(found), "branch": branch_problems(found, 2), "corner": corner_problems(found),
                       "dots": dot_problems(found)}
                fired = sorted(key for key, problems in got.items() if problems)
                assert fired == ([wanted[name]] if rule else []), (name, width, got)
                said_line = any("draws a route-coloured vertical line" in problem for problem in got["legend"])
                said_circle = any("legend circle is centred" in problem for problem in got["legend"])
                if name.startswith("legend rail back"):
                    assert said_line and not said_circle, (name, width, got["legend"])
                if name == "moved circle":
                    assert said_circle and not said_line, (name, width, got["legend"])
        finally:
            server.close()


# Run in the page: for each part of the route's drawing, its box and the style values that lay it out, as one text, so that a change
# anywhere above 760 px shows as one changed line.
LAPTOP_PROBE = """
var round = function (n) { return Math.round(n * 100) / 100; };
var pseudoProps = ['content', 'position', 'left', 'top', 'right', 'bottom', 'width', 'height', 'marginTop', 'marginRight', 'marginBottom', 'marginLeft',
                   'borderTopWidth', 'borderRightWidth', 'borderBottomWidth', 'borderLeftWidth', 'borderTopColor', 'borderBottomColor', 'borderBottomRightRadius', 'backgroundColor'];
var out = {};
// What follows the content is not read: a box sized by its content (its height follows the words and pictures in it) is read for where
// it is and how wide, not how tall, and the top, bottom and height that a pseudo-element, a ring or such a box takes from the box around
// it are left out (a ring is a circle: its width holds its size). A copy change must not read as the route moving.
var contentSized = ['.line', '.wire-paste', '.branch', '.dest', '.legend ol'];
var vertical = ['top', 'bottom', 'height'];
var add = function (name, e, pseudo, sized, noVertical) {
  var cs = getComputedStyle(e, pseudo || null), r = e.getBoundingClientRect();
  var values = pseudo ? [] : (sized ? [round(r.left + scrollX), round(r.width)] : [round(r.left + scrollX), round(r.width), round(r.height)]);
  pseudoProps.forEach(function (p) { if (!(noVertical && vertical.indexOf(p) >= 0)) values.push(cs[p]); });
  out[name] = values.join(' | ');
};
[['.wire-paste', ['::before', '::after']], ['.wire-phone', ['::before', '::after']], ['.dest', ['::before', '::after']], ['.legend ol', []], ['.legend .num', []],
 ['.branch', ['::before', '::after']], ['.branch-ring', []], ['.line', ['::before']]].forEach(function (pair) {
  Array.prototype.forEach.call(document.querySelectorAll(pair[0]), function (e, i) {
    var sized = contentSized.indexOf(pair[0]) >= 0;
    add(pair[0] + ' #' + i, e, null, sized, sized || pair[0] === '.branch-ring');
    pair[1].forEach(function (pseudo) { add(pair[0] + ' #' + i + pseudo, e, pseudo, false, true); });
  });
});
return out;
"""

# What LAPTOP_PROBE read at each width (as text) on the page as it was before this change (main at 0a0e655), in the dark theme.
LAPTOP_BASELINE = json.loads((ROOT / "tests" / "data" / "site_route_above_760px.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("width, height", [(1280, 800), (1024, 768), (800, 1000)])
def test_nothing_above_760_px_has_moved(width, height, browser, served):
    """The boxes and the laid-out styles of the route's drawing at laptop and tablet widths are what the page had before the
    phone's fix (800 px is the 761 to 1000 px look, kept as it was)."""
    load(browser, served["soon"], "index", width, height, "dark")
    now = browser.execute(LAPTOP_PROBE)
    recorded = LAPTOP_BASELINE.get(str(width))
    assert len(now) > 20 and recorded and len(recorded) == len(now), (width, len(now))  # it read the page, and there is a record to hold it to
    assert now == recorded


def test_the_laptop_width_check_fires_on_a_change_above_760_px(browser, soon_site, tmp_path):
    """A copy of the built site with the phone line's vertical 2 px wider at laptop width, and one with the legend's rail moved at
    tablet width, each differ from the record at their width; the unchanged copy does not, and nor does one whose text is longer (the
    route is taller, nothing in it has moved)."""
    faults = {"none": "", "wider line": "@media (min-width: 761px) { .wire-phone::before { margin-left: -6px !important; } }",
              "moved rail": "@media (min-width: 761px) { .legend ol { margin-left: 15px !important; } }",
              "longer text": ".stop-lead, .branch > p, .legend p { padding-bottom: 40px; }"}
    for name, rule in faults.items():
        site = tmp_path / name.replace(" ", "-")
        shutil.copytree(soon_site, site)
        css = site / "styles.css"
        css.write_text(css.read_text(encoding="utf-8") + "\n" + rule + "\n", encoding="utf-8")
        server = SiteServer(site, HEADERS)
        try:
            differing = 0
            for width, height in [(1280, 800), (1024, 768)]:
                load(browser, server, "index", width, height, "dark")
                differing += browser.execute(LAPTOP_PROBE) != LAPTOP_BASELINE[str(width)]
        finally:
            server.close()
        assert (differing == 0) == (name in ("none", "longer text")), (name, differing)


# =============================================================================================================================
# The film on the page (plan "the film on the page", Task 1): one video file, by name and digest, in one shape of tag, beside the
# headline; and a share picture named by the three public pages. The page still runs no script and loads nothing from elsewhere.
# =============================================================================================================================

FILM_RELATIVE = "film/two-fridays-1.mp4"
FILM_DIGEST = "a35239a1ac7b2def7771638521cfc5f684104db7bee3f5a081f3c9f9d1f3b09b"  # the approved film: 1920x1080, 66.3 s, 9,504,454 bytes
FILM_CAPTION = "Two Fridays. 66 seconds, music, no speech."
FILM_SUMMARY = "What happens in the film"
FILM_LABEL = "Two Fridays, a 66-second film about Transcript Shelf"
FILM_LINES = [
    "Sunday: someone saves a cooking video, a pork sinigang recipe, for later.",
    "Friday: they can't find it among 214 saved videos. The pot boils over, and dinner is instant noodles again.",
    "Monday: the video comes up again, and they share it to Transcript Shelf. The laptop writes down what it says and files it in their own folder.",
    "Next Friday: the note is right there. They cook from it step by step, from the onion to the kangkong, and dinner's on.",
    "The last picture says: Transcript Shelf, free for Windows, transcript-shelf.arielmaningas.com.",
]
SHARE_NAMES = ["og:type", "og:site_name", "og:title", "og:description", "og:url", "og:image", "og:image:type", "og:image:width",
               "og:image:height", "og:image:alt", "twitter:card"]
SHARE_ALT = "Transcript Shelf, free for Windows: four books leaning on a kitchen counter beside a jar and an onion."
LICENCE_TEXT = """The film "Two Fridays", its cover picture and its share picture (the files in this folder)
Copyright (c) 2026 Ariel Maningas. All rights reserved.

They are not under the MIT License that covers the code of Transcript Shelf.
You may watch the film here, link to this site, and show the share picture with a link to it.
Please ask before you copy the film elsewhere, change it or use a part of it.

Music: made with Eleven Music (ElevenLabs) for this film, under ElevenLabs' terms. It may not be taken out of the film and
used on its own.
Sound effects: from Pixabay, under the Pixabay Content License.
Typeface: IBM Plex, under the SIL Open Font License 1.1 (../fonts/OFL.txt).
"""
README_MIT_SENTENCE = "Transcript Shelf is released under the MIT License: see [LICENSE](LICENSE)."
README_FILM_SENTENCE = ("The film on the website, its pictures and its music are not under that license: "
                        "see [site/film/LICENCE.txt](site/film/LICENCE.txt).")
FILM_LICENCE_LINE = "The film, its pictures and its music are not under the code's licence."
FILM_LICENCE_LINK = "What you may do with them"


def swap(text: str, old: str, new: str) -> str:
    """``text`` with its one ``old`` changed to ``new``: a plant that changed nothing, or changed two places, is not a plant."""
    assert text.count(old) == 1 and old != new, (old[:60], text.count(old))
    return text.replace(old, new)


def test_the_build_publishes_one_video_by_name_and_digest(world):
    film = (SITE / FILM_RELATIVE).read_bytes()
    assert len(film) == 9_504_454 and sha256_of(film) == FILM_DIGEST
    assert sb().FILM == {FILM_RELATIVE: FILM_DIGEST}
    assert sb().FILM_COVER == COVER_PATH and sb().SHARE_PICTURE == SHARE_URL
    assert ".mp4" not in sb().PUBLISHED_SUFFIXES  # the film is let in as that path with that digest, never as a kind of file
    control = world(tag=None)
    assert control.build(token=None)["state"] == "coming-soon"
    assert (control.out / FILM_RELATIVE).read_bytes() == film  # published byte for byte

    def write(relative: str, data: bytes):
        def plant(w):
            (w.site / relative).parent.mkdir(parents=True, exist_ok=True)
            (w.site / relative).write_bytes(data)
        return plant

    def move(relative: str):
        def plant(w):
            (w.site / relative).parent.mkdir(parents=True, exist_ok=True)
            (w.site / FILM_RELATIVE).rename(w.site / relative)
        return plant

    middle = len(film) // 2
    faults = {
        "a changed byte in the middle": (write(FILM_RELATIVE, film[:middle] + bytes([film[middle] ^ 1]) + film[middle + 1:]), FILM_RELATIVE),
        "a changed last byte (the whole file is read)": (write(FILM_RELATIVE, film[:-1] + bytes([film[-1] ^ 1])), FILM_RELATIVE),
        "a byte added": (write(FILM_RELATIVE, film + b"\0"), FILM_RELATIVE),
        "a byte missing": (write(FILM_RELATIVE, film[:-1]), FILM_RELATIVE),
        "an empty file": (write(FILM_RELATIVE, b""), FILM_RELATIVE),
        "a second .mp4 beside it": (write("film/other.mp4", film), "film/other.mp4"),
        "the same bytes in capitals, as .MP4": (write("film/OTHER.MP4", film), "film/OTHER.MP4"),
        "the film under another name": (move("film/two-fridays-2.mp4"), "film/two-fridays-2.mp4"),
        "the film's name in another case": (move("film/Two-Fridays-1.mp4"), "film/Two-Fridays-1.mp4"),
        "the film in another folder": (move("shots/two-fridays-1.mp4"), "shots/two-fridays-1.mp4"),
        "the film at the site's root": (move("two-fridays-1.mp4"), "two-fridays-1.mp4"),
        "a .webm": (write("film/two-fridays-1.webm", film), "film/two-fridays-1.webm"),
        "a .mov": (write("film/two-fridays-1.mov", film), "film/two-fridays-1.mov"),
    }
    for label, (plant, fragment) in faults.items():
        w = world(tag=None)
        plant(w)
        w.refused(fragment)  # and nothing is written: no output, no half-made folder
    assert len(faults) == 13
    assert world(tag=None).build(token=None)["state"] == "coming-soon"  # unplanted, the same copy builds: each refusal is its one fault


def test_a_video_is_allowed_in_one_shape_only(world):
    page = (SITE / "index.html").read_text(encoding="utf-8")
    block = re.search(r"<video\b.*?</video>", page, re.DOTALL)[0]
    start = re.match(r"<video\b[^>]*>", block)[0]
    source = re.search(r"<source\b[^>]*>", block)[0]
    assert page.count("<video") == 1 and page.count("<source src=") == 1
    assert sb().html_problems(page) == []  # the committed page is in the one shape
    faults = {
        "autoplay": (swap(page, start, swap(start, "<video ", "<video autoplay ")), "autoplay"),
        "loop": (swap(page, start, swap(start, "<video ", "<video loop ")), "loop"),
        "muted": (swap(page, start, swap(start, "<video ", "<video muted ")), "muted"),
        "an attribute the list does not name": (swap(page, start, swap(start, "<video ", '<video crossorigin="anonymous" ')), "crossorigin"),
        "a src on the video": (swap(page, start, swap(start, "<video ", f'<video src="{FILM_PATH}" ')), "<video src>"),
        "no controls": (swap(page, start, swap(start, " controls", "")), "no controls"),
        "preload auto": (swap(page, start, swap(start, 'preload="none"', 'preload="auto"')), "preload"),
        "preload metadata": (swap(page, start, swap(start, 'preload="none"', 'preload="metadata"')), "preload"),
        "no preload": (swap(page, start, swap(start, ' preload="none"', "")), "preload"),
        "a poster from another address": (swap(page, start, swap(start, COVER_PATH, "https://example.invalid/c.png")), "poster"),
        "a protocol-relative poster": (swap(page, start, swap(start, COVER_PATH, "//example.invalid/c.png")), "poster"),
        "another poster of the site": (swap(page, start, swap(start, COVER_PATH, "/shots/read-dark.png")), "poster"),
        "no poster": (swap(page, start, swap(start, f' poster="{COVER_PATH}"', "")), "poster"),
        "a source from another address": (swap(page, source, swap(source, FILM_PATH, "https://example.invalid/f.mp4")), "<source src="),
        "a protocol-relative source": (swap(page, source, swap(source, FILM_PATH, "//example.invalid/f.mp4")), "<source src="),
        "another file of the site as the source": (swap(page, source, swap(source, FILM_PATH, "/film/other.mp4")), "<source src="),
        "the film's name in another case": (swap(page, source, swap(source, FILM_PATH, "/film/Two-Fridays-1.mp4")), "<source src="),
        "a source with another type": (swap(page, source, swap(source, "video/mp4", "video/webm")), "<source type="),
        "a source with no type": (swap(page, source, swap(source, ' type="video/mp4"', "")), "<source type="),
        "a second source": (swap(page, source, source + source), "2 <source src> beside 1 <video>"),
        "a second video": (swap(page, block, block + block), "more than one <video>"),
        "a track": (swap(page, "</video>", '<track src="/film/x.vtt" kind="captions"></video>'), "<track> is not allowed"),
        "an audio": (swap(page, "</video>", '</video><audio src="/film/x.mp3"></audio>'), "<audio> is not allowed"),
        "a video on a page with no source": (swap(page, source, ""), "0 <source src> beside 1 <video>"),
        "a source with a src and no video": (swap(page, block, source), "1 <source src> beside 0 <video>"),
    }
    for label, (planted, fragment) in faults.items():
        assert planted != page, label
        problems = sb().html_problems(planted)
        assert any(fragment in problem for problem in problems), (label, fragment, problems)
    assert len(faults) == 25
    # In an SVG no video and no source is allowed, not even the one shape the page holds; on a page the same text is.
    for label, text in {"the page's own video": block, "a source alone": source}.items():
        problems = sb().html_problems(f"<svg>{text}</svg>", page=False)
        assert any("in an SVG" in problem for problem in problems), (label, problems)
    assert sb().html_problems(f"<html><body>{block}</body></html>") == []
    svg = world(tag=None)
    (svg.site / "shots" / "film.svg").write_text(f'<svg xmlns="http://www.w3.org/2000/svg">{block}</svg>', encoding="utf-8")
    svg.refused("<video> is not allowed in an SVG")  # the build reads an SVG as one, not as a page
    # A page holding two pictures with a source each (srcset, as the screenshots have) is judged as it was: not a video's source.
    assert sb().html_problems('<picture><source media="(prefers-color-scheme: light)" srcset="/shots/board-light.png"></picture>') == []
    assert sb().html_problems('<picture><source srcset="https://example.invalid/a.png"></picture>')


def test_a_meta_tag_names_no_other_address():
    pages = {rel: (SITE / rel).read_text(encoding="utf-8") for rel in PUBLIC_PAGES}
    for rel, page in pages.items():
        assert sb().html_problems(page) == [], rel  # the committed tags pass
        assert page.count('<meta property="og:image" content=') == 1, rel
    index = pages["index.html"]

    def add(tag: str) -> str:
        return swap(index, "</head>", tag + "\n</head>")

    other = "https://example.invalid/x.png"
    faults = {
        "an og:image naming another site": (swap(index, f'<meta property="og:image" content="{SHARE_URL}">',
                                                 f'<meta property="og:image" content="{other}">'), "share picture"),
        "an og:url naming another site": (swap(index, f'<meta property="og:url" content="{SITE_URL}/">', '<meta property="og:url" content="https://example.invalid/">'),
                                          "three pages"),
        "an og:url naming a page the site does not have": (swap(index, f'<meta property="og:url" content="{SITE_URL}/">',
                                                                f'<meta property="og:url" content="{SITE_URL}/nowhere/">'), "three pages"),
        "an og:url that is only a path": (swap(index, f'<meta property="og:url" content="{SITE_URL}/">', '<meta property="og:url" content="/">'), "three pages"),
        "an og:image that is only a path": (swap(index, f'<meta property="og:image" content="{SHARE_URL}">',
                                                 '<meta property="og:image" content="/film/share-1.png">'), "share picture"),
        "an og:image of another picture of the site": (swap(index, f'<meta property="og:image" content="{SHARE_URL}">',
                                                           f'<meta property="og:image" content="{SITE_URL}/film/cover-1.png">'), "share picture"),
        "an og:image protocol-relative": (swap(index, f'<meta property="og:image" content="{SHARE_URL}">',
                                               '<meta property="og:image" content="//example.invalid/x.png">'), "address"),
        "an og:image that only looks like a path": (swap(index, f'<meta property="og:image" content="{SHARE_URL}">',
                                                         '<meta property="og:image" content="/\\other.example/x.png">'), "share picture"),
        "an og:image with its name in capitals": (swap(index, f'<meta property="og:image" content="{SHARE_URL}">',
                                                       f'<meta property="OG:Image" content="{other}">'), "share picture"),
        "an og:image named by name, not property": (swap(index, f'<meta property="og:image" content="{SHARE_URL}">',
                                                         f'<meta name="og:image" content="{other}">'), "share picture"),
        "a twitter:image naming another site": (add(f'<meta name="twitter:image" content="{other}">'), "share picture"),
        "a twitter:image protocol-relative": (add('<meta name="twitter:image" content="//example.invalid/x.png">'), "address"),
        "a twitter:image:src that only looks like a path": (add('<meta name="twitter:image:src" content="/\\other.example/x.png">'), "share picture"),
        "an og:image:url that only looks like a path": (add('<meta property="og:image:url" content="/\\other.example/x.png">'), "share picture"),
        "an og:image:secure_url naming another site": (add(f'<meta property="og:image:secure_url" content="{other}">'), "share picture"),
        "another meta tag naming another site": (add('<meta name="description" content="https://example.invalid/">'), "address"),
        "an address with spaces round it": (add(f'<meta name="x" content="  {other}  ">'), "address"),
        "a refresh": (add('<meta http-equiv="refresh" content="0">'), "http-equiv"),
    }
    for label, (planted, fragment) in faults.items():
        assert planted != index, label
        problems = sb().html_problems(planted)
        assert any(fragment in problem for problem in problems), (label, fragment, problems)
    assert len(faults) == 18
    # The site's own addresses pass, on a tag of any of these names and in any letter case.
    for label, tag in {"the share picture as twitter:image": f'<meta name="twitter:image" content="{SHARE_URL}">',
                       "the share picture as og:image:url, in capitals": f'<meta property="OG:IMAGE:URL" content=" {SHARE_URL} ">',
                       "the download page as og:url": f'<meta property="og:url" content="{SITE_URL}/download/">',
                       "a size": '<meta property="og:image:width" content="1200">'}.items():
        assert sb().html_problems(add(tag)) == [], label


def test_a_tag_that_repeats_an_attribute_is_refused():
    page = (SITE / "index.html").read_text(encoding="utf-8")
    start = re.search(r"<video\b[^>]*>", page)[0]
    source = re.search(r"<source src=[^>]*>", page)[0]
    picture = re.search(r'<meta property="og:image" content="[^"]*">', page)[0]
    link = '<a href="/download/">'  # the header's own link to the download page
    other = "https://example.invalid"
    faults = {
        "a second preload after auto": (start, swap(start, 'preload="none"', 'preload="auto" preload="none"')),
        "a repeat in another letter case": (start, swap(start, 'preload="none"', 'PRELOAD="auto" preload="none"')),
        "a second src after another site's": (source, swap(source, f'src="{FILM_PATH}"', f'src="{other}/f.mp4" src="{FILM_PATH}"')),
        "a second content after another site's picture": (picture, swap(picture, f'content="{SHARE_URL}"', f'content="{other}/x.png" content="{SHARE_URL}"')),
        "a repeated href on a link": (link, swap(link, 'href="/download/"', f'href="{other}/" href="/download/"')),
    }
    for label, (original, planted) in faults.items():
        text = swap(page, original, planted)
        problems = sb().html_problems(text)
        assert any("twice" in problem for problem in problems), (label, problems)  # refused on a page
        in_svg = sb().html_problems(f"<svg>{planted}</svg>", page=False)
        assert any("twice" in problem for problem in in_svg), (label, in_svg)  # and in an SVG
        assert repeats_of(text), label  # the tests' own reader reports it too
    assert len(faults) == 5
    # Why: Python's reader keeps the last of two equal attributes, a browser the first. Read by Python the planted video says
    # preload="none", and a browser would preload the film.
    planted_video = [a for t, a in tags_of(swap(start, 'preload="none"', 'preload="auto" preload="none"')) if t == "video"][0]
    assert planted_video["preload"] == "none"
    # The committed pages hold none (each was read: it holds tags).
    assert len(tags_of(page)) > 50 and sb().html_problems(page) == [] and repeats_of(page) == []
    for rel in ("download/index.html", "guide/index.html", "404.html"):
        text = (SITE / rel).read_text(encoding="utf-8")
        assert len(tags_of(text)) > 20 and repeats_of(text) == [] and sb().html_problems(text) == [], rel
    assert repeats_of('<p class="a" id="b" class="c">') == ["<p> names class twice"]


def share_tags(page: str) -> list[tuple[str, str, str]]:
    """(the attribute that names it, its name, its content) of every tag of the og: and twitter: families."""
    found = []
    for tag, attrs in tags_of(page):
        key = "property" if "property" in attrs else "name"
        if tag == "meta" and attrs.get(key, "").lower().startswith(("og:", "twitter:")):
            found.append((key, attrs[key], attrs.get("content", "")))
    return found


def share_problems(page: str, address: str) -> list[str]:
    """What is wrong with a public page's share tags: each of the eleven once, with the page's own title, description and address."""
    tags = share_tags(page)
    names = [name for _, name, _ in tags]
    problems = [f"{name} is there {names.count(name)} times" for name in SHARE_NAMES if names.count(name) != 1]
    problems += [f"{name} is not one of the eleven" for name in names if name not in SHARE_NAMES]
    wanted = {"og:type": "website", "og:site_name": "Transcript Shelf", "og:title": page_title(page), "og:description": descriptions_of(page)[0],
              "og:url": address, "og:image": SHARE_URL, "og:image:type": "image/png", "og:image:width": "1200", "og:image:height": "630",
              "og:image:alt": SHARE_ALT, "twitter:card": "summary_large_image"}
    for key, name, content in tags:
        if name in wanted and content != wanted[name]:
            problems.append(f"{name} says {content[:60]!r}, not {wanted[name][:60]!r}")
        if name in wanted and key != ("name" if name.startswith("twitter:") else "property"):
            problems.append(f"{name} is named by {key}")
    kinds = [tag for tag, attrs in tags_of(page) if tag == "link" and attrs.get("rel", "").lower() == "canonical" or tag == "meta" and attrs.get(
        "property", attrs.get("name", "")).lower().startswith(("og:", "twitter:"))]
    if kinds[:1] != ["link"]:
        problems.append("the share tags are not after the canonical link")
    return problems


def test_each_public_page_has_its_share_tags_and_the_404_page_none(soon_site, released_site):
    checked = 0
    for root in (SITE, soon_site, released_site):
        for rel, address in PUBLIC_PAGES.items():
            page = (root / rel).read_text(encoding="utf-8")
            assert share_problems(page, address) == [], (root, rel)
            assert len(share_tags(page)) == 11, (root, rel)
            assert canonical_links(page) == [address]
            checked += 1
        assert (root / "film" / "share-1.png").is_file()  # the picture they name is a file of the site
        assert share_tags((root / "404.html").read_text(encoding="utf-8")) == [], root  # served at any address: it cannot name one
    assert checked == 9
    # The check can fail: a missing tag, a doubled one, a title or description that is not the page's own, another page's address,
    # a tag named the wrong way, a tag of a name the page does not hold, and tags before the canonical link are each found.
    page = (SITE / "index.html").read_text(encoding="utf-8")
    address = PUBLIC_PAGES["index.html"]
    one = lambda name: re.search(rf'<meta (?:property|name)="{name}" content="[^"]*">', page)[0]
    assert any("og:type is there 0 times" in p for p in share_problems(swap(page, one("og:type"), ""), address))
    assert any("og:image is there 2 times" in p for p in share_problems(swap(page, one("og:image"), one("og:image") * 2), address))
    assert any("og:title says" in p for p in share_problems(swap(page, one("og:title"), '<meta property="og:title" content="Another">'), address))
    assert any("og:description says" in p for p in share_problems(swap(page, one("og:description"), '<meta property="og:description" content="Another.">'), address))
    assert any("og:url says" in p for p in share_problems(page, f"{SITE_URL}/download/"))
    assert any("named by name" in p for p in share_problems(swap(page, one("og:type"), '<meta name="og:type" content="website">'), address))
    assert any("not one of the eleven" in p for p in share_problems(swap(page, "</head>", '<meta property="og:video" content="x"></head>'), address))
    canonical = f'<link rel="canonical" href="{address}">'
    assert any("after the canonical link" in p for p in share_problems(swap(swap(page, canonical, ""), "</head>", canonical + "</head>"), address))
    assert share_tags("<head></head>") == []


def png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR", "not a PNG with a header first"
    return struct.unpack(">II", data[16:24])


def test_the_films_pictures_have_the_sizes_the_page_names(soon_site):
    cover, share = (SITE / "film" / "cover-1.png").read_bytes(), (SITE / "film" / "share-1.png").read_bytes()
    assert png_size(cover) == (1280, 720) and png_size(share) == (1200, 630)
    # The two pictures are held by digest here (only the film is, in the build): a new picture under the old name would otherwise pass.
    # A new film means new pictures too, each with a new number in its name (docs/TESTING.md), and these digests change with them.
    assert sha256_of(cover) == "cb67113adf832992bd94f31ad335886d84ee5e85ac1847241f00b2f02e9b033b"
    assert sha256_of(share) == "a97d5b92eddd3afcd29ad058a54b9993e1f45dc6d463879d4e3284afa1c4930c"
    assert sha256_of(cover + b" ") != sha256_of(cover)  # a changed byte is not the pinned picture
    assert len(share) < 300_000 and (SITE / FILM_RELATIVE).stat().st_size < 10_000_000
    page = (SITE / "index.html").read_text(encoding="utf-8")
    sizes = {name: content for _, name, content in share_tags(page)}
    assert (int(sizes["og:image:width"]), int(sizes["og:image:height"])) == png_size(share)  # the tags say what the picture is
    assert (SITE / "film" / "cover-1.png").read_bytes() == (soon_site / "film" / "cover-1.png").read_bytes()  # and the build keeps it
    # The check can fail: a picture of another size, and something that is not a PNG.
    assert png_size(cover) != (1200, 630) and png_size(share) != (1280, 720)
    with pytest.raises(AssertionError):
        png_size(b"not a picture at all, not a picture at all")


def test_the_test_server_sends_pieces_of_the_film_as_the_live_host_does(soon_site):
    """A request for two bytes of the film is answered 206 with those two bytes, as iPhones need; without this the server could send the
    whole film with 200 and every play test would still pass."""
    film = (SITE / FILM_RELATIVE).read_bytes()
    server = SiteServer(soon_site, HEADERS)
    connection = http.client.HTTPConnection("127.0.0.1", int(server.origin.rsplit(":", 1)[1]), timeout=60)
    try:
        connection.request("GET", FILM_PATH, headers={"Range": "bytes=0-1"})
        answer = connection.getresponse()
        body = answer.read()
        assert answer.status == 206 and len(body) == 2 and body == film[:2], (answer.status, len(body))
        assert answer.getheader("Content-Range") == f"bytes 0-1/{len(film)}" == "bytes 0-1/9504454"
        assert answer.getheader("Content-Length") == "2" and answer.getheader("Accept-Ranges") == "bytes"
        # The host sends a font whole, whatever is asked (the page's fonts are not played), and the film whole when no piece is asked.
        connection.request("GET", "/fonts/IBMPlexSans-Regular.ttf", headers={"Range": "bytes=0-1"})
        answer = connection.getresponse()
        assert answer.status == 200 and len(answer.read()) > 1000
        connection.request("GET", FILM_PATH)
        answer = connection.getresponse()
        assert answer.status == 200 and len(answer.read()) == len(film) and answer.getheader("Content-Range") is None
    finally:
        connection.close()
        server.close()


def readme_names_the_film_licence(readme: str) -> bool:
    section = re.split(r"^## ", readme.replace("\r\n", "\n"), flags=re.MULTILINE)
    licence = [part for part in section if part.startswith("License\n")]
    # The exception comes directly after the MIT sentence, not at the end of the paragraph (where "that" read as the installer's notices).
    return (len(licence) == 1 and f"{README_MIT_SENTENCE} {README_FILM_SENTENCE}" in " ".join(licence[0].split())
            and (ROOT / "site" / "film" / "LICENCE.txt").is_file())


def test_the_films_licence_note_is_published_and_the_readme_names_it(soon_site, released_site):
    assert (SITE / "film" / "LICENCE.txt").read_bytes() == LICENCE_TEXT.encode("utf-8")  # LF only: the attribute below keeps it so
    for root in (soon_site, released_site):
        assert (root / "film" / "LICENCE.txt").read_bytes() == LICENCE_TEXT.encode("utf-8"), root
    assert (SITE / "fonts" / "OFL.txt").is_file()  # the note's relative link
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert readme_names_the_film_licence(readme)
    # No line ending may be changed in the film or the note (the film is held to its digest): a rule for the folder.
    rules = [line.split() for line in (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith("#")]
    assert ["site/film/*", "-text"] in rules, rules
    # The check can fail: a README without the sentence, with it in another section, and a link to another file.
    # (The README wraps its lines, so the sentence is found whatever its line breaks are.)
    wrapped = re.compile(r"\s+".join(re.escape(word) for word in README_FILM_SENTENCE.split()))
    without = wrapped.sub("", readme)
    assert without != readme and not readme_names_the_film_licence(without)
    moved = without + "\n## Elsewhere\n" + README_FILM_SENTENCE + "\n"
    assert not readme_names_the_film_licence(moved)
    at_the_end = re.sub(r"(Deno\), which the installer does not contain\.)", lambda found: found[1] + " " + README_FILM_SENTENCE, without, count=1)
    assert at_the_end != without and not readme_names_the_film_licence(at_the_end)  # in the licence section, but not after the MIT sentence
    assert not readme_names_the_film_licence(readme.replace("site/film/LICENCE.txt", "site/film/NOTE.txt"))
    assert not [line for line in rules if line == ["site/film/NOTE", "-text"]]


@pytest.mark.parametrize("state", ["soon", "released"])
def test_the_home_page_says_what_the_film_shows(state, soon_site, released_site):
    out = soon_site if state == "soon" else released_site
    page = built_pages(out)["index"]
    text = text_of(page)
    assert FILM_CAPTION in text and FILM_SUMMARY in text
    details = re.search(r'<details class="film-text">(.*?)</details>', page, re.DOTALL)[1]
    lines = [" ".join(unescape(re.sub(r"<[^>]+>", "", item)).split()) for item in re.findall(r"<li>(.*?)</li>", details, re.DOTALL)]
    assert lines == FILM_LINES, lines  # the five lines, word for word and in order
    # After the list, inside the same <details>: where the film's licence is said, with a link to the note (an exception to the MIT
    # licence that the footer's "Licence (MIT)" would otherwise leave unsaid).
    note = re.search(r"</ol>\s*<p>(.*?)</p>\s*$", details, re.DOTALL)
    assert note and " ".join(unescape(re.sub(r"<[^>]+>", "", note[1])).split()) == f"{FILM_LICENCE_LINE} {FILM_LICENCE_LINK}", details[-300:]
    assert [(a["href"], t) for t, a in tags_of(note[1]) if t == "a"] == [("/film/LICENCE.txt", "a")]
    assert (soon_site / "film" / "LICENCE.txt").is_file() and (out / "film" / "LICENCE.txt").is_file()  # and the link leads to a file
    video = [a for t, a in tags_of(page) if t == "video"]
    assert len(video) == 1 and video[0]["aria-label"] == FILM_LABEL
    figure = re.search(r'<figure class="film-player" id="film">(.*?)</figure>', page, re.DOTALL)[1]
    assert FILM_CAPTION in text_of(figure) and "<video" in figure and "<details" in figure
    # The slot near the end of the route is gone, in either state: no "Coming soon" and no heading of it is left on the page.
    assert "Coming soon" not in text and "coming soon" not in text.lower() and "The whole route in a short film" not in text
    assert "id=\"sf\"" not in page and "film-slot" not in page.lower()
    # The check can fail: a changed line, a missing line and the old words are each told apart.
    assert [line.replace("214", "215") for line in FILM_LINES] != lines
    assert FILM_LINES[:-1] != lines and "Coming soon" in text_of("<p>Coming soon</p>")


# ---- the film beside the headline, in the browser ----------------------------------------------------------------------------

# What the page's headline and the gap above the map were on main (d54ca75), read in Edge before the first edit of this task. At 1000
# px and under both are kept as they were; above it the headline is smaller (and the gap is the 148 px the labels above the map need).
BASELINE_HEADLINE = {1000: "54px", 800: "43.2px", 390: "36.66px", 320: "32px"}
BASELINE_GAP = {1100: "48px", 1000: "48px", 800: "48px", 390: "40px"}
BASELINE_WIDE_HEADLINE = {1280: 69.12, 1440: 72.0}

FILM_PROBE = """
var one = function (s) { return document.querySelector(s); };
var box = function (e) { if (!e) return null; var b = e.getBoundingClientRect(); return {left: b.left, right: b.right, top: b.top, bottom: b.bottom, width: b.width, height: b.height}; };
var button = one('.btn-film'), words = one('.hero-copy > div'), film = one('.film-player'), map = one('.hero-map');
var tags = Array.prototype.map.call(document.querySelectorAll('.node-tag'), function (e) { return e.getBoundingClientRect().top; });
return {
  words: box(words), line: box(one('.hero-line')), film: box(film), frame: box(one('.film-frame')), video: box(one('video')), copy: box(one('.hero-copy')),
  map: box(map), summary: box(one('.film-text summary')), button: box(button), buttonShown: !!button && getComputedStyle(button).display !== 'none',
  buttonHref: button ? button.getAttribute('href') : null, target: document.getElementById('film') === film,
  order: [words.compareDocumentPosition(film) & 4, film.compareDocumentPosition(map) & 4],
  phrase: {display: getComputedStyle(one('.hero-line em')).display, boxes: one('.hero-line em').getClientRects().length},
  fit: getComputedStyle(one('video')).objectFit, open: one('.film-text').open, licenceLink: box(one('.film-text p a')),
  marker: {display: getComputedStyle(one('.film-text summary')).display, type: getComputedStyle(one('.film-text summary')).listStyleType},
  fontSize: getComputedStyle(one('.hero-line')).fontSize, gap: getComputedStyle(map).marginTop, tags: tags,
  vw: innerWidth, vh: innerHeight, scroll: [document.documentElement.scrollWidth, document.body.scrollWidth]
};
"""

# The ring on the focused element (or on the frame round the player, whose edge clips what is drawn outside the video): for each
# candidate, its outline's width and style, and which clipping ancestor (or the edge of the screen) its outline reaches outside of.
RING_PROBE = """
var e = document.activeElement, rings = [];
if (!e) return null;
var candidates = [e], frame = e.closest ? e.closest('.film-frame') : null;
if (frame) candidates.push(frame);
candidates.forEach(function (c) {
  var cs = getComputedStyle(c), width = parseFloat(cs.outlineWidth) || 0;
  if (cs.outlineStyle === 'none' || width < 2) return;
  var r = c.getBoundingClientRect(), grow = width + (parseFloat(cs.outlineOffset) || 0), clipped = [];
  var drawn = {left: r.left - grow, right: r.right + grow, top: r.top - grow, bottom: r.bottom + grow};
  for (var a = c.parentElement; a; a = a.parentElement) {
    var as = getComputedStyle(a);
    if (as.overflowX === 'visible' && as.overflowY === 'visible') continue;
    var ar = a.getBoundingClientRect();
    if (drawn.left < ar.left - 0.5 || drawn.right > ar.right + 0.5 || drawn.top < ar.top - 0.5 || drawn.bottom > ar.bottom + 0.5) clipped.push(a.tagName.toLowerCase() + '.' + a.className);
  }
  if (drawn.left < 0 || drawn.right > innerWidth) clipped.push('the edge of the screen');
  rings.push({element: c.tagName.toLowerCase() + '.' + c.className, style: cs.outlineStyle, width: width, clipped: clipped});
});
return {active: e.tagName, rings: rings};
"""


def ring_problems(found: dict | None, what: str) -> list[str]:
    """The focused thing shows a ring of at least 2 px (the page's own is 3), and at least one ring of it is not clipped."""
    if not found or not found["rings"]:
        return [f"{what}: no ring is drawn on {found and found['active']}"]
    if not any(ring["style"] == "solid" and not ring["clipped"] for ring in found["rings"]):
        return [f"{what}: every ring is clipped or not solid: {found['rings']}"]
    return []


def tab_until(edge, tag: str, limit: int = 40) -> int:
    """Presses the Tab key until the focused element is a ``tag``; the number of presses."""
    for pressed in range(1, limit + 1):
        edge.press_tab()
        if edge.execute("return document.activeElement ? document.activeElement.tagName : ''") == tag:
            return pressed
    raise AssertionError(f"the Tab key did not reach a <{tag}> in {limit} presses")


def film_layout_problems(m: dict, width: int, wide: bool) -> list[str]:
    problems = []
    frame = m["frame"]
    if abs(frame["width"] / frame["height"] - 16 / 9) > 0.02:
        problems.append(f"the film's frame is {frame['width']:.0f} x {frame['height']:.0f}, not 16:9")
    if m["order"] != [4, 4]:
        problems.append(f"the order of reading is not the words, the film, the map ({m['order']})")
    if max(m["scroll"]) > m["vw"]:
        problems.append(f"the page scrolls sideways ({m['scroll']} in {m['vw']})")
    if m["summary"]["height"] < 43.5:
        problems.append(f"the summary is {m['summary']['height']:.1f} px high")
    # Each part of the film is compared with the screen itself: the hero clips what is too wide, so the document never grows sideways
    # for it, and the "scrolls sideways" check above cannot see a cut-off player or list.
    for name in ("frame", "film", "summary"):
        if m[name]["left"] < -0.5 or m[name]["right"] > m["vw"] + 0.5:
            problems.append(f"the {name} reaches past the edge of the screen ({m[name]['left']:.0f} to {m[name]['right']:.0f} of {m['vw']})")
    # Full screen keeps the video's own `object-fit: contain` unless the page overrides it, and `cover` would cut the picture's edges
    # (a 16:10 laptop, a phone held sideways), where its words are drawn: the page must not set it.
    if m["fit"] != "contain":
        problems.append(f"the video's object-fit is {m['fit']!r}, not 'contain': full screen would crop the picture")
    # The list shows whether it is open or closed (the browser's own marker, kept in the text's colour), and its licence line's link is
    # as tall as the page's other lone links when it can be seen.
    marker = "disclosure-open" if m["open"] else "disclosure-closed"
    if m["marker"] != {"display": "list-item", "type": marker}:
        problems.append(f"the summary draws no marker for its state ({m['marker']}, wanted list-item and {marker})")
    if m["open"] and (not m["licenceLink"] or m["licenceLink"]["height"] < 43.5):
        problems.append(f"the licence link is missing or under 44 px high ({m['licenceLink']})")
    if wide:
        if m["film"]["left"] < m["words"]["right"] - 0.5:
            problems.append("the film is not right of the words")
        if not m["frame"]["top"] < m["vh"]:
            problems.append("the film does not start on the first screen")
        if m["buttonShown"]:
            problems.append("the Watch the film button is shown beside the film")
    else:
        if m["film"]["top"] < m["words"]["bottom"] - 0.5 or m["film"]["bottom"] > m["map"]["top"] + 0.5:
            problems.append("the film is not between the words and the map")
        if not (m["buttonShown"] and m["button"]["height"] >= 43.5 and m["buttonHref"] == "#film" and m["target"]):
            problems.append(f"the Watch the film button is missing, small or leads nowhere ({m['button']}, {m['buttonHref']})")
    return problems


def test_the_film_sits_beside_the_headline_and_under_it_on_a_phone(browser, served, tmp_path, soon_site):
    server = served["soon"]
    looked = 0
    for width, height in [(1280, 800), (1440, 900)]:
        load(browser, server, "index", width, height, "dark")
        m = browser.execute(FILM_PROBE)
        assert film_layout_problems(m, width, wide=True) == [], (width, m)
        assert float(m["fontSize"].removesuffix("px")) < BASELINE_WIDE_HEADLINE[width], (width, m["fontSize"])  # the smaller headline
        # The phrase "into text notes." is one line box and stays "inline" (white-space: nowrap keeps it whole). Not inline-block: in
        # Windows' forced colours the backing drawn behind such a box covered the bottom of "your laptop," on the line above.
        assert m["phrase"] == {"display": "inline", "boxes": 1}, (width, m["phrase"])
        assert m["gap"] == "148px", (width, m["gap"])  # what clears the labels above the map
        assert min(m["tags"]) - m["copy"]["bottom"] >= 24, (width, min(m["tags"]), m["copy"]["bottom"])
        looked += 1
        # With the list open the words beside it stay where they are, nothing scrolls sideways, and the labels are still clear.
        before = browser.execute(FILM_PROBE)
        browser.execute("document.querySelector('.film-text').open = true")
        after = browser.execute(FILM_PROBE)
        assert (after["line"]["left"], after["line"]["top"]) == (before["line"]["left"], before["line"]["top"]), width
        assert after["film"]["height"] > before["film"]["height"] + 100, (width, "the list did not open")
        assert max(after["scroll"]) <= after["vw"] and min(after["tags"]) - after["copy"]["bottom"] >= 24, (width, after)
        assert after["open"] is True and film_layout_problems(after, width, wide=True) == [], (width, "the list open", after)
        # The frame keeps 16:9 before and after the cover arrives: without the cover nothing in the frame changes.
        browser.execute("document.querySelector('video').removeAttribute('poster')")
        bare = browser.execute(FILM_PROBE)
        assert bare["frame"] == after["frame"], (width, bare["frame"], after["frame"])
    for width, height in [(1000, 800), (800, 1000), (390, 844), (360, 740), (320, 568)]:
        load(browser, server, "index", width, height, "light")
        m = browser.execute(FILM_PROBE)
        assert film_layout_problems(m, width, wide=False) == [], (width, m)
        if width in BASELINE_HEADLINE:
            assert m["fontSize"] == BASELINE_HEADLINE[width], (width, m["fontSize"])  # today's, in one column
        before = browser.execute(FILM_PROBE)
        browser.execute("document.querySelector('.film-text').open = true")
        after = browser.execute(FILM_PROBE)
        assert film_layout_problems(after, width, wide=False) == [], (width, "the list open", after)
        assert (after["line"]["left"], after["line"]["top"]) == (before["line"]["left"], before["line"]["top"]), width
        # The button leads to the film: a real press, and the film is the page's target.
        load(browser, server, "index", width, height, "light")
        browser.click(".btn-film")
        assert browser.execute("return [location.hash, document.querySelector(':target') === document.querySelector('.film-player')]") == ["#film", True], width
        looked += 1
    assert looked == 7
    # The check can fire: a frame made wider than the screen is found by the film's own edges, though the page does not scroll
    # sideways for it (the hero clips it), and each other fault of the function is found on its own too.
    load(browser, server, "index", 390, 844, "light")
    browser.execute("document.querySelector('.film-frame').style.width = '150%'")
    planted = browser.execute(FILM_PROBE)
    assert max(planted["scroll"]) <= planted["vw"], planted["scroll"]
    assert any("frame reaches past the edge" in p for p in film_layout_problems(planted, 390, wide=False)), planted["frame"]
    load(browser, server, "index", 390, 844, "light")
    clean = browser.execute(FILM_PROBE)
    assert film_layout_problems(clean, 390, wide=False) == []
    base = film_layout_problems({**clean, "frame": {**clean["frame"], "width": clean["vw"] / 2, "height": clean["vw"] / 2}}, 390, wide=False)
    assert any("not 16:9" in p for p in base)
    assert any("object-fit" in p for p in film_layout_problems({**clean, "fit": "cover"}, 390, wide=False))
    assert any("marker" in p for p in film_layout_problems({**clean, "marker": {"display": "inline-flex", "type": "disc"}}, 390, wide=False))
    # At 1001 px, the first width of two columns (the narrowest column the phrase has to fit), it is whole, inline, and fits the screen.
    load(browser, server, "index", 1001, 800, "dark")
    m = browser.execute(FILM_PROBE)
    assert m["phrase"] == {"display": "inline", "boxes": 1}, m["phrase"]  # (inline, not inline-block: see the reason above)
    assert film_layout_problems(m, 1001, wide=True) == [], m
    for width in BASELINE_GAP:
        load(browser, server, "index", width, 900, "light")
        assert browser.execute(FILM_PROBE)["gap"] == BASELINE_GAP[width], width  # the gap above the map is today's from 761 to 1100 px and at 760 and under
    # Reached by the Tab key, the player and the summary each show the page's ring, and it is not clipped by the frame.
    for width, height in [(1280, 800), (390, 844)]:
        load(browser, server, "index", width, height, "dark")
        tab_until(browser, "VIDEO")
        found = browser.execute(RING_PROBE)
        assert ring_problems(found, "the player") == [] and found["active"] == "VIDEO", (width, found)
        assert any(ring["width"] >= 2 and ring["element"].startswith("div.film-frame") for ring in found["rings"]), found  # drawn on the frame
        tab_until(browser, "SUMMARY")
        found = browser.execute(RING_PROBE)
        assert ring_problems(found, "the summary") == [] and found["active"] == "SUMMARY", (width, found)
    # The check can fire: a copy of the page whose frame has no ring of its own leaves the video's, which its frame clips.
    planted = tmp_path / "planted-ring"
    shutil.copytree(soon_site, planted)
    css = planted / "styles.css"
    css.write_text(css.read_text(encoding="utf-8") + "\n.film-frame:has(video:focus-visible) { outline: none !important; }\n"
                   ".film-player video:focus-visible { outline: 3px solid var(--accent-text) !important; outline-offset: 3px !important; }\n", encoding="utf-8")
    fault = SiteServer(planted, HEADERS)
    try:
        load(browser, fault, "index", 1280, 800, "dark")
        tab_until(browser, "VIDEO")
        problems = ring_problems(browser.execute(RING_PROBE), "the player")
        assert problems and "clipped" in problems[0], problems
    finally:
        fault.close()
    # A browser that does not know :has() (the page's ring for the frame is then never drawn): the video keeps the page's own ring, drawn
    # inside its edge, which its frame does not clip. The copy's condition is made false to be that browser.
    without_has = tmp_path / "no-has"
    shutil.copytree(soon_site, without_has)
    css = without_has / "styles.css"
    css.write_text(swap(css.read_text(encoding="utf-8"), "@supports selector(:has(*))", "@supports (not (display: grid))"), encoding="utf-8")
    older = SiteServer(without_has, HEADERS)
    try:
        load(browser, older, "index", 1280, 800, "dark")
        tab_until(browser, "VIDEO")
        found = browser.execute(RING_PROBE)
        assert ring_problems(found, "the player") == [], found
        assert [ring["element"] for ring in found["rings"]] == ["video."] and found["rings"][0]["width"] >= 2, found  # the video's, no frame ring
    finally:
        older.close()


# Pressed play, as a person would (muted, as a browser requires of a play that no press started). The answer is the clock twice, the
# picture's size and the length; or that the play was refused, or that nothing happened in 12 seconds (a source the page's rules refuse
# leaves the promise waiting).
PLAY_PROBE = """
var done = arguments[arguments.length - 1], video = document.querySelector('video'), over = false;
var finish = function (answer) { if (!over) { over = true; done(answer); } };
setTimeout(function () { finish({stalled: true, ready: video.readyState, network: video.networkState, error: video.error ? video.error.code : null}); }, 12000);
video.muted = true;
video.play().then(function () {
  var begun = Date.now();
  var wait = function () {
    if (video.currentTime > 0.5 || Date.now() - begun > 8000) {
      var first = video.currentTime;
      setTimeout(function () {
        finish({first: first, second: video.currentTime, width: video.videoWidth, height: video.videoHeight, duration: video.duration,
                error: video.error ? video.error.code : null});
      }, 800);
    } else { setTimeout(wait, 100); }
  };
  wait();
}, function (error) { finish({rejected: String(error && error.name), error: video.error ? video.error.code : null}); });
"""


def what_the_browser_did(edge) -> dict:
    """The requests (with the answers' status) and the browser's own messages since the logs were last read."""
    requests, statuses, console = [], [], []
    for entry in edge.log("performance"):
        message = json.loads(entry["message"])["message"]
        if message["method"] == "Network.requestWillBeSent":
            requests.append(message["params"]["request"]["url"])
        elif message["method"] == "Network.responseReceived":
            statuses.append((message["params"]["response"]["url"], message["params"]["response"]["status"]))
    console = [(entry["level"], entry["message"]) for entry in edge.log("browser")]
    return {"requests": requests, "statuses": statuses, "console": console}


def test_the_film_plays_when_asked_and_only_under_the_pages_own_rules(browser, soon_site, tmp_path):
    server = SiteServer(soon_site, HEADERS)
    try:
        seen = load(browser, server, "index", 1280, 800, "dark")
        time.sleep(1.5)  # a fetch the page had started would be under way by now
        later = what_the_browser_did(browser)
        film = [url for url in seen["requests"] + later["requests"] if url.endswith(FILM_PATH)]
        assert film == [] and FILM_PATH not in server.requests, (film, server.requests)  # nothing is fetched for the film before play
        assert COVER_PATH in server.requests  # the cover picture is: it is what the frame shows
        # Played by a person (the test mutes it, as a browser requires of a play with no press), it plays, from this site only.
        result = browser.execute_async(PLAY_PROBE)
        assert "rejected" not in result and "stalled" not in result and result["error"] is None, result
        assert browser_problems(seen, server, "index") == []  # the browser said nothing against the film when the page loaded
        assert result["first"] >= 0.5 and result["second"] > result["first"], result  # the clock moves
        assert result["width"] == 1920 and result["height"] == 1080 and 66 <= result["duration"] <= 67, result
        after = what_the_browser_did(browser)
        # (Edge's own player controls are drawn from data: pictures, which are inside the page and ask no one.)
        asked = [url for url in after["requests"] if not url.startswith("data:")]
        assert FILM_PATH in server.requests and asked, after
        assert all(url.startswith(server.origin + "/") for url in asked), asked  # only this site was asked
        assert any(url.endswith(FILM_PATH) and status in (200, 206) for url, status in after["statuses"]), after["statuses"]
        assert [m for level, m in after["console"] if level in ("SEVERE", "WARNING")] == [], after["console"]
    finally:
        server.close()
    # The check can fire: with preload="auto" planted the browser does ask for the film at once.
    planted = tmp_path / "preload-auto"
    shutil.copytree(soon_site, planted)
    page = planted / "index.html"
    page.write_text(swap(page.read_text(encoding="utf-8"), 'preload="none"', 'preload="auto"'), encoding="utf-8", newline="\n")
    eager = SiteServer(planted, HEADERS)
    try:
        load(browser, eager, "index", 1280, 800, "dark")
        for _ in range(50):
            if FILM_PATH in eager.requests:
                break
            time.sleep(0.1)
        assert FILM_PATH in eager.requests, "the browser did not ask for the film, so 'nothing is fetched' proved nothing"
    finally:
        eager.close()
    # Without media-src in the page's rules the same play fails, and the browser names the rule.
    csp = HEADERS["Content-Security-Policy"]
    without = {**HEADERS, "Content-Security-Policy": csp.replace(" media-src 'self';", "")}
    assert without["Content-Security-Policy"] != csp and "media-src" not in without["Content-Security-Policy"]
    refused = SiteServer(soon_site, without)
    try:
        seen = load(browser, refused, "index", 1280, 800, "dark")
        result = browser.execute_async(PLAY_PROBE)
        assert (result.get("rejected") or result.get("stalled") or result["error"]) and "first" not in result, result  # it did not play
        # The browser names the rule when the page loads (it looks for the film's source then, though it fetches nothing), and never
        # asked for the film.
        said = [message for level, message in seen["console"] if level == "SEVERE" and "Content Security Policy" in message]
        assert len(said) == 1 and "media-src" in said[0] and FILM_PATH in said[0], seen["console"]
        assert FILM_PATH not in refused.requests
    finally:
        refused.close()


def test_the_phone_check_finds_a_covered_line_in_the_open_list(browser, served):
    """A line of the open list is measured by the phone check, and a box laid over it is found (the closed list is not measured)."""
    load(browser, served["soon"], "index", 390, 844, "light")
    closed = phone_probe(browser)
    browser.execute("document.querySelector('.film-text').open = true")
    clean = phone_probe(browser)
    assert clean["measured"] == closed["measured"] + 7 and phone_problems(clean) == [], clean
    browser.execute(
        "var li = document.querySelector('.film-text li'), b = li.getBoundingClientRect(), c = document.createElement('div');"
        "c.id = 'planted-cover'; c.style.cssText = 'position:absolute;z-index:5;background:#c00;left:' + b.left + 'px;top:' + (b.top + scrollY) + 'px;"
        "width:' + b.width + 'px;height:' + b.height + 'px'; document.body.appendChild(c);")
    covered = phone_probe(browser)
    assert any("covered by div" in problem and "li" in problem for problem in phone_problems(covered)), covered

