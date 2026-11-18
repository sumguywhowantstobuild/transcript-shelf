"""net.py: HTTPS only, checked certificates, redirects to https only, a size limit, a timeout, one fixed User-Agent.

Everything here talks to a local HTTPS server on 127.0.0.1. Its certificate is made at test time by the openssl that
ships with Git for Windows and is never committed (a private key in the repository would trip the secret scan)."""

import getpass
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from study_transcriber import net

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
        else:
            self._send(404)


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, cert: Path, key: Path):
        super().__init__(("127.0.0.1", 0), _Handler)
        self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._context.load_cert_chain(str(cert), str(key))
        self.requests: list[tuple[str, dict]] = []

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
    assert net.USER_AGENT.startswith("study-transcriber/")
    assert len(net.USER_AGENT.split("/")) == 2 and net.USER_AGENT.split("/")[1]


def test_user_agent_says_unknown_without_package_metadata(monkeypatch):
    def missing(name):
        raise net.importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(net.importlib.metadata, "version", missing)
    assert net._user_agent() == "study-transcriber/unknown"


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
