"""Builds the site (``site/``) into one folder of static files, with the release's real values and nothing else.

    python scripts/site_build.py [--site site] [--out build/site]      the token for GitHub's API is read from GITHUB_TOKEN

``site/release.json`` says which release the pages offer, in one of three exact forms. ``{"offer": "newest"}`` (the form the
repository holds) offers the highest published release that is not withdrawn: the build finds it itself
(``release_guard.pick_previous``, the same pick the upgrade test makes), takes its expected digest from the one GitHub gives for
the installer, and then checks it exactly as a named release below; no good release is a refusal, never "coming soon", and a
release that fails a check is never replaced by an older one. ``{"tag": "vX.Y.Z", "sha256": "<64 lowercase hex>"}`` holds the
page on that one version, whatever is published since. Only ``{"tag": null}`` builds the pages with the download, size, date and
fingerprint shown as "coming soon". With a release, the build

  * finds that tag's one published release (a pre-release counts, a draft never does) with exactly the installer and its
    ``.sha256`` sidecar, named as the release workflow names them;
  * downloads each of the two files once, hashes the installer, and requires its hash to equal both the expected digest
    (``release.json``'s, or GitHub's for the newest) and the sidecar's (``release_guard.check_installer``);
  * runs ``gh attestation verify`` for both attestations on that same file, and requires the release statement to name this tag,
    this installer and the commit the tag peels to, read from GitHub on its own (``release_guard.verify_attestations``);
  * fills the link, size, date and fingerprint from that one verified file only.

Any refusal stops the build, and leaves no output at all: not an older build, not a half-made one. The output replaces the
folder only when every page is written. Every page and the stylesheet are also read for anything that runs or loads from
another place (a script, an event handler, an address in a source, a font or an import), and any such thing stops the build.
The one exception to "no video" is the film: the file ``film/two-fridays-1.mp4`` is published because it is that path with that
digest (never as a kind of file), and a page may hold one ``<video>`` in one shape of tag only (see ``video_problems``).
It uses only Python's own library and ``release_guard.py``.

The newest release is read from GitHub when the build runs, so a withdrawal (a line in the release's notes) takes the release
off the page at the next build and moves nothing on ``main``. That is why the Site workflow's head check no longer stops an old
run by itself (``main`` has not moved): it also refuses any run attempt after the first, so a re-run of an old run cannot put a
withdrawn version back, and a new start always builds afresh.

Exit status: 0 built, 1 refused (the reason on stderr), 2 not understood.
"""

import argparse
import hashlib
import html
import json
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parent))  # release_guard.py is this folder's other script

import release_guard as guard  # noqa: E402
from release_guard import Refused  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
REPOSITORY = "sumguywhowantstobuild/transcript-shelf"
REPO_URL = f"https://github.com/{REPOSITORY}"
OWNER_URL = "https://github.com/sumguywhowantstobuild"

# The only addresses a page may link to outside itself (a link a person follows, never a load). The download is the fixed
# address of the installer on the release for its own version, never one GitHub's API returned.
ALLOWED_LINKS = [re.compile(pattern) for pattern in (
    re.escape(OWNER_URL),
    re.escape(REPO_URL),
    re.escape(REPO_URL) + r"/releases",
    re.escape(REPO_URL) + r"/releases/tag/v[0-9]+\.[0-9]+\.[0-9]+",
    re.escape(REPO_URL) + r"/releases/download/v([0-9]+\.[0-9]+\.[0-9]+)/TranscriptShelf-Setup-\1\.exe",
    re.escape(REPO_URL) + r"/blob/main/SECURITY\.md",
    re.escape(REPO_URL) + r"/blob/main/LICENSE",
    re.escape(REPO_URL) + r"/blob/main/docs/SETUP\.md#what-windows-shows",
    re.escape(REPO_URL) + r"/blob/main/docs/PHONE\.md",
)]

# What the site folder may hold, by file type (and the two plain names). A script, or anything unknown, is refused.
PUBLISHED_SUFFIXES = {".html", ".css", ".png", ".svg", ".ttf", ".txt"}
# The one XML file, published by its name at the site's root only and read like a page (``sitemap_problems``). XML is an active kind
# of file (a stylesheet instruction, an XHTML script element), so no other .xml is published and the suffix is not on the list.
SITEMAP_NAME = "sitemap.xml"
# The site's own address, and the only three canonical links a page may carry: its own pages, named in full. A canonical link
# is read by a search engine and never loaded, so it is the one ``<link>`` (beside the stylesheet and the icon) a page may hold.
SITE_URL = "https://transcript-shelf.arielmaningas.com"
CANONICAL_LINKS = {f"{SITE_URL}/", f"{SITE_URL}/download/", f"{SITE_URL}/guide/"}
# The one video: a video is an active kind of file the page's rules now let in (``media-src 'self'``), so .mp4 is not on the list above.
# The film is published because it is this path with this digest, as the sitemap is published by its name; any other .mp4, the right
# name with other bytes, and any other video type stay refused. A new film is a new number in its name, the new digest here and in
# tests/test_site.py, and the old file removed (docs/TESTING.md).
FILM = {"film/two-fridays-1.mp4": "a35239a1ac7b2def7771638521cfc5f684104db7bee3f5a081f3c9f9d1f3b09b"}
FILM_COVER = "/film/cover-1.png"  # the only poster a <video> may name
# What a share tag (Open Graph, Twitter) may name: the site's own three pages, and this one picture. A crawler fetches it; a person never
# follows it, so the picture is named in full, as the canonical links are.
SHARE_PICTURE = f"{SITE_URL}/film/share-1.png"
SHARE_PICTURES = {"og:image", "og:image:url", "og:image:secure_url", "twitter:image", "twitter:image:src"}
PUBLISHED_NAMES = {"_headers"}
# Never published: release.json is read by the build; the other two only pin the tool the upload job installs (Task 8).
SOURCE_ONLY = {"release.json", "package.json", "package-lock.json"}

_HEX64 = re.compile(r"[0-9a-f]{64}", re.ASCII)
_PUBLISHED = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", re.ASCII)
_BLOCK = re.compile(r"<!--(released|soon)-->(.*?)<!--/\1-->", re.DOTALL)
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_PLACEHOLDER = re.compile(r"\{\{([A-Z][A-Z0-9_]*)\}\}")
_ADDRESS = re.compile(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:|//)")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")


# ---------------------------------------------------------------------------------------------------------------------
# release.json

NEWEST = {"offer": "newest"}  # the one form that names no release: the build picks the highest good published one


def _no_repeated_keys(pairs: list) -> dict:
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("a key is repeated")
    return dict(pairs)


def read_release(path: str | Path) -> dict | None:
    """None for exactly ``{"tag": null}`` (the download is "coming soon"), ``{"tag", "sha256"}`` for a complete release held on
    one version, or ``{"offer": "newest"}`` for the highest good published release, which the build then finds by itself;
    Refused for anything else, a missing or unreadable file included."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise Refused("release.json is missing or cannot be read") from None
    try:
        data = json.loads(text, object_pairs_hook=_no_repeated_keys)
    except ValueError:
        raise Refused("release.json is not JSON, or repeats a key") from None
    if isinstance(data, dict) and data == {"tag": None}:
        return None
    if isinstance(data, dict) and data == NEWEST:
        return dict(NEWEST)
    if not isinstance(data, dict) or set(data) != {"tag", "sha256"}:
        raise Refused('release.json must be exactly {"tag": null}, {"offer": "newest"} or '
                      '{"tag": "vX.Y.Z", "sha256": "<64 lowercase hex>"}')
    try:
        guard.parse_tag(data["tag"])
    except Refused as error:
        raise Refused(f"release.json: {error}") from None
    if not isinstance(data["sha256"], str) or _HEX64.fullmatch(data["sha256"]) is None:
        raise Refused("release.json's sha256 must be 64 lowercase hex digits")
    return {"tag": data["tag"], "sha256": data["sha256"]}


# ---------------------------------------------------------------------------------------------------------------------
# The release: one published release, one download, every check on those bytes.

def format_size(size: int) -> str:
    return f"{size / 1_000_000:.1f} MB"


def format_date(published: object) -> str:
    found = _PUBLISHED.fullmatch(published) if isinstance(published, str) else None
    try:
        when = datetime(int(found[1]), int(found[2]), int(found[3])) if found else None
    except ValueError:
        when = None
    if when is None:
        raise Refused("the release has no usable published date")
    return f"{when.day} {MONTHS[when.month - 1]} {when.year}"


def fetch_release(api: "guard.Api", tag: str, sha256: str, run_gh, work: Path, repository: str = REPOSITORY) -> dict:
    """The release's values, from one verified download. ``work`` is a folder of its own where the two files are kept for the
    checks; the caller removes it. ``repository`` is the one whose release.yml signed the attestations (this project's, unless
    a caller says another: scripts/previous_release.py names the repository its own run belongs to)."""
    version = guard.parse_tag(tag)
    name = guard.installer_name(version)
    sidecar_name = f"{name}.sha256"
    found = [r for r in api.list("releases") if isinstance(r, dict) and r.get("tag_name") == tag]
    if not found:
        raise Refused(f"no release for {tag} was found among the published releases")
    if len(found) > 1:
        raise Refused(f"more than one release has the tag {tag}")
    release = found[0]
    if release.get("draft") is not False:
        raise Refused(f"the release for {tag} is a draft, or does not say it is published")
    published = format_date(release.get("published_at"))
    assets = release.get("assets")
    listed = None
    if isinstance(assets, list) and all(isinstance(a, dict) and isinstance(a.get("name"), str) for a in assets):
        listed = sorted(a["name"] for a in assets)
    wanted = sorted([name, sidecar_name])
    if listed != wanted:
        raise Refused(f"the release's assets are {listed}, expected exactly {wanted}")
    by_name = {a["name"]: a for a in assets}
    for asset in by_name.values():
        if asset.get("state") != "uploaded":
            raise Refused(f"the asset {asset['name']} is not uploaded (state {asset.get('state')!r})")
    # Each file once. Everything below reads these two files, never the network again.
    work.mkdir(parents=True, exist_ok=True)
    (work / name).write_bytes(api.download(by_name[name].get("id")))
    (work / sidecar_name).write_bytes(api.download(by_name[sidecar_name].get("id")))
    checked = guard.check_installer(work, version, sha256)
    path = checked["path"]
    size = path.stat().st_size
    if by_name[name].get("size") != size:
        raise Refused(f"the release lists the installer's size as {by_name[name].get('size')!r}, but {size} bytes were downloaded")
    digest = by_name[name].get("digest")
    if digest is not None and digest != checked["digest"]:
        raise Refused("GitHub's digest for the installer differs from the file that was downloaded")
    source = guard.peel_tag_api(api, tag)
    verified = guard.verify_attestations(path, tag=tag, source=source, version=version, repository=repository,
                                         **({"run_gh": run_gh} if run_gh else {}))
    if verified["sha256"] != checked["sha256"]:
        raise Refused("the attested file is not the downloaded installer")
    return {"tag": tag, "version": version, "name": name, "sha256": checked["sha256"], "size": size, "published": published,
            "source": source}


def newest_release(api: "guard.Api") -> dict:
    """What release.json would have named, for ``{"offer": "newest"}``: the tag of the highest published release that is not
    withdrawn (the one the upgrade test also takes as the last release), with the digest GitHub itself gives for its installer.
    Nothing is checked here: ``fetch_release`` holds the result to every check a named release gets, and a release that fails
    one stops the build, with no step down to an older one. No good release is a refusal, never the "coming soon" page."""
    chosen = guard.pick_previous(api.list("releases"))
    if chosen is None:
        raise Refused("release.json asks for the newest release, but no published release that is not withdrawn was found, "
                      "so the page is not built")
    tag = chosen["tag_name"]
    return {"tag": tag, "sha256": guard.github_digest(chosen, guard.installer_name(guard.parse_tag(tag)))}


def release_values(release: dict | None) -> dict:
    """What a page's {{PLACEHOLDER}} is filled with. Without a release only the two that make sense are given."""
    if release is None:
        return {"INSTALLER": "TranscriptShelf-Setup-<version>.exe", "NOTES_URL": f"{REPO_URL}/releases"}
    name = release["name"]
    return {"INSTALLER": name, "VERSION": release["version"], "SIZE": format_size(release["size"]), "DATE": release["published"],
            "SHA256": release["sha256"], "DOWNLOAD_URL": f"{REPO_URL}/releases/download/{release['tag']}/{name}",
            "NOTES_URL": f"{REPO_URL}/releases/tag/{release['tag']}"}


# ---------------------------------------------------------------------------------------------------------------------
# The pages: filled from the values, then read for anything that runs or loads from elsewhere.

def fill(text: str, released: bool, values: dict, name: str) -> str:
    """Keeps the blocks for this state, fills each {{PLACEHOLDER}} (escaped), and drops the comments. Anything left that looks
    like a placeholder or a template marker, or a placeholder without a value, is refused."""
    text = _BLOCK.sub(lambda m: m[2] if (m[1] == "released") == released else "", text)

    def value(match):
        if match[1] not in values:
            raise Refused(f"{name} uses {{{{{match[1]}}}}}, which this build has no value for")
        return html.escape(values[match[1]], quote=True)

    text = _COMMENT.sub("", _PLACEHOLDER.sub(value, text))
    if "{{" in text or "}}" in text or re.search(r"<!--/?(?:released|soon)", text):
        raise Refused(f"{name} holds a placeholder or a template marker the build did not fill")
    return text


FORBIDDEN_TAGS = {"script", "iframe", "frame", "frameset", "object", "embed", "applet", "form", "base", "style", "noscript", "audio",
                  "track"}  # "video" is judged by video_problems: the one shape of it that the film needs
LOADING_ATTRIBUTES = {"src", "srcset", "poster", "data", "action", "formaction", "ping", "manifest", "background", "longdesc"}
# What a <video> may carry. Nothing that starts the film (autoplay, a src of its own), repeats it (loop), or fetches it early.
VIDEO_ATTRIBUTES = {"controls", "preload", "playsinline", "width", "height", "poster", "aria-label", "class", "id"}


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, dict]] = []
        self.repeated: list[str] = []

    def handle_starttag(self, tag, attrs):
        # Python's reader keeps the last of two equal attributes and a browser the first, so a rule that read this tag's attributes
        # could pass what the browser would take differently: a tag that names an attribute twice is refused (html_problems).
        names = [key for key, _ in attrs]
        self.repeated += [f"<{tag}> names {name} twice" for name in sorted(set(names)) if names.count(name) > 1]
        self.tags.append((tag, {key: (value or "") for key, value in attrs}))

    handle_startendtag = handle_starttag


def allowed_link(address: str) -> bool:
    return any(pattern.fullmatch(address) for pattern in ALLOWED_LINKS)


def video_problems(tags: list[tuple[str, dict]], page: bool) -> list[str]:
    """What is wrong with the video on a page, which may hold one only, in one shape only: native controls, nothing fetched until
    it is played, the film's cover as its poster, and the film (by its path in ``FILM``) as its one source. Anything that starts it,
    repeats it, fetches it early or names another file is refused. In an SVG (``page`` false) there is no video and no source. A
    ``<picture>``'s ``<source srcset>`` is no video's source and is judged as any other address."""
    videos = [attrs for tag, attrs in tags if tag == "video"]
    sources = [attrs for tag, attrs in tags if tag == "source" and "src" in attrs]
    problems = []
    if not page:
        if videos:
            problems.append("<video> is not allowed in an SVG")
        if any(tag == "source" for tag, _ in tags):
            problems.append("<source> is not allowed in an SVG")
        return problems
    if len(videos) > 1:
        problems.append("more than one <video> on a page")
    for attrs in videos:
        problems += [f"<video {name}> is not allowed" for name in sorted(set(attrs) - VIDEO_ATTRIBUTES)]
        if "controls" not in attrs:
            problems.append("<video> has no controls")
        if attrs.get("preload") != "none":
            problems.append(f"<video preload={attrs.get('preload')!r}> is not 'none': the film is fetched only when it is played")
        if attrs.get("poster") != FILM_COVER:
            problems.append(f"<video poster={attrs.get('poster', '')[:80]!r}> is not the film's cover")
    for attrs in sources:
        if not (attrs["src"].startswith("/") and attrs["src"][1:] in FILM):
            problems.append(f"<source src={attrs['src'][:80]!r}> is not the film of the site")
        if attrs.get("type") != "video/mp4":
            problems.append(f"<source type={attrs.get('type')!r}> is not video/mp4")
    if len(sources) != (1 if videos else 0):
        problems.append(f"{len(sources)} <source src> beside {len(videos)} <video>: a video holds exactly one, and a page with none holds none")
    return problems


def meta_problems(attrs: dict) -> list[str]:
    """A ``<meta>`` may name an address only if it is one of the site's own three pages or its share picture, and a share tag (read by
    its ``property`` or ``name``, in any letter case) names that picture or page whatever its value looks like: a value such as
    ``/\\other.example/x.png`` does not start like an address and still leads a crawler to another site."""
    content = attrs.get("content", "").strip()
    names = {attrs.get(key, "").strip().lower() for key in ("property", "name")}
    problems = []
    if _ADDRESS.match(content) and content not in CANONICAL_LINKS and content != SHARE_PICTURE:
        problems.append(f"<meta content={content[:80]!r}> names an address that is not one of the site's own pages or its share picture")
    if "og:url" in names and content not in CANONICAL_LINKS:
        problems.append(f"<meta og:url> is {content[:80]!r}, not one of the site's own three pages")
    for name in sorted(names & SHARE_PICTURES):
        if content != SHARE_PICTURE:
            problems.append(f"<meta {name}> is {content[:80]!r}, not the site's share picture")
    return problems


def html_problems(text: str, page: bool = True) -> list[str]:
    """What a page (or an SVG, with ``page`` false) would run or load from anywhere else, or link to outside the short list of allowed
    addresses."""
    reader = _Reader()
    reader.feed(text)
    reader.close()
    problems = list(reader.repeated) + video_problems(reader.tags, page)
    for tag, attrs in reader.tags:
        if tag in FORBIDDEN_TAGS:
            problems.append(f"<{tag}> is not allowed")
        if tag == "meta":
            problems += meta_problems(attrs)
        if tag == "meta" and "http-equiv" in attrs:
            problems.append("<meta http-equiv> is not allowed")
        canonical = tag == "link" and attrs.get("rel", "").lower() == "canonical"
        if canonical and attrs.get("href", "").strip() not in CANONICAL_LINKS:
            problems.append(f"the canonical link {attrs.get('href', '').strip()[:80]!r} is not one of the site's own three pages")
        if tag == "link" and attrs.get("rel", "").lower() not in ("stylesheet", "icon", "canonical"):
            problems.append(f"<link rel={attrs.get('rel', '')!r}> is not allowed")
        for name, value in attrs.items():
            shown = value.strip()[:80]
            if canonical and name == "href":
                continue  # judged above, against the three addresses
            if name.startswith("on"):
                problems.append(f"the {name} handler on <{tag}> is not allowed")
            elif name == "style":
                problems.append(f"an inline style on <{tag}> is not allowed (the page's rules refuse it, and it would not apply)")
            elif "javascript:" in value.lower().replace(" ", ""):
                problems.append(f"javascript: in {name} on <{tag}>")
            elif name in LOADING_ATTRIBUTES:
                pieces = [p.strip().split(" ")[0] for p in value.split(",")] if name == "srcset" else [value.strip()]
                for piece in pieces:
                    if _ADDRESS.match(piece):
                        problems.append(f"{name} on <{tag}> names an address ({piece[:80]!r}), not a file of the site")
            elif name == "href" and tag != "a":
                if _ADDRESS.match(value.strip()):
                    problems.append(f"href on <{tag}> names an address ({shown!r}), not a file of the site")
            elif name == "href" and _ADDRESS.match(value.strip()) and not allowed_link(value.strip()):
                problems.append(f"the link {shown!r} is not one of the addresses a page may link to")
    return problems


SITEMAP_NAMESPACE = "http://www.sitemaps.org/schemas/sitemap/0.9"


def sitemap_problems(data: bytes) -> list[str]:
    """What is wrong with the sitemap, read as XML (in its namespace, whatever prefix a writer chooses): it must be one ``urlset``
    holding ``url`` elements that each hold one ``loc``, and each ``loc`` is one of the site's three pages, each once. No other
    element, attribute, text, comment, processing instruction (a stylesheet instruction) or type declaration is allowed."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return ["it is not UTF-8 text"]
    body = re.sub(r"^﻿?\s*<\?xml [^>]*\?>", "", text, count=1)  # the one XML declaration, if it has one
    if "<?" in body or "<!" in body:
        return ["it holds a processing instruction, a comment or a type declaration"]
    try:
        root = ElementTree.fromstring(text.encode("utf-8"))
    except ElementTree.ParseError as error:
        return [f"it is not XML ({error})"]
    problems = []
    if root.tag != f"{{{SITEMAP_NAMESPACE}}}urlset":
        return [f"its root is {root.tag!r}, not a urlset in the sitemap namespace"]
    if root.attrib or (root.text or "").strip():
        problems.append("the urlset holds an attribute or text")
    listed = []
    for url in root:
        if url.tag != f"{{{SITEMAP_NAMESPACE}}}url" or url.attrib or (url.text or "").strip() or (url.tail or "").strip():
            problems.append(f"{url.tag!r} is not a plain url")
            continue
        children = list(url)
        if len(children) != 1 or children[0].tag != f"{{{SITEMAP_NAMESPACE}}}loc" or children[0].attrib or len(children[0]):
            problems.append("a url holds something other than one loc")
            continue
        listed.append((children[0].text or "").strip())
        if (children[0].tail or "").strip():
            problems.append("text after a loc")
    if not listed or len(set(listed)) != len(listed) or not set(listed) <= CANONICAL_LINKS:
        problems.append(f"the addresses listed are {listed}: each of the site's own three pages once, and nothing else")
    return problems


def css_problems(text: str) -> list[str]:
    problems = []
    if re.search(r"@import", text, re.IGNORECASE):
        problems.append("@import is not allowed")
    for match in re.finditer(r"url\(\s*(['\"]?)(.*?)\1\s*\)", text, re.IGNORECASE | re.DOTALL):
        if _ADDRESS.match(match[2].strip()):
            problems.append(f"url({match[2].strip()[:80]}) is not a file of the site")
    for match in re.finditer(r"(?:image-set|src|expression)\(", text, re.IGNORECASE):
        problems.append(f"{match[0]} is not allowed")
    if "javascript:" in text.lower():
        problems.append("javascript: is not allowed")
    return problems


# ---------------------------------------------------------------------------------------------------------------------
# The build.

def _site_files(site: Path) -> list[Path]:
    files = sorted(path for path in site.rglob("*") if path.is_file())
    for path in files:
        if (path.name in SOURCE_ONLY or path.name == SITEMAP_NAME) and path.parent == site:
            continue
        film = path.relative_to(site).as_posix()
        if film in FILM:  # the one video: that path, and those bytes (read in full)
            if hashlib.sha256(path.read_bytes()).hexdigest() != FILM[film]:
                raise Refused(f"the film {film} is not the file the build knows by that name: its SHA-256 differs")
            continue
        if path.suffix.lower() not in PUBLISHED_SUFFIXES and path.name not in PUBLISHED_NAMES:
            raise Refused(f"the site holds a file the build does not publish: {path.relative_to(site).as_posix()}")
    return files


def _clear_older_output(site: Path, out: Path) -> None:
    """An older build is removed before anything else, so that no refusal leaves it to be taken for this one. Only a folder that
    is empty or holds an index.html is removed, and never the site's own folder, one inside it, or one holding it."""
    site_path, out_path = site.resolve(), out.resolve()
    if out_path == site_path or site_path in out_path.parents or out_path in site_path.parents:
        raise Refused(f"the output folder {out} must be a different folder from the site, not inside it or holding it")
    if out.is_symlink() or (out.exists() and not out.is_dir()):
        raise Refused(f"the output {out} is not a folder the build made")
    if out.exists():
        if any(out.iterdir()) and not (out / "index.html").is_file():
            raise Refused(f"the output folder {out} holds files and no index.html, so it is not removed: it does not look like an earlier build")
        shutil.rmtree(out)


def build(site: str | Path, out: str | Path, *, token: str | None = None, transport=None, run_gh=None) -> dict:
    site, out = Path(site), Path(out)
    _clear_older_output(site, out)
    out.parent.mkdir(parents=True, exist_ok=True)
    staged = Path(tempfile.mkdtemp(prefix=f"{out.name}.tmp-", dir=out.parent))
    try:
        with tempfile.TemporaryDirectory(prefix="site-download-") as scratch:
            selected = read_release(site / "release.json")
            release = None
            if selected is not None:
                api = guard.Api(token, REPOSITORY, transport=transport)
                if selected == NEWEST:
                    selected = newest_release(api)
                # The one road to a page: a release named in release.json and the one found by newest are held to the same checks.
                release = fetch_release(api, selected["tag"], selected["sha256"], run_gh, Path(scratch) / "release")
            values = release_values(release)
            count = 0
            for path in _site_files(site):
                relative = path.relative_to(site)
                if path.name in SOURCE_ONLY and path.parent == site:
                    continue
                target = staged / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                label = relative.as_posix()
                if path.suffix.lower() == ".html":
                    text = fill(path.read_text(encoding="utf-8"), release is not None, values, label)
                    problems = html_problems(text)
                    target.write_text(text, encoding="utf-8", newline="\n")
                else:
                    if path.suffix.lower() in (".css", ".svg"):
                        text = path.read_text(encoding="utf-8")
                        problems = css_problems(text) if path.suffix.lower() == ".css" else html_problems(text, page=False)
                    elif path.name == SITEMAP_NAME:
                        problems = sitemap_problems(path.read_bytes())
                    else:
                        problems = []
                    shutil.copyfile(path, target)
                if problems:
                    raise Refused(f"site check failed in {label}: {'; '.join(problems[:5])}")
                count += 1
        os.replace(staged, out)
    finally:
        shutil.rmtree(staged, ignore_errors=True)
    return {"state": "coming-soon" if release is None else "released", "tag": release["tag"] if release else None,
            "version": release["version"] if release else None, "sha256": release["sha256"] if release else None,
            "source": release["source"] if release else None, "out": str(out), "files": count}


def main(argv: list[str] | None = None, env: dict | None = None, transport=None, run_gh=None) -> int:
    """Builds the site; returns the exit status. ``transport`` and ``run_gh`` are for tests."""
    parser = argparse.ArgumentParser(prog="site_build.py", description="Build the site from site/, with the release's values from one verified download.")
    parser.add_argument("--site", default=str(ROOT / "site"), help="the site's source folder (default: site)")
    parser.add_argument("--out", default=str(ROOT / "build" / "site"), help="the folder to build into (default: build/site)")
    try:
        args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    except SystemExit as stop:
        return stop.code if isinstance(stop.code, int) else 2
    env = dict(os.environ) if env is None else env
    try:
        summary = build(args.site, args.out, token=env.get("GITHUB_TOKEN"), transport=transport, run_gh=run_gh)
    except Exception as error:  # a refusal, or anything unexpected: both stop the build, with the reason
        message = str(error) if isinstance(error, Refused) else f"{type(error).__name__}: {error}"
        token = env.get("GITHUB_TOKEN")
        if token:
            message = message.replace(token, "***")
        print(f"site-build: {message}", file=sys.stderr)
        return 1
    if summary["state"] == "released":
        print(f"built {summary['files']} files into {summary['out']} for {summary['tag']} (commit {summary['source']}, "
              f"installer SHA-256 {summary['sha256']})")
    else:
        print(f"built {summary['files']} files into {summary['out']} with the download shown as coming soon")
    return 0


if __name__ == "__main__":
    sys.exit(main())
