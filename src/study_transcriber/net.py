"""Every network call the tool makes goes through here: ``urllib.request`` only, https only, certificates and host
names checked, a 20-second timeout, one fixed User-Agent with nothing personal in it.

Errors come back as ``NetError`` with a message in plain words; the server's own text is never put in it.
"""

import http.client
import importlib.metadata
import json
import ssl
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

TIMEOUT_SECONDS = 20  # the socket timeout: for a download it applies to each read, not to the whole file
_CHUNK = 1024 * 1024
_JSON_LIMIT = 1024 * 1024


class NetError(Exception):
    """A call failed. The message is plain words and never the server's text."""


def _user_agent() -> str:
    try:
        version = importlib.metadata.version("study-transcriber")
    except importlib.metadata.PackageNotFoundError:
        version = "unknown"
    return f"study-transcriber/{version}"


USER_AGENT = _user_agent()


class _HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect (GitHub release assets and Hugging Face files redirect to their CDNs) only to https."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme.lower() != "https":
            raise NetError("The server sent the request somewhere that is not secure, so it was refused.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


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
    ctx = context if context is not None else ssl.create_default_context()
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


def _remove(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
