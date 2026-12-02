"""Every network call the tool makes goes through here: ``urllib.request`` only, https only, certificates and host
names checked, a 20-second timeout, one fixed User-Agent with nothing personal in it.

Errors come back as ``NetError`` with a message in plain words; the server's own text is never put in it.

``github`` is the one call that can carry the laptop key. It goes only to ``https://api.github.com`` (the address is one
constant: no setting, environment variable or argument changes the host or the scheme, and the path is checked against an
allow-list), never follows a redirect, sends the key only in ``Authorization`` and says nothing of it in an error.
"""

import http.client
import json
import re
import ssl
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from study_transcriber import _version

TIMEOUT_SECONDS = 20  # the socket timeout: for a download it applies to each read, not to the whole file
_CHUNK = 1024 * 1024
_JSON_LIMIT = 1024 * 1024

# The only place GitHub's address is written. Nothing (no setting, environment variable, argument or test) changes it;
# the tests of the keyed call fake the transport beneath the opener instead.
_API_ORIGIN = "https://api.github.com"
_API_VERSION = "2022-11-28"
REDIRECT_REFUSED = "GitHub sent the request somewhere else, so it was refused."
_METHODS = frozenset({"GET", "POST", "PATCH", "PUT", "DELETE"})
# Allow-lists: the shapes the tool's own calls have, and nothing else. A path is "/", then letters, digits and ``._~-/``,
# then optionally a query of letters, digits and ``._~=&%,-``; a key is what GitHub's tokens are made of.
_PATH = re.compile(r"/[A-Za-z0-9._~\-/]*(?:\?[A-Za-z0-9._~=&%,\-]*)?", re.ASCII)
_KEY = re.compile(r"[A-Za-z0-9_.\-]{1,255}", re.ASCII)
_PATH_LIMIT = 2048
RELEASES_PATH = "/repos/sumguywhowantstobuild/study-transcriber/releases/latest"
_VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)", re.ASCII)


class NetError(Exception):
    """A call failed. The message is plain words and never the server's text. ``status`` is the HTTP status when the
    server answered (a refused redirect), None when there was no answer at all."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def _user_agent() -> str:
    """``study-transcriber/<version>``, the version from ``_version.py`` (the one place it lives: the installer and the window
    read it there too). Not from the package's metadata, which the installed app's bundle does not carry."""
    return f"study-transcriber/{_version.__version__}"


USER_AGENT = _user_agent()


class _HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect (GitHub release assets and Hugging Face files redirect to their CDNs) only to https."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme.lower() != "https":
            raise NetError("The server sent the request somewhere that is not secure, so it was refused.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _tls_context() -> ssl.SSLContext:
    """The standard checking context (certificates and host names verified, the system's trust roots), with TLS key
    logging turned off: Python's default context writes the session secrets to the file ``SSLKEYLOGFILE`` names when a
    program inherits that variable, and with such a log and captured traffic a keyed request could be read back."""
    ctx = ssl.create_default_context()
    ctx.keylog_filename = None
    return ctx


def _open(url: str, context: ssl.SSLContext | None):
    """Open ``url`` and return the response. Raises ValueError for an address that is not https, NetError for
    anything that goes wrong on the way."""
    if urlsplit(url).scheme.lower() != "https":
        raise ValueError("only https:// addresses are used")
    # No context given means ssl.create_default_context(): certificates and host names are checked. That is also what
    # urllib does by itself in Python 3.14.10: HTTPSHandler.__init__ (Lib/urllib/request.py, lines 1373-1375) and
    # HTTPSConnection.__init__ (Lib/http/client.py, lines 1513-1514) call http.client._create_https_context
    # (client.py, lines 845-848), which calls ssl._create_default_https_context (Lib/ssl.py, line 801, an alias of
    # create_default_context). It is made here on purpose, so the check never rests on a default that could change.
    # The ``context`` parameter exists only so a test can trust its own local certificate.
    ctx = context if context is not None else _tls_context()
    ctx.keylog_filename = None
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx), _HttpsOnlyRedirects)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        return opener.open(request, timeout=TIMEOUT_SECONDS)
    except NetError:
        raise
    except urllib.error.HTTPError as error:
        error.close()
        raise NetError("The server did not give the file.") from None
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError):
        # ValueError: an address urllib cannot read; HTTPException: an answer that is not valid HTTP
        raise NetError("The connection to the server failed.") from None


def download_to_file(url: str, dest: Path, on_bytes: Callable[[int], None] | None = None,
                     max_bytes: int | None = None, *, context: ssl.SSLContext | None = None) -> None:
    """Stream ``url`` into ``dest`` in 1 MiB chunks, calling ``on_bytes`` with the running total after each. More than
    ``max_bytes`` arriving, an HTTP error status or a network failure raises NetError and removes ``dest``."""
    response = _open(url, context)
    total = 0
    try:
        with response, dest.open("wb") as out:
            while chunk := response.read(_CHUNK):
                total += len(chunk)
                if max_bytes is not None and total > max_bytes:
                    raise NetError("The file is bigger than expected, so the download was stopped.")
                out.write(chunk)
                if on_bytes is not None:
                    on_bytes(total)
    except NetError:
        _remove(dest)
        raise
    except (OSError, http.client.HTTPException):  # HTTPException: IncompleteRead, an answer cut off part-way
        _remove(dest)
        raise NetError("The connection to the server failed.") from None
    except BaseException:
        _remove(dest)
        raise


def get_json(url: str, *, context: ssl.SSLContext | None = None) -> object:
    """Read at most 1 MiB from ``url`` and parse it as JSON."""
    response = _open(url, context)
    try:
        with response:
            data = response.read(_JSON_LIMIT + 1)
    except (OSError, http.client.HTTPException):
        raise NetError("The connection to the server failed.") from None
    if len(data) > _JSON_LIMIT:
        raise NetError("The server's answer was too big.")
    try:
        return json.loads(data)
    except ValueError:
        raise NetError("The server's answer could not be read.") from None


@dataclass(frozen=True)
class Response:
    """What GitHub answered: the status, the JSON body (None when there was none or it was not JSON) and the headers
    (names in lower case). A 4xx or 5xx is an answer the caller reads, not an exception."""

    status: int
    json: object
    headers: dict[str, str]


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the answer is then the 3xx itself, which ``github`` refuses."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def valid_key(key: object) -> bool:
    """Whether ``key`` has the shape of a GitHub key (letters, digits and ``_ . -``, up to 255): nothing else is ever
    put in a header."""
    return isinstance(key, str) and _KEY.fullmatch(key) is not None


def _github_url(path: str) -> str:
    """``https://api.github.com`` + ``path``, for a path of the allowed shape. ValueError for anything else."""
    if (not isinstance(path, str) or len(path) > _PATH_LIMIT or _PATH.fullmatch(path) is None
            or "//" in path or any(part in (".", "..") for part in path.partition("?")[0].split("/"))):
        raise ValueError("not a path the tool asks GitHub for")
    return _API_ORIGIN + path


def github(method: str, path: str, key: str | None = None, body=None) -> Response:
    """One call to ``https://api.github.com``: ``Accept: application/vnd.github+json``, a fixed API version, the
    tool's User-Agent, and the key (when given) in ``Authorization`` and nowhere else. ``body`` is sent as JSON.
    Redirects are not followed, certificates and the host name are checked with the system's trust roots, and TLS key
    logging is off. ValueError for a method, path or key of a shape the tool never uses (nothing is sent, and the
    message never holds the key); NetError (fixed words, never the key or the request) when there is no usable
    answer. Nothing about the address or the TLS policy can be passed in."""
    if method not in _METHODS:
        raise ValueError("not a method the tool uses with GitHub")
    url = _github_url(path)
    if key is not None and not valid_key(key):
        raise ValueError("not the shape of a GitHub key")
    headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": _API_VERSION}
    if key is not None:
        headers["Authorization"] = f"Bearer {key}"
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=_tls_context()), _NoRedirects)
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        try:
            reply = opener.open(request, timeout=TIMEOUT_SECONDS)
        except urllib.error.HTTPError as error:
            status, reply = error.code, error
        else:
            status = reply.status
        with reply:
            if 300 <= status < 400:
                raise NetError(REDIRECT_REFUSED, status)
            raw = reply.read(_JSON_LIMIT + 1)
            answered = {name.lower(): value for name, value in reply.headers.items()}
    except NetError:
        raise
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError):
        raise NetError("The connection to the server failed.") from None
    if len(raw) > _JSON_LIMIT:
        raise NetError("The server's answer was too big.")
    parsed = None
    if raw:
        try:
            parsed = json.loads(raw)
        except ValueError:
            if 200 <= status < 300:
                raise NetError("The server's answer could not be read.") from None
    return Response(status, parsed, answered)


@dataclass(frozen=True)
class ReleaseCheck:
    """``state``: "update" (a newer release exists), "current", "ahead" (this version is newer than the newest
    release), "none" (no releases published yet) or "unreadable" (the newest release's name is not ``X.Y.Z``)."""

    state: str
    tag: str = ""


def parse_version(text: object) -> tuple[int, int, int] | None:
    """``X.Y.Z`` with an optional leading ``v``, as numbers; None for anything else."""
    found = _VERSION.fullmatch(text) if isinstance(text, str) else None
    return tuple(int(part) for part in found.groups()) if found else None


def check_release(current: str, github: Callable[..., Response] = github) -> ReleaseCheck:
    """Ask GitHub, with no key, for the newest release of the project and compare it with ``current`` numerically. A 404
    is "none"; any other answer that is not a release is a NetError in fixed words."""
    answer = github("GET", RELEASES_PATH, None)
    if answer.status == 404:
        return ReleaseCheck("none")
    if answer.status != 200 or not isinstance(answer.json, dict):
        raise NetError("GitHub did not give an answer this can use.", answer.status)
    tag = answer.json.get("tag_name")
    latest, mine = parse_version(tag), parse_version(current)
    if latest is None or mine is None:
        return ReleaseCheck("unreadable")
    state = "update" if latest > mine else "current" if latest == mine else "ahead"
    return ReleaseCheck(state, tag)


def _remove(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
