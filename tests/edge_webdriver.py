"""Edge, driven through its own WebDriver over HTTP, from Python's standard library alone (no Selenium, no Playwright).

The page tests (test_site.py) use it to load the built pages, run axe-core in them, and read what the browser did. It is
sealed from the person's own Edge: always headless, always a fresh profile folder inside the test's own folder, no sign-in,
no extensions, no sync; the driver's and the browser's logs, the temporary folder and the application folders are the
test's own folder too. ``Edge`` kills the driver and the browser it started when it ends, also after a failure.

The driver is found in ``EDGEWEBDRIVER`` (a folder or the program; GitHub's Windows runners set it) or, on the maintainer's
laptop, ``build\\edgedriver\\msedgedriver.exe`` (docs/TESTING.md says how to get it). Without one, ``find_driver`` raises
``DriverMissing`` with a plain message, and the test that asked fails: a browser test is never skipped.
"""

import base64
import http.client
import json
import os
import socket
import subprocess
import time
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DRIVER_FILE = "msedgedriver.exe"


class DriverMissing(Exception):
    """The test cannot run because there is no Edge driver; the message says how to get one."""


class BrowserError(Exception):
    """The driver answered with an error."""


def find_driver(environ: dict | None = None, root: Path = ROOT) -> Path:
    environ = os.environ if environ is None else environ
    candidates = []
    from_environment = environ.get("EDGEWEBDRIVER")
    if from_environment:
        place = Path(from_environment)
        candidates.append(place if place.suffix.lower() == ".exe" else place / DRIVER_FILE)
    candidates.append(root / "build" / "edgedriver" / DRIVER_FILE)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise DriverMissing(
        "No Edge driver was found, so the page checks in a browser cannot run (they are never skipped). Set EDGEWEBDRIVER to the "
        "folder that holds msedgedriver.exe, or put it at build\\edgedriver\\msedgedriver.exe. Get the one that matches this "
        "PC's Edge from https://developer.microsoft.com/microsoft-edge/tools/webdriver/ (see docs/TESTING.md).")


def signed_in_accounts(profile: Path) -> list:
    """The accounts a browser profile folder holds: ``account_info`` entries and any account the Google or Microsoft services
    keep in its Preferences. [] means the file was read and held none; a missing or unreadable file is BrowserError, so that
    nothing read can never pass as "no account"."""
    preferences = Path(profile) / "Default" / "Preferences"
    try:
        data = json.loads(preferences.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise BrowserError(f"the profile's Preferences file could not be read at {preferences}") from None
    if not isinstance(data, dict):
        raise BrowserError("the profile's Preferences file is not an object")
    found = [entry for entry in (data.get("account_info") or [])]
    services = (data.get("google") or {}).get("services") or {}
    found += [{key: services[key]} for key in ("account_id", "last_account_id", "last_username", "signin") if services.get(key)]
    return found


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Edge:
    """One headless Edge in its own profile, under ``work`` (a folder of the test's own). Use it as a context manager."""

    def __init__(self, work: Path, driver: Path | None = None) -> None:
        self.work = Path(work)
        self._driver = driver or find_driver()
        self.arguments: list[str] = []
        self.profile = self.work / "profile"
        self._process: subprocess.Popen | None = None
        self._session: str | None = None
        self._base = ""
        self._connection: http.client.HTTPConnection | None = None

    # ---- starting and stopping -----------------------------------------------------------------------------------------

    def __enter__(self) -> "Edge":
        try:
            self._start()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _start(self) -> None:
        folders = {name: self.work / name for name in ("profile", "temp", "appdata", "localappdata", "logs")}
        for folder in folders.values():
            folder.mkdir(parents=True, exist_ok=True)
        environment = dict(os.environ, TEMP=str(folders["temp"]), TMP=str(folders["temp"]), APPDATA=str(folders["appdata"]),
                           LOCALAPPDATA=str(folders["localappdata"]))
        port = _free_port()
        self._base = f"http://127.0.0.1:{port}"
        log = open(folders["logs"] / "driver.log", "wb")
        try:
            self._process = subprocess.Popen(
                [str(self._driver), f"--port={port}", f"--log-path={folders['logs'] / 'driver-internal.log'}", "--verbose"],
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, env=environment)
        finally:
            log.close()
        deadline = time.monotonic() + 30
        while True:
            try:
                if (self._request("GET", "/status") or {}).get("ready"):
                    break
            except (OSError, urllib.error.URLError, BrowserError):
                pass
            if self._process.poll() is not None:
                raise BrowserError(f"the Edge driver ended at once (exit {self._process.returncode}); see {folders['logs']}")
            if time.monotonic() > deadline:
                raise BrowserError("the Edge driver did not become ready in 30 seconds")
            time.sleep(0.1)
        # --inprivate: Edge can sign a new profile in with the Windows account on its own, and a fresh folder, no first run and no
        # sync do not stop that; private mode does not sign in. The profile is read for any account too (signed_in_accounts).
        arguments = ["--headless=new", "--inprivate", f"--user-data-dir={folders['profile']}", "--no-first-run",
                     "--no-default-browser-check", "--disable-sync", "--disable-extensions", "--disable-background-networking", "--disable-component-update",
                     "--disable-default-apps", "--disable-gpu", "--hide-scrollbars", "--force-color-profile=srgb", "--no-proxy-server",
                     f"--log-file={folders['logs'] / 'browser.log'}",
                     # Anything but the local test server fails to resolve, so a request to another site cannot succeed.
                     "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"]
        self.arguments = arguments
        capabilities = {"browserName": "MicrosoftEdge",
                        "ms:edgeOptions": {"args": arguments, "perfLoggingPrefs": {"enableNetwork": True, "enablePage": False}},
                        "ms:loggingPrefs": {"performance": "ALL", "browser": "ALL"},
                        "goog:loggingPrefs": {"performance": "ALL", "browser": "ALL"}}
        answer = self.command("POST", "/session", {"capabilities": {"alwaysMatch": capabilities}}, session=False)
        self._session = answer["sessionId"]

    def close(self) -> None:
        """Ends the session, then the driver and everything it started (by process tree), whatever state they are in."""
        process, self._process = self._process, None
        if self._session is not None and process is not None and process.poll() is None:
            try:
                self._request("DELETE", f"/session/{self._session}", timeout=15)
            except (OSError, urllib.error.URLError, BrowserError):
                pass
        self._session = None
        self._drop_connection()
        if process is not None:
            if process.poll() is None:
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, stdin=subprocess.DEVNULL,
                               timeout=60)
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()

    # ---- the protocol --------------------------------------------------------------------------------------------------

    def _drop_connection(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            connection.close()

    def _request(self, method: str, path: str, body: dict | None = None, timeout: float = 120):
        """The reply's ``value`` as the driver sent it (any JSON), or BrowserError for an error status.

        Every command goes over one kept-open HTTP/1.1 connection to the driver: a new connection per command left thousands
        of closed sockets waiting on a CI runner and ran it out of socket addresses (WinError 10048, 2026-12-11). A kept
        connection the driver has closed (reset, or no reply at all) is opened again once, as HTTP clients do with a pooled
        connection; a fresh connection that fails is an error at once. A failure is OSError, as before."""
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json; charset=utf-8"}
        for attempt in (1, 2):
            reused = self._connection is not None
            if self._connection is None:
                address = self._base.removeprefix("http://")
                host, _, port = address.rpartition(":")
                self._connection = http.client.HTTPConnection(host, int(port), timeout=timeout)
            connection = self._connection
            connection.timeout = timeout
            if connection.sock is not None:
                connection.sock.settimeout(timeout)
            try:
                connection.request(method, path, body=data, headers=headers)
                reply = connection.getresponse()
                status, text = reply.status, reply.read().decode("utf-8", "replace")
            except (http.client.RemoteDisconnected, ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
                # Accepted: a reset after the driver ran a command and before its reply would send that command once more.
                # On Windows a stale kept connection shows as exactly such a reset, and a driver that resets mid-command has
                # usually ended, so the second try fails at once with ConnectionRefusedError.
                self._drop_connection()
                if reused and attempt == 1:
                    continue
                raise
            except http.client.HTTPException as error:
                self._drop_connection()
                raise OSError(f"{method} {path.split('/')[-1]}: {error!r}") from error
            except BaseException:
                self._drop_connection()
                raise
            if reply.will_close:
                self._drop_connection()
            break
        if status >= 400:
            try:
                value = json.loads(text).get("value", {})
            except ValueError:
                value = {}
            message = value.get("message", text) if isinstance(value, dict) else text
            raise BrowserError(f"{method} {path.split('/')[-1]}: {str(message)[:400]}") from None
        return json.loads(text).get("value")

    def command(self, method: str, path: str, body: dict | None = None, session: bool = True):
        full = f"/session/{self._session}{path}" if session else path
        return self._request(method, full, {} if body is None and method == "POST" else body)

    # ---- what the tests do --------------------------------------------------------------------------------------------

    def get(self, url: str) -> None:
        self.command("POST", "/url", {"url": url})

    def execute(self, script: str, *args):
        return self.command("POST", "/execute/sync", {"script": script, "args": list(args)})

    def execute_async(self, script: str, *args):
        """``script`` ends by calling ``arguments[arguments.length - 1]`` with its answer."""
        return self.command("POST", "/execute/async", {"script": script, "args": list(args)})

    def cdp(self, cmd: str, **params) -> dict:
        return self.command("POST", "/ms/cdp/execute", {"cmd": cmd, "params": params}) or {}

    def click(self, css: str) -> None:
        """A real click on the first element matching ``css`` (the driver moves the pointer there and presses)."""
        found = self.command("POST", "/element", {"using": "css selector", "value": css})
        element = next(iter(found.values()))
        # The page scrolls smoothly, so the element is brought into view at once first: a click while it still moves misses.
        self.execute("arguments[0].scrollIntoView({behavior: 'instant', block: 'center'})", {"element-6066-11e4-a52e-4f735466cecf": element})
        self.command("POST", f"/element/{element}/click", {})

    def signed_in_accounts(self, wait: float = 20) -> list:
        """The accounts this browser's own profile holds (see the module function); waits for Edge to write its Preferences file."""
        deadline = time.monotonic() + wait
        while not (self.profile / "Default" / "Preferences").is_file() and time.monotonic() < deadline:
            time.sleep(0.25)
        return signed_in_accounts(self.profile)

    def press_tab(self) -> None:
        """The Tab key, as a keyboard press (so the browser draws keyboard focus, as it does for a person)."""
        tab = ""
        keys = [{"type": "keyDown", "value": tab}, {"type": "keyUp", "value": tab}]
        self.command("POST", "/actions", {"actions": [{"type": "key", "id": "keyboard", "actions": keys}]})

    def set_viewport(self, width: int, height: int) -> None:
        self.cdp("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)

    def set_theme(self, theme: str, reduced_motion: bool = False) -> None:
        if theme not in ("light", "dark"):
            raise ValueError(theme)
        features = [{"name": "prefers-color-scheme", "value": theme},
                    {"name": "prefers-reduced-motion", "value": "reduce" if reduced_motion else "no-preference"}]
        self.cdp("Emulation.setEmulatedMedia", features=features)

    def log(self, kind: str) -> list[dict]:
        """The entries the browser's log of this kind holds since it was last read (``performance`` or ``browser``)."""
        return self.command("POST", "/se/log", {"type": kind}) or []

    def screenshot(self, path: Path, full_page: bool = True) -> None:
        if full_page:
            size = self.execute("return [Math.max(document.documentElement.scrollWidth, innerWidth), "
                                "Math.max(document.documentElement.scrollHeight, innerHeight)]")
            clip = {"x": 0, "y": 0, "width": size[0], "height": size[1], "scale": 1}
            data = self.cdp("Page.captureScreenshot", format="png", captureBeyondViewport=True, clip=clip)["data"]
        else:
            data = self.command("GET", "/screenshot")
        Path(path).write_bytes(base64.b64decode(data))
