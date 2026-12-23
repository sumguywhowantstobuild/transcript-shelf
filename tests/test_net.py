"""net.py: HTTPS only, checked certificates, redirects to https only, a size limit, a timeout, one fixed User-Agent.

Everything here talks to a local HTTPS server on 127.0.0.1. Its certificate is made at test time by the openssl that
ships with Git for Windows and is never committed (a private key in the repository would trip the secret scan)."""

import getpass
import http.client
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from transcript_shelf import net

MIB = 1024 * 1024
BIG = bytes(range(256)) * (10 * MIB // 256 // 4)  # 2.5 MiB of a repeating pattern


def _find_openssl() -> str | None:
    found = shutil.which("openssl")
    if found:
        return found
    git = shutil.which("git")
    if git:
        candidate = Path(git).resolve().parent.parent / "usr" / "bin" / "openssl.exe"
        if candidate.is_file():
            return str(candidate)
    for root in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if root and (Path(root) / "Git" / "usr" / "bin" / "openssl.exe").is_file():
            return str(Path(root) / "Git" / "usr" / "bin" / "openssl.exe")
    return None


def _make_certificate(folder: Path, name: str, san: str) -> tuple[Path, Path]:
    openssl = _find_openssl()
    if openssl is None:
        pytest.skip("no openssl found (it ships with Git for Windows) to make a throwaway test certificate")
    folder.mkdir(parents=True, exist_ok=True)
    cert, key = f"{name}.crt", f"{name}.key"
    subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert,
                    "-days", "2", "-subj", "/CN=test", "-addext", f"subjectAltName={san}"],
                   cwd=folder, check=True, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    return folder / cert, folder / key


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # keep the test output quiet
        pass

    def _send(self, code, body=b"", headers=()):
        self.send_response(code)
        for key, value in headers:
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.server.requests.append((self.path, dict(self.headers)))
        path = self.path
        if path == "/file":
            self._send(200, BIG)
        elif path == "/small":
            self._send(200, b"hello")
        elif path == "/json":
            self._send(200, json.dumps({"tag": "v1", "n": 3}).encode())
        elif path == "/badjson":
            self._send(200, b"this is not json")
        elif path == "/hugejson":
            self._send(200, b'["' + b"a" * (MIB + 10) + b'"]')
        elif path == "/missing":
            self._send(404, b"SECRET-SERVER-TEXT the page is not here")
        elif path == "/redirect-ok":
            self._send(302, headers=[("Location", "/small")])
        elif path == "/redirect-http":
            self._send(302, headers=[("Location", "http://127.0.0.1:9/small")])
        elif path == "/redirect-ftp":
            self._send(302, headers=[("Location", "ftp://127.0.0.1/small")])
        elif path == "/redirect-file":
            self._send(302, headers=[("Location", "file:///C:/Windows/win.ini")])
        elif path == "/slow":
            time.sleep(3)
            self._send(200, b"late")
        elif path == "/truncated":  # a chunked answer that ends before its last chunk, as a cut proxy would leave it
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(b"5\r\nhello\r\n")
            self.wfile.flush()
            self.close_connection = True
        elif path == "/not-http":  # an answer that does not even start like HTTP
            self.wfile.write(b"this is not an http status line\r\n\r\n")
            self.wfile.flush()
            self.close_connection = True
        elif path == "/repos/o/n":  # the shapes below were taken from api.github.com on 2026-11-20 (no key)
            self._send(200, json.dumps({"private": False, "full_name": "o/n"}).encode(),
                       [("Content-Type", "application/json; charset=utf-8")])
        elif path in ("/status/401", "/status/403", "/status/404"):
            body = json.dumps({"message": "SECRET-SERVER-TEXT", "documentation_url": "https://docs.github.com/x",
                               "status": path[-3:]}).encode()
            self._send(int(path[-3:]), body, [("Content-Type", "application/json; charset=utf-8")])
        elif path == "/status/500":
            self._send(500, b"oops, not json")
        elif path == "/status/204":
            self._send(204)
        elif path == "/redirect-moved":
            self._send(301, headers=[("Location", "/small")])
        else:
            self._send(404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        self.server.requests.append((self.path, dict(self.headers)))
        self.server.bodies.append(self.rfile.read(length))
        self._send(201, json.dumps({"ok": True}).encode(), [("Content-Type", "application/json")])


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, cert: Path, key: Path):
        super().__init__(("127.0.0.1", 0), _Handler)
        self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._context.load_cert_chain(str(cert), str(key))
        self.requests: list[tuple[str, dict]] = []
        self.bodies: list[bytes] = []

    def get_request(self):
        sock, address = super().get_request()
        # Handshake in the handler's own thread, so a client that refuses the certificate never stalls accept().
        return self._context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), address

    def handle_error(self, request, client_address):  # a refused certificate is expected here
        pass

    @property
    def base(self) -> str:
        return f"https://127.0.0.1:{self.server_address[1]}"


@pytest.fixture(scope="module")
def good_cert(tmp_path_factory):
    return _make_certificate(tmp_path_factory.mktemp("cert-good"), "server", "IP:127.0.0.1")


@pytest.fixture(scope="module")
def wrong_host_cert(tmp_path_factory):
    return _make_certificate(tmp_path_factory.mktemp("cert-wrong-host"), "server", "DNS:somewhere.example")


def _serve(cert_and_key):
    server = _Server(*cert_and_key)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


@pytest.fixture
def server(good_cert):
    srv, thread = _serve(good_cert)
    yield srv
    srv.shutdown()
    srv.server_close()
    thread.join(timeout=5)


@pytest.fixture
def trusting(good_cert):
    """A client context that trusts the test certificate (and still checks the host name)."""
    return ssl.create_default_context(cafile=str(good_cert[0]))


@pytest.fixture(autouse=True)
def no_proxy(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")


# ---- the addresses allowed -------------------------------------------------------------------------------------

@pytest.mark.parametrize("url", ["http://127.0.0.1:9/x", "ftp://127.0.0.1/x", "file:///C:/Windows/win.ini",
                                 "//127.0.0.1/x", "127.0.0.1/x", "", "data:text/plain,hi"])
def test_only_https_addresses_are_accepted(tmp_path, url):
    dest = tmp_path / "out.part"
    with pytest.raises(ValueError):
        net.download_to_file(url, dest)
    with pytest.raises(ValueError):
        net.get_json(url)
    assert not dest.exists()


# ---- TLS -------------------------------------------------------------------------------------------------------

def test_net_tls_bad_certificate_refused(server, tmp_path):
    """The default context checks certificates: a server with a self-signed one is refused, with no file left and no
    detail of the failure in the message. Fails if verification is ever turned off."""
    dest = tmp_path / "out.part"
    with pytest.raises(net.NetError) as error:
        net.download_to_file(server.base + "/small", dest)
    assert not dest.exists()
    assert "CERTIFICATE" not in str(error.value).upper() and "127.0.0.1" not in str(error.value)
    with pytest.raises(net.NetError):
        net.get_json(server.base + "/json")
    assert server.requests == []  # nothing was ever sent over the refused connection


def test_net_tls_certificate_for_another_host_refused_even_with_a_custom_context(good_cert, wrong_host_cert, tmp_path):
    srv, thread = _serve(wrong_host_cert)
    try:
        context = ssl.create_default_context(cafile=str(wrong_host_cert[0]))  # trusted, but names another host
        with pytest.raises(net.NetError):
            net.download_to_file(srv.base + "/small", tmp_path / "out.part", context=context)
        assert srv.requests == []
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


def test_net_default_context_is_the_standard_checking_one(monkeypatch):
    """No context given means ssl.create_default_context(): certificates and host names checked."""
    seen = []
    real = ssl.create_default_context

    def spy(*args, **kwargs):
        context = real(*args, **kwargs)
        seen.append(context)
        return context

    monkeypatch.setattr(net.ssl, "create_default_context", spy)
    with pytest.raises(net.NetError):
        net.get_json("https://127.0.0.1:9/never")  # nothing listens there; only the context matters
    assert seen and seen[0].verify_mode == ssl.CERT_REQUIRED and seen[0].check_hostname is True


# ---- downloads -------------------------------------------------------------------------------------------------

def test_download_streams_in_chunks_and_reports_the_running_total(server, trusting, tmp_path):
    dest = tmp_path / "file.part"
    totals = []
    net.download_to_file(server.base + "/file", dest, totals.append, context=trusting)
    assert dest.read_bytes() == BIG
    assert totals == [MIB, 2 * MIB, len(BIG)]


def test_download_without_a_progress_callback(server, trusting, tmp_path):
    dest = tmp_path / "small.part"
    net.download_to_file(server.base + "/small", dest, context=trusting)
    assert dest.read_bytes() == b"hello"


def test_download_over_the_size_limit_is_refused_and_removed(server, trusting, tmp_path):
    dest = tmp_path / "file.part"
    with pytest.raises(net.NetError):
        net.download_to_file(server.base + "/file", dest, max_bytes=len(BIG) - 1, context=trusting)
    assert not dest.exists()


def test_download_exactly_at_the_size_limit_is_kept(server, trusting, tmp_path):
    dest = tmp_path / "file.part"
    net.download_to_file(server.base + "/file", dest, max_bytes=len(BIG), context=trusting)
    assert dest.stat().st_size == len(BIG)


def test_http_error_status_is_a_net_error_without_the_servers_text(server, trusting, tmp_path):
    dest = tmp_path / "missing.part"
    with pytest.raises(net.NetError) as error:
        net.download_to_file(server.base + "/missing", dest, context=trusting)
    assert "SECRET-SERVER-TEXT" not in str(error.value) and "404" not in str(error.value)
    assert not dest.exists()
    with pytest.raises(net.NetError) as error:
        net.get_json(server.base + "/missing", context=trusting)
    assert "SECRET-SERVER-TEXT" not in str(error.value)


def test_nothing_listening_is_a_net_error(tmp_path, trusting):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]  # closed again at the end of the block: nothing listens on it
    with pytest.raises(net.NetError):
        net.download_to_file(f"https://127.0.0.1:{port}/x", tmp_path / "x.part", context=trusting)


def test_a_silent_server_times_out_per_read(server, trusting, tmp_path, monkeypatch):
    monkeypatch.setattr(net, "TIMEOUT_SECONDS", 0.5)
    started = time.monotonic()
    with pytest.raises(net.NetError):
        net.download_to_file(server.base + "/slow", tmp_path / "slow.part", context=trusting)
    assert time.monotonic() - started < 2.8
    assert not (tmp_path / "slow.part").exists()


def test_the_timeout_is_twenty_seconds():
    assert net.TIMEOUT_SECONDS == 20


def test_a_truncated_download_is_a_net_error_and_the_partial_file_is_removed(server, trusting, tmp_path):
    dest = tmp_path / "cut.part"
    with pytest.raises(net.NetError) as error:
        net.download_to_file(server.base + "/truncated", dest, None, context=trusting)
    assert "hello" not in str(error.value)
    assert not dest.exists()


def test_a_truncated_json_answer_is_a_net_error(server, trusting):
    with pytest.raises(net.NetError):
        net.get_json(server.base + "/truncated", context=trusting)


def test_an_answer_that_is_not_http_is_a_net_error(server, trusting, tmp_path):
    with pytest.raises(net.NetError):
        net.download_to_file(server.base + "/not-http", tmp_path / "x.part", context=trusting)
    with pytest.raises(net.NetError):
        net.get_json(server.base + "/not-http", context=trusting)
    assert not (tmp_path / "x.part").exists()


# ---- redirects -------------------------------------------------------------------------------------------------

def test_redirect_to_https_is_followed(server, trusting, tmp_path):
    dest = tmp_path / "small.part"
    net.download_to_file(server.base + "/redirect-ok", dest, context=trusting)
    assert dest.read_bytes() == b"hello"


@pytest.mark.parametrize("path", ["/redirect-http", "/redirect-ftp", "/redirect-file"])
def test_redirect_to_anything_but_https_is_refused(server, trusting, tmp_path, path):
    dest = tmp_path / "out.part"
    with pytest.raises(net.NetError):
        net.download_to_file(server.base + path, dest, context=trusting)
    with pytest.raises(net.NetError):
        net.get_json(server.base + path, context=trusting)
    assert not dest.exists()


# ---- get_json --------------------------------------------------------------------------------------------------

def test_get_json_parses(server, trusting):
    assert net.get_json(server.base + "/json", context=trusting) == {"tag": "v1", "n": 3}


def test_get_json_rejects_text_that_is_not_json(server, trusting):
    with pytest.raises(net.NetError):
        net.get_json(server.base + "/badjson", context=trusting)


def test_get_json_reads_at_most_one_mebibyte(server, trusting):
    with pytest.raises(net.NetError):
        net.get_json(server.base + "/hugejson", context=trusting)


# ---- the User-Agent --------------------------------------------------------------------------------------------

def test_user_agent_is_the_package_name_and_version():
    assert net.USER_AGENT.startswith("transcript-shelf/")
    assert len(net.USER_AGENT.split("/")) == 2 and net.USER_AGENT.split("/")[1]


def test_user_agent_carries_the_version_from_the_version_file(monkeypatch):
    """End-of-plan review, F7: the installed app's package metadata is not in the bundle, so the version read from it came
    out as "unknown". The one place the version lives is ``_version.py`` (what the installer and the window read too)."""
    from transcript_shelf import _version

    assert net.USER_AGENT == f"transcript-shelf/{_version.__version__}"
    monkeypatch.setattr(_version, "__version__", "9.8.7")
    assert net._user_agent() == "transcript-shelf/9.8.7"


def test_user_agent_does_not_depend_on_package_metadata(monkeypatch):
    """Missing metadata (as in the bundle) changes nothing: the metadata is not asked at all."""
    from transcript_shelf import _version

    def never(name):
        raise AssertionError("the package metadata was asked for the version")

    monkeypatch.setattr("importlib.metadata.version", never)
    assert net._user_agent() == f"transcript-shelf/{_version.__version__}"
    assert "importlib.metadata" not in (Path(net.__file__).read_text(encoding="utf-8"))


def test_net_user_agent_has_no_personal_details(server, trusting, tmp_path):
    net.download_to_file(server.base + "/small", tmp_path / "a.part", context=trusting)
    net.get_json(server.base + "/json", context=trusting)
    assert len(server.requests) == 2
    personal = {getpass.getuser(), os.environ.get("USERNAME", ""), os.environ.get("COMPUTERNAME", ""),
                socket.gethostname()}
    personal |= {m for value in os.environ.values() for m in re.findall(r"[\w.+-]+@[\w-]+\.[\w.-]+", value)}
    personal = {p.lower() for p in personal if p}
    for _, headers in server.requests:
        assert headers["User-Agent"] == net.USER_AGENT
        everything = " ".join(f"{k}: {v}" for k, v in headers.items()).lower()
        assert not [p for p in personal if p in everything]
        # Only what an HTTP client needs: no cookies, no authorisation, no referer, nothing else that identifies.
        assert {k.lower() for k in headers} <= {"host", "user-agent", "accept-encoding", "connection"}


# ---- keyed GitHub calls ----------------------------------------------------------------------------------------
# GitHub's address and the TLS policy are fixed in net.py: ``net.github`` takes neither. The real function is run, with
# its real opener (redirect handler, headers, answer reading); only the transport beneath it is faked, by sending what
# ``HTTPSHandler`` would send over TLS to a local plain-HTTP server instead. Every other module's tests replace the whole
# call through ``github=``.

class _PlainServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.requests: list[tuple[str, dict]] = []
        self.bodies: list[bytes] = []


class _Api:
    def __init__(self, call, server):
        self._call, self.server = call, server

    def __call__(self, method, path, key=None, body=None):
        return self._call(method, path, key, body)


@pytest.fixture
def api(monkeypatch):
    server = _PlainServer()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    opened = []

    def https_open(self, req):
        opened.append(req.full_url)
        return self.do_open(lambda host, **kw: http.client.HTTPConnection("127.0.0.1", port, timeout=kw.get("timeout")),
                            req)

    monkeypatch.setattr(net.urllib.request.HTTPSHandler, "https_open", https_open)
    monkeypatch.setattr(net.urllib.request, "getproxies", lambda: {})  # a system proxy would sit in front of the fake
    result = _Api(net.github, server)
    result.opened = opened
    yield result
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def test_github_sends_the_fixed_headers_and_the_key_only_in_authorization(api, canary):
    server = api.server
    answer = api("GET", "/repos/o/n", canary)
    assert answer.status == 200
    assert api.opened == ["https://api.github.com/repos/o/n"]  # the address the real call built
    (_, sent), = server.requests
    headers = {name.lower(): value for name, value in sent.items()}  # urllib spells names its own way; case is free
    assert headers["authorization"] == f"Bearer {canary}"
    assert headers["accept"] == "application/vnd.github+json"
    assert headers["x-github-api-version"] == "2022-11-28"
    assert headers["user-agent"] == net.USER_AGENT
    assert [k for k, v in headers.items() if canary in v] == ["authorization"]
    assert canary not in server.requests[0][0]  # not in the address either


def test_github_without_a_key_sends_no_authorization(api):
    api("GET", "/repos/o/n")
    (_, headers), = api.server.requests
    assert "Authorization" not in headers
    assert headers["Accept"] == "application/vnd.github+json" and headers["User-Agent"] == net.USER_AGENT


def test_github_returns_the_status_the_json_and_the_headers(api):
    answer = api("GET", "/repos/o/n")
    assert answer == net.Response(200, {"private": False, "full_name": "o/n"}, answer.headers)
    assert answer.headers["content-type"].startswith("application/json")  # header names come back lower-case


@pytest.mark.parametrize("status", [401, 403, 404, 500])
def test_github_error_statuses_are_answers_the_caller_reads(api, status):
    answer = api("GET", f"/status/{status}")
    assert answer.status == status
    if status == 500:
        assert answer.json is None  # not JSON: nothing is made up
    else:
        assert answer.json["message"] == "SECRET-SERVER-TEXT"  # the data is the caller's; it is never in an error text


def test_github_an_empty_answer_has_no_json(api):
    assert api("GET", "/status/204").json is None


@pytest.mark.parametrize("path", ["/redirect-ok", "/redirect-moved"])
def test_keyed_call_refuses_redirect(api, canary, path):
    """A redirect is never followed, so the key cannot be sent anywhere GitHub did not name in the call itself. The
    server sees one request only, and the error holds the status and fixed words."""
    with pytest.raises(net.NetError) as error:
        api("GET", path, canary)
    assert len(api.server.requests) == 1 and len(api.opened) == 1
    assert error.value.status in (301, 302)
    assert canary not in str(error.value) and "/small" not in str(error.value)
    assert str(error.value) == net.REDIRECT_REFUSED


def test_an_unkeyed_call_refuses_a_redirect_too(api):
    with pytest.raises(net.NetError):
        api("GET", "/redirect-ok")
    assert len(api.server.requests) == 1


def test_github_post_sends_the_json_body(api, canary):
    answer = api("POST", "/repos/o/n/issues", canary, {"title": "a", "labels": ["x"]})
    assert answer.status == 201 and answer.json == {"ok": True}
    assert json.loads(api.server.bodies[0]) == {"title": "a", "labels": ["x"]}
    headers = {name.lower(): value for name, value in api.server.requests[0][1].items()}
    assert headers["content-type"] == "application/json" and headers["authorization"] == f"Bearer {canary}"


def test_no_setting_or_env_var_changes_the_api_host(monkeypatch, tmp_path, canary):
    """GitHub's address is one constant. Environment variables that name another host (GitHub's own tools read these),
    a settings file naming one, and a proxy variable change nothing: the call is opened for api.github.com."""
    assert net._API_ORIGIN == "https://api.github.com"
    for name in ("GITHUB_API_URL", "GH_HOST", "GITHUB_SERVER_URL", "GITHUB_API", "API_ORIGIN", "GH_ENTERPRISE_TOKEN"):
        monkeypatch.setenv(name, "https://evil.example")
    (tmp_path / "settings.env").write_text("GITHUB_API_URL=https://evil.example\n", encoding="utf-8")
    opened = []

    def spy(self, request, *args, **kwargs):
        opened.append(request.full_url)
        raise net.urllib.error.URLError("no network in tests")

    monkeypatch.setattr(net.urllib.request.OpenerDirector, "open", spy)
    for path in ("/repos/o/n", "/repos/o/n/releases/latest"):
        with pytest.raises(net.NetError):
            net.github("GET", path, canary)
    assert opened == ["https://api.github.com/repos/o/n", "https://api.github.com/repos/o/n/releases/latest"]
    assert net._github_url("/repos/o/n") == "https://api.github.com/repos/o/n"


def test_a_proxy_variable_only_ever_sees_a_tunnel_to_github_never_the_key(monkeypatch, canary):
    """HTTPS_PROXY may send the call through a proxy, but only as a tunnel to api.github.com:443: the proxy is shown
    that name and nothing else (the request, with its Authorization, is inside TLS)."""
    seen = []
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)

    def proxy():
        connection, _ = listener.accept()
        with connection:
            connection.settimeout(5)
            try:
                seen.append(connection.recv(65536))
            except OSError:
                pass

    thread = threading.Thread(target=proxy, daemon=True)
    thread.start()
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{listener.getsockname()[1]}")
    monkeypatch.delenv("NO_PROXY", raising=False)
    try:
        with pytest.raises(net.NetError):
            net.github("GET", "/repos/o/n", canary)
        thread.join(timeout=10)
    finally:
        listener.close()
    assert seen and seen[0].startswith(b"CONNECT api.github.com:443 ")
    assert canary.encode() not in seen[0] and b"Authorization" not in seen[0]


@pytest.mark.parametrize("path", ["", "repos/o/n", "//evil.example/x", "/@evil.example/x", "/x@evil.example",
                                  "http://evil.example/x", "https://evil.example/", "/\\evil.example", "/x#frag",
                                  "/a b", "/a\nb", "/a\tb", "/../x", "/a/../b", "/a/./b", "/a//b", "/x?a=b c", "/x?a=b#c",
                                  "/x?\n", "/é", "/x:80", "/" + "a" * 3000, "/x?" + "a" * 3000, None, 5])
def test_github_path_allow_list(path, canary):
    with pytest.raises(ValueError) as error:
        net._github_url(path)
    assert canary not in str(error.value)
    with pytest.raises(ValueError):
        net.github("GET", path, canary)


def test_github_path_fuzz_keeps_the_host_and_stays_fast():
    """Many generated paths: each is refused or becomes an address on api.github.com; the slowest is measured."""
    import random

    rng = random.Random(20261120)
    alphabet = "abcXYZ019-._~/?=&%,@:#\\ \t\né[]{}()*+;'\"<>|^`!$"
    safe = "abcXYZ019-._~/"
    slowest = 0.0
    accepted = 0
    for index in range(6000):
        source = safe if index % 2 else alphabet
        text = "/" + "".join(rng.choice(source) for _ in range(rng.randrange(0, 60)))
        started = time.perf_counter()
        try:
            url = net._github_url(text)
        except ValueError:
            url = None
        slowest = max(slowest, time.perf_counter() - started)
        if url is not None:
            accepted += 1
            parts = net.urlsplit(url)
            assert (parts.scheme, parts.netloc, parts.username, parts.fragment) == ("https", "api.github.com", None, "")
            assert url.startswith("https://api.github.com/") and "\\" not in url and "@" not in url
    assert accepted > 500  # a check that refused everything would pass the loop above and prove nothing
    assert slowest < 0.05


def test_github_accepts_the_paths_the_tool_uses():
    for path in ("/repos/o/n", "/repos/o/n/releases/latest", "/repos/o/some-name.v2/issues?state=open&per_page=100",
                 "/repos/o/n/issues/12/comments", "/repos/o/n/issues/12"):
        assert net._github_url(path) == "https://api.github.com" + path


@pytest.mark.parametrize("method", ["get", "TRACE", "CONNECT", "", "GET /x HTTP/1.1\r\nX:", None])
def test_github_method_allow_list(method, canary):
    with pytest.raises(ValueError):
        net.github(method, "/repos/o/n", canary)


@pytest.mark.parametrize("key", ["", " ", "abc def", "abc\r\nX-Evil: 1", "abc\n", "a" * 300, "ключ", "abc:def", "ab\x00c",
                                 5, b"abc"])
def test_github_key_shape_allow_list_refuses_without_echoing_it(key, api):
    with pytest.raises(ValueError) as error:
        net.github("GET", "/repos/o/n", key)
    assert not isinstance(key, str) or not key.strip() or key not in str(error.value)
    assert api.server.requests == [] and api.opened == []  # nothing was sent


def test_github_tls_failure_says_nothing_of_the_key(monkeypatch, canary):
    def refused(self, req):
        raise net.urllib.error.URLError(ssl.SSLCertVerificationError("CERTIFICATE_VERIFY_FAILED " + req.full_url))

    monkeypatch.setattr(net.urllib.request.HTTPSHandler, "https_open", refused)
    monkeypatch.setattr(net.urllib.request, "getproxies", lambda: {})
    with pytest.raises(net.NetError) as error:
        net.github("GET", "/repos/o/n", canary)
    text = str(error.value) + repr(error.value) + "".join(traceback.format_exception(error.value))
    assert canary not in text and "CERTIFICATE" not in text.upper() and error.value.status is None


def test_github_uses_the_standard_checking_context(monkeypatch):
    seen = []
    real = ssl.create_default_context

    def spy(*args, **kwargs):
        context = real(*args, **kwargs)
        seen.append(context)
        return context

    def nowhere(self, req):
        raise net.urllib.error.URLError("no network in tests")

    monkeypatch.setattr(net.ssl, "create_default_context", spy)
    monkeypatch.setattr(net.urllib.request.HTTPSHandler, "https_open", nowhere)
    monkeypatch.setattr(net.urllib.request, "getproxies", lambda: {})
    with pytest.raises(net.NetError):
        net.github("GET", "/repos/o/n", None)
    assert seen and seen[0].verify_mode == ssl.CERT_REQUIRED and seen[0].check_hostname is True
    assert seen[0].keylog_filename is None


def test_github_takes_neither_an_address_nor_a_tls_policy():
    import inspect

    assert list(inspect.signature(net.github).parameters) == ["method", "path", "key", "body"]


def test_github_nothing_listening_is_a_net_error_without_a_status(monkeypatch):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    def https_open(self, req):
        return self.do_open(lambda host, **kw: http.client.HTTPConnection("127.0.0.1", port, timeout=kw.get("timeout")),
                            req)

    monkeypatch.setattr(net.urllib.request.HTTPSHandler, "https_open", https_open)
    monkeypatch.setattr(net.urllib.request, "getproxies", lambda: {})
    with pytest.raises(net.NetError) as error:
        net.github("GET", "/repos/o/n", None)
    assert error.value.status is None


def _secrets_logged(log) -> bool:
    """Whether the key log holds any secret lines (Python writes only a header line when the name is merely set)."""
    return log.exists() and b"SECRET" in log.read_bytes() or log.exists() and b"CLIENT_RANDOM" in log.read_bytes()


def _handshake(context, port):
    with socket.create_connection(("127.0.0.1", port), timeout=10) as raw:
        try:
            with context.wrap_socket(raw, server_hostname="127.0.0.1"):
                pass
        except ssl.SSLError:
            pass  # a refused certificate still ran the key schedule; what matters is whether keys were logged


def test_no_tls_key_log_is_written_even_when_the_environment_asks_for_one(server, good_cert, monkeypatch, tmp_path, canary):
    """Python's default context writes TLS session secrets to the file SSLKEYLOGFILE names. With such a log and the
    captured traffic the key in a request could be read back, so no context net makes may log."""
    log = tmp_path / "keys.log"
    monkeypatch.setenv("SSLKEYLOGFILE", str(log))
    port = server.server_address[1]
    control = ssl.create_default_context(cafile=str(good_cert[0]))
    assert control.keylog_filename == str(log)  # the control: an ordinary context does honour the variable...
    _handshake(control, port)
    assert _secrets_logged(log)  # ...and writes secrets, so the check below can fail
    control.keylog_filename = None  # lets go of the file so that it can be removed
    log.unlink()
    ours = net._tls_context()
    assert ours.keylog_filename is None and ours.verify_mode == ssl.CERT_REQUIRED and ours.check_hostname is True
    ours.load_verify_locations(cafile=str(good_cert[0]))
    _handshake(ours, port)
    assert not _secrets_logged(log)
    # and through the real code paths: downloads and JSON (a refused certificate, still a handshake) ...
    with pytest.raises(net.NetError):
        net.get_json(server.base + "/json")
    with pytest.raises(net.NetError):
        net.download_to_file(server.base + "/small", tmp_path / "x.part")
    # ... and the keyed call, whose every context is recorded
    made = []
    real = net._tls_context
    monkeypatch.setattr(net, "_tls_context", lambda: made.append(real()) or made[-1])
    monkeypatch.setattr(net.urllib.request.HTTPSHandler, "https_open",
                        lambda self, req: (_ for _ in ()).throw(net.urllib.error.URLError("no network")))
    monkeypatch.setattr(net.urllib.request, "getproxies", lambda: {})
    with pytest.raises(net.NetError):
        net.github("GET", "/repos/o/n", canary)
    assert made and all(each.keylog_filename is None for each in made)
    assert not _secrets_logged(log)


def test_a_context_handed_to_the_download_path_is_made_quiet_too(server, trusting, monkeypatch, tmp_path):
    log = tmp_path / "keys.log"
    monkeypatch.setenv("SSLKEYLOGFILE", str(log))
    trusting.keylog_filename = str(log)  # a context a test (or a caller) built, and left logging
    assert net.get_json(server.base + "/json", context=trusting) == {"tag": "v1", "n": 3}
    assert trusting.keylog_filename is None
    assert not _secrets_logged(log)  # (Python writes a header line when the name is set)


def test_github_a_silent_server_times_out(api, monkeypatch):
    monkeypatch.setattr(net, "TIMEOUT_SECONDS", 0.5)
    started = time.monotonic()
    with pytest.raises(net.NetError):
        api("GET", "/slow")
    assert time.monotonic() - started < 2.8


def test_github_answer_too_big_is_refused(api):
    with pytest.raises(net.NetError):
        api("GET", "/hugejson")


# ---- X Articles ------------------------------------------------------------------------------------------------
# As for the keyed call: the real function and its real opener, with only the transport beneath them faked.

X_ACTIVATE = "https://api.x.com/1.1/guest/activate.json"
X_READ = ("https://api.x.com/graphql/cdlQRFp3jA0rkHZOQqZM7Q/ArticleByTweetId"
          "?variables=%7B%22restId%22%3A%221234567890123%22%7D")
X_PASS = "1928374655647382910"


class _XHandler(BaseHTTPRequestHandler):
    """Answers what the test put in ``server.answers``, by method: the status, the body and more headers."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        sent = self.rfile.read(length)
        self.server.requests.append((self.command, self.path, {k.lower(): v for k, v in self.headers.items()}, sent))
        status, body, headers = self.server.answers[self.command]
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Connection", "close")
        if body == "cut":  # a chunked answer that ends before its last chunk
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self.wfile.write(b"5\r\nSERVE\r\n")
            self.close_connection = True
        else:
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    do_GET = do_POST = _answer


@pytest.fixture
def x_api(monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _XHandler)
    server.daemon_threads = True
    server.requests = []
    server.opened = []
    server.answers = {"POST": (200, json.dumps({"guest_token": X_PASS}).encode(), []),
                      "GET": (200, json.dumps({"data": {"MU": 1}}).encode(), [])}
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]

    def https_open(self, req):
        server.opened.append(req.full_url)
        return self.do_open(lambda host, **kw: http.client.HTTPConnection("127.0.0.1", port, timeout=kw.get("timeout")),
                            req)

    monkeypatch.setattr(net.urllib.request.HTTPSHandler, "https_open", https_open)
    monkeypatch.setattr(net.urllib.request, "getproxies", lambda: {})
    yield server
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def test_x_article_asks_for_a_pass_then_the_article(x_api):
    assert net.x_article("1234567890123") == {"data": {"MU": 1}}
    assert x_api.opened == [X_ACTIVATE, X_READ]
    (first, _, asked, body), (second, _, then, nothing) = x_api.requests
    assert (first, body, second, nothing) == ("POST", b"", "GET", b"")
    key = f"Bearer {net._X_WEB_KEY}"
    assert asked["authorization"] == key and then["authorization"] == key
    assert asked["user-agent"] == net.USER_AGENT == then["user-agent"]
    assert "x-guest-token" not in asked and then["x-guest-token"] == X_PASS
    assert not {"cookie", "referer"} & (set(asked) | set(then))
    assert len(net._X_WEB_KEY) > 80 and "%" not in net._X_WEB_KEY  # written decoded


def test_x_article_takes_neither_an_address_nor_a_key_nor_a_tls_policy():
    import inspect

    assert list(inspect.signature(net.x_article).parameters) == ["post_id"]


@pytest.mark.parametrize("method, asked", [("POST", 1), ("GET", 2)])
@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_x_article_never_follows_a_redirect(x_api, method, asked, status):
    x_api.answers[method] = (status, b"", [("Location", "https://evil.example/SERVER-TEXT")])
    with pytest.raises(net.NetError) as error:
        net.x_article("1234567890123")
    assert len(x_api.requests) == asked and len(x_api.opened) == asked
    assert not [url for url in x_api.opened if not url.startswith("https://api.x.com/")]
    assert error.value.status == status and "evil" not in str(error.value)


@pytest.mark.parametrize("post_id", ["", "1" * 21, "12a", "-1", "1.0", " 12", "12\n", "１２", "١٢", "1&x=2",
                                     None, 12, b"12"])
def test_x_article_refuses_a_number_of_another_shape(x_api, post_id):
    with pytest.raises(ValueError):
        net.x_article(post_id)
    assert x_api.requests == [] and x_api.opened == []


@pytest.mark.parametrize("answer", [
    {}, {"guest_token": ""}, {"guest_token": "12a"}, {"guest_token": "1" * 31}, {"guest_token": "12\r\nX-Evil: 1"},
    {"guest_token": "１２"}, {"guest_token": 12}, {"guest_token": None}, ["12"], "12",
])
def test_x_article_refuses_a_pass_that_is_not_digits(x_api, answer):
    x_api.answers["POST"] = (200, json.dumps(answer).encode(), [])
    with pytest.raises(net.NetError):
        net.x_article("1234567890123")
    assert len(x_api.requests) == 1  # no second call


@pytest.mark.parametrize("method", ["POST", "GET"])
@pytest.mark.parametrize("status, body", [
    (401, b'{"errors":[{"message":"SERVER-TEXT"}]}'),
    (429, b"SERVER-TEXT"),
    (500, b"SERVER-TEXT"),
    (204, b""),
    (200, b"SERVER-TEXT is not JSON"),
    (200, b"[" * 100_000 + b"]" * 100_000),
    (200, b'{"SERVER-TEXT": "' + b"a" * (4 * MIB) + b'"}'),
    (200, "cut"),
    (200, b"\xff\xfeSERVER-TEXT"),
])
def test_x_article_errors_hold_no_key_no_pass_and_no_server_text(x_api, method, status, body):
    x_api.answers[method] = (status, body, [])
    with pytest.raises(net.NetError) as error:
        net.x_article("1234567890123")
    text = str(error.value) + repr(error.value) + "".join(traceback.format_exception(error.value))
    assert net._X_WEB_KEY not in text and X_PASS not in text and "SERVER-TEXT" not in text
    assert len(x_api.requests) == (1 if method == "POST" else 2)


def test_x_article_reads_more_than_the_other_calls_and_still_has_a_limit(x_api):
    big = "a" * (3 * MIB)
    x_api.answers["GET"] = (200, json.dumps(big).encode(), [])
    assert net.x_article("1234567890123") == big
    fits = "a" * (4 * MIB - 2)  # with its two quotes, exactly the limit
    x_api.answers["GET"] = (200, json.dumps(fits).encode(), [])
    assert net.x_article("1234567890123") == fits
    x_api.answers["GET"] = (200, json.dumps(fits + "a").encode(), [])
    with pytest.raises(net.NetError):
        net.x_article("1234567890123")


def test_x_article_uses_the_standard_checking_context(monkeypatch):
    seen = []
    real = net._tls_context

    def nowhere(self, req):
        raise net.urllib.error.URLError("no network in tests")

    monkeypatch.setattr(net, "_tls_context", lambda: seen.append(real()) or seen[-1])
    monkeypatch.setattr(net.urllib.request.HTTPSHandler, "https_open", nowhere)
    monkeypatch.setattr(net.urllib.request, "getproxies", lambda: {})
    with pytest.raises(net.NetError) as error:
        net.x_article("1234567890123")
    assert error.value.status is None
    assert seen and seen[0].verify_mode == ssl.CERT_REQUIRED and seen[0].check_hostname is True
    assert seen[0].keylog_filename is None


def test_x_article_gives_both_calls_the_time_limit(x_api, monkeypatch):
    monkeypatch.setattr(net, "TIMEOUT_SECONDS", 0.5)
    seen = []
    real = net.urllib.request.OpenerDirector.open
    monkeypatch.setattr(net.urllib.request.OpenerDirector, "open",
                        lambda self, request, data=None, timeout=None: seen.append(timeout)
                        or real(self, request, data, timeout))
    net.x_article("1234567890123")
    assert seen == [0.5, 0.5]


# ---- the version check -----------------------------------------------------------------------------------------

def _release(tag):
    from fake_github import FakeGitHub, response

    return FakeGitHub({("GET", net.RELEASES_PATH): response(200, {"tag_name": tag, "draft": False})})


def test_version_check_newer_same_none():
    from fake_github import FakeGitHub, response, NOT_FOUND

    assert net.RELEASES_PATH == "/repos/sumguywhowantstobuild/transcript-shelf/releases/latest"
    assert net.check_release("0.2.0", _release("v0.3.0")) == net.ReleaseCheck("update", "v0.3.0")
    assert net.check_release("0.2.0", _release("0.10.0")).state == "update"  # numbers, not text: 10 is more than 9
    assert net.check_release("0.9.0", _release("v0.10.0")).state == "update"
    assert net.check_release("0.2.0", _release("v0.2.0")) == net.ReleaseCheck("current", "v0.2.0")
    assert net.check_release("0.2.0", _release("v0.1.5")).state == "ahead"
    assert net.check_release("0.2.0", _release("v0.2.1")).state == "update"
    none = FakeGitHub({("GET", net.RELEASES_PATH): response(404, NOT_FOUND)})
    assert net.check_release("0.2.0", none) == net.ReleaseCheck("none")
    assert none.calls == [("GET", net.RELEASES_PATH, None, None)]  # asked once, with no key


@pytest.mark.parametrize("tag", ["", "latest", "v1", "v1.2", "v1.2.3.4", "v1.2.x", "1.2.3-beta", "vv1.2.3", "v-1.2.3",
                                 None, 5, ["v1.2.3"]])
def test_version_check_unreadable_tag_is_not_guessed(tag):
    assert net.check_release("0.2.0", _release(tag)).state == "unreadable"


def test_version_check_other_answers_are_errors_with_fixed_words():
    from fake_github import FakeGitHub, response

    for answer in (response(403, {"message": "API rate limit exceeded"}), response(500), response(200, ["x"])):
        fake = FakeGitHub({("GET", net.RELEASES_PATH): answer})
        with pytest.raises(net.NetError) as error:
            net.check_release("0.2.0", fake)
        assert "rate limit" not in str(error.value)
    offline = FakeGitHub({("GET", net.RELEASES_PATH): net.NetError("The connection to the server failed.")})
    with pytest.raises(net.NetError):
        net.check_release("0.2.0", offline)


def test_the_version_is_one_number_in_one_place():
    from transcript_shelf import _version

    assert re.fullmatch(r"\d+\.\d+\.\d+", _version.__version__) and _version.__version__ == "0.3.3"
    text = (Path(__file__).parent.parent / "pyproject.toml").read_text(encoding="utf-8")
    assert 'dynamic = ["version"]' in text and "transcript_shelf._version.__version__" in text
    assert not re.search(r'^version\s*=\s*"', text, re.MULTILINE)  # no second, typed-in number
