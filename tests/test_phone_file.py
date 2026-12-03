"""The phone button: the HTTP Shortcuts import file ``phone/send-to-transcript-shelf.json`` (Task 15, half 1).

The file is read as data (no phone is needed): its shape is checked against the importer of HTTP Shortcuts 4.10.0
(MIT, https://github.com/Waboodoo/HTTP-Shortcuts, tag ``v4.10.0``: ``import_export/ImportExport.kt``, ``models/``,
``ImportRepository.kt``), and its three scripts are run in Node with the app's script functions replaced by fakes
(the scenarios below). Only a made-up value (``MU-``, ``.invalid``) stands in for a link or a name; no test holds a
key: every key-shaped value is built from pieces at test time."""

import json
import re
import shutil
import subprocess
import tomllib
import uuid
from pathlib import Path

import pytest

from study_transcriber import resources

FILE = "phone/send-to-transcript-shelf.json"
PACKAGE = Path(resources.__file__).parent
PYPROJECT = PACKAGE.parent.parent / "pyproject.toml"

# The words, exactly (design Task 4, plus the 404 case the phone try added).
NO_LINK = "Not sent: there's no link in this share."
NO_CONNECTION = "Not sent: no connection. Share it again when you're online."
NO_ANSWER = "Not sent: GitHub didn't answer. Share it again in a minute."
KEY_REFUSED = "Not sent: the phone key was refused. Make a new key (phone guide, renewing keys)."
NO_INBOX = "Not sent: the inbox wasn't found, or the key can't see it. Check the inbox name and the key's permission."
PUBLIC_INBOX = "Not sent: the inbox is public. Make it private on GitHub, then share again."
SAVED = "Saved to inbox"
TITLE = "Not sent"  # the title of every failure dialog (finding 13)
ALL_MESSAGES = [NO_LINK, NO_CONNECTION, NO_ANSWER, KEY_REFUSED, NO_INBOX, PUBLIC_INBOX]
SHARED_WORDS = [NO_CONNECTION, NO_ANSWER, KEY_REFUSED, NO_INBOX]  # in the prepare and the failure script, word for word
TEST_INBOX = "MU-owner/MU-inbox"
TEST_KEY = "MU-phone-key-value"  # not key-shaped; the tests look for it in every dialog
SHARED_START = "// --- shared with the other script"
SHARED_END = "// --- end of the shared part ---"

# The field names the importer reads, per object, from the model classes of tag v4.10.0 (``import_export/models/``).
# A name not listed is ignored by the app without a word, so a misspelt field would silently do nothing.
BASE_FIELDS = {"version", "compatibilityVersion", "originDeviceId", "createdAt", "categories", "variables",
               "certificatePins", "workingDirectories", "title", "globalCode", "userAgent", "defaultBrowser"}
CATEGORY_FIELDS = {"id", "name", "iconName", "layoutType", "alignment", "background", "hidden", "hiddenLabels",
                   "scale", "shortcutClickBehavior", "sections", "shortcuts"}
SHORTCUT_FIELDS = {
    "id", "executionType", "name", "description", "iconName", "iconBackground", "hidden", "method", "url", "username",
    "password", "authToken", "section", "bodyContent", "timeout", "waitForInternet", "acceptAllCertificates",
    "certificateFingerprint", "authentication", "launcherShortcut", "secondaryLauncherShortcut",
    "quickSettingsTileShortcut", "delay", "repetitionInterval", "networkPreference", "requestBodyType", "contentType",
    "responseHandling", "fileUploadOptions", "confirmation", "followRedirects", "acceptCookies", "keepConnectionOpen",
    "protocolVersion", "proxy", "proxyHost", "proxyPort", "proxyUsername", "proxyPassword", "wifiSsid", "clientCert",
    "codeOnPrepare", "codeOnSuccess", "codeOnFailure", "browserPackageName", "excludeFromHistory",
    "excludeFromFileSharing", "runInForegroundService", "runOnAppStart", "wolMacAddress", "wolPort",
    "wolBroadcastAddress", "headers", "parameters"}
VARIABLE_FIELDS = {"id", "key", "type", "value", "data", "rememberValue", "urlEncode", "jsonEncode", "title", "message",
                   "isShareText", "isShareTitle", "isMultiline", "isExcludeValueFromExport", "isSecret"}
HEADER_FIELDS = {"key", "value"}
RESPONSE_FIELDS = {"actions", "uiType", "successOutput", "failureOutput", "contentType", "charset", "successMessage",
                   "includeMetaInfo", "jsonArrayAsTable", "monospace", "fontSize", "javaScriptEnabled",
                   "storeDirectoryId", "storeFileName", "replaceFileIfExists"}

# What a GitHub key looks like: fine-grained (``github_pat_``), classic (``ghp_``), and the OAuth, server and user
# ones, and the old 40-hex form.
_KEY_SHAPES = (re.compile(r"ghp_"), re.compile(r"github_pat_"), re.compile(r"gho_"), re.compile(r"ghs_"),
               re.compile(r"ghu_"), re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{40}(?![0-9A-Fa-f])"))


def key_shapes_in(text: str) -> list[str]:
    return [pattern.pattern for pattern in _KEY_SHAPES if pattern.search(text)]


def _no_duplicate_names(pairs):
    names = [name for name, _ in pairs]
    assert len(names) == len(set(names)), f"a repeated name in one object: {sorted(names)}"
    return dict(pairs)


@pytest.fixture(scope="module")
def raw_bytes() -> bytes:
    return resources.path(FILE).read_bytes()


@pytest.fixture(scope="module")
def data(raw_bytes) -> dict:
    return json.loads(raw_bytes.decode("utf-8"), object_pairs_hook=_no_duplicate_names)


@pytest.fixture(scope="module")
def variables(data) -> dict:
    return {variable["key"]: variable for variable in data["variables"]}


@pytest.fixture(scope="module")
def shortcut(data) -> dict:
    return data["categories"][0]["shortcuts"][0]


def headers_of(shortcut: dict) -> dict:
    return {header["key"]: header["value"] for header in shortcut["headers"]}


def every_string(node):
    """Every string in the parsed data: names as well as values."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for name, value in node.items():
            yield name
            yield from every_string(value)
    elif isinstance(node, list):
        for item in node:
            yield from every_string(item)


# ---- the file and its format --------------------------------------------------------------------------------------

def test_file_is_plain_utf8_json_without_a_byte_order_mark(raw_bytes):
    assert raw_bytes and not raw_bytes.startswith(b"\xef\xbb\xbf")
    raw_bytes.decode("utf-8")
    assert json.loads(raw_bytes.decode("utf-8")), "the file must parse and not be empty"


def test_version_and_compatibility_version(data):
    # ImportExport.kt: VERSION = 92, COMPATIBILITY_VERSION = 90 (4.10.0). version 92 needs no migration.
    assert data["version"] == 92 and data["compatibilityVersion"] == 90
    assert isinstance(data["version"], int) and isinstance(data["compatibilityVersion"], int)


def test_only_fields_the_importer_reads(data):
    checked = 0
    assert set(data) <= BASE_FIELDS
    for category in data["categories"]:
        assert set(category) <= CATEGORY_FIELDS
        for one in category["shortcuts"]:
            assert set(one) <= SHORTCUT_FIELDS
            assert set(one["responseHandling"]) <= RESPONSE_FIELDS
            for header in one["headers"]:
                assert set(header) <= HEADER_FIELDS
                checked += 1
    for variable in data["variables"]:
        assert set(variable) <= VARIABLE_FIELDS
        checked += 1
    assert checked == 4 + 4, "four variables and four headers were checked"


def test_file_passes_the_importers_own_validation_rules(data):
    """``ImportExportBase.validate`` and the model ``validate`` functions of 4.10.0, one by one."""
    uuid_form = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
    assert data["version"] > 0
    ids = []
    for category in data["categories"]:
        assert category["name"].strip() and uuid_form.fullmatch(category["id"])
        ids.append(category["id"])
        for one in category["shortcuts"]:
            assert uuid_form.fullmatch(one["id"]) and one["name"].strip()
            ids.append(one["id"])
            assert one["timeout"] == 0 or 250 <= one["timeout"] <= 24 * 60 * 60 * 1000
            assert one["method"] in {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "TRACE"}
            assert re.match(r"^(http(s?)://.+)", one["url"], re.IGNORECASE)  # Validation.isAcceptableHttpUrl
            for header in one["headers"]:
                assert header["key"] and all("!" <= ch <= "~" for ch in header["key"])  # isValidInHeaderName
                assert all((ch > "\x1f" or ch == "\t") and ch < "\x7f" for ch in header["value"])  # ...InHeaderValue
            response = one["responseHandling"]
            assert response["uiType"] in {"toast", "notification", "dialog", "window"}
            assert response["successOutput"] in {"response", "message", "none"}
            assert response["failureOutput"] in {"detailed", "simple", "none"}
    keys = []
    for variable in data["variables"]:
        assert uuid_form.fullmatch(variable["id"])
        ids.append(variable["id"])
        assert re.fullmatch(r"[A-Za-z0-9_]{1,30}", variable["key"])  # Variables.VARIABLE_KEY_REGEX
        keys.append(variable["key"])
        assert variable.get("type", "constant") == "constant"
    assert len(ids) == len(set(ids)) and len(keys) == len(set(keys)) and len(ids) == 2 + 4


def test_one_category_one_shortcut_named_send_to_transcript_shelf(data):
    assert len(data["categories"]) == 1 and len(data["categories"][0]["shortcuts"]) == 1
    assert data["categories"][0]["shortcuts"][0]["name"] == "Send to Transcript Shelf"


def test_launcher_flag_is_on_and_share_variable_is_set_up(shortcut, variables):
    # ImportRepository.kt (line 270): launcherShortcut = shortcut.launcherShortcut == true: "Show as app shortcut on
    # launcher", the one thing that puts the button in Direct Share.
    assert shortcut["launcherShortcut"] is True
    shared = variables["shared_text"]
    assert shared["isShareText"] is True and shared["jsonEncode"] is True
    assert not shared.get("isShareTitle") and not shared.get("isSecret") and not shared.get("value")
    # ShareUtil.isTextShareTarget: the shortcut is offered for shared text only when it uses a share variable.
    assert "{{shared_text}}" in shortcut["bodyContent"]


def test_variables_inbox_link_and_the_key(variables):
    assert set(variables) == {"shared_text", "phone_key", "inbox", "link"}
    inbox, link = variables["inbox"], variables["link"]
    assert not inbox.get("value") and not inbox.get("isSecret") and not inbox.get("isShareText")
    assert link["jsonEncode"] is True and not link.get("value") and not link.get("isShareText")
    assert not link.get("isSecret")


def test_request_is_a_post_to_the_issues_of_the_inbox(shortcut):
    assert shortcut["method"] == "POST"
    assert shortcut["url"] == "https://api.github.com/repos/{{inbox}}/issues"
    assert shortcut["timeout"] == 20_000
    assert headers_of(shortcut) == {
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer {{phone_key}}",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
    }
    assert len(shortcut["headers"]) == 4


def test_redirects_are_never_followed_and_nothing_is_kept_in_the_apps_history(shortcut):
    # followRedirects: a redirect would send the key to another address; excludeFromHistory: the app's history keeps the
    # request headers (HttpRequester.kt logs HistoryEvent.HttpRequestSent with them, unless this flag is set).
    assert shortcut["followRedirects"] is False
    assert shortcut["excludeFromHistory"] is True


# ---- no key in the file -----------------------------------------------------------------------------------------

def test_shortcut_file_has_no_key_value(raw_bytes, data):
    text = raw_bytes.decode("utf-8")
    strings = list(every_string(data))
    assert len(strings) > 40, "the scan must have read the file's strings"
    assert key_shapes_in(text) == []
    assert [s for s in strings if key_shapes_in(s)] == []
    # no variable of the file carries a value that looks like anything a person would paste in
    for variable in data["variables"]:
        assert not variable.get("value")


def test_key_shape_scan_finds_every_shape_it_names():
    """The scan above must fire: each shape (built here from pieces, never written whole) is found, and a plain text,
    a UUID and a too-short hex string are not."""
    pieces = {"ghp_": "gh" + "p_" + "A1" * 18, "github_pat_": "github" + "_pat_" + "B2" * 20,
              "gho_": "gh" + "o_" + "C3" * 18, "ghs_": "gh" + "s_" + "D4" * 18, "ghu_": "gh" + "u_" + "E5" * 18,
              "40-hex": "ab12" * 10}
    for name, sample in pieces.items():
        assert key_shapes_in(f'{{"value": "{sample}"}}'), name
    assert len({tuple(key_shapes_in(sample)) for sample in pieces.values()}) == 6
    for harmless in ("Send to Transcript Shelf", str(uuid.uuid4()), "ab12" * 9, "https://api.github.com/repos"):
        assert key_shapes_in(harmless) == []


def test_shortcut_key_variable_secret_and_excluded(variables):
    key = variables["phone_key"]
    assert key["isSecret"] is True
    assert key["isExcludeValueFromExport"] is True
    assert not key.get("value")  # empty: the person pastes it on the phone
    assert key.get("type", "constant") == "constant"
    assert not key.get("isShareText") and not key.get("isShareTitle")
    # nothing else is a secret or hides its value: the inbox name is plain text the person can read and fix
    others = {name: variable for name, variable in variables.items() if name != "phone_key"}
    assert all(not v.get("isSecret") for v in others.values())


def test_the_key_is_used_in_the_authorization_header_only(shortcut, data):
    """Not in the address, the body (it would be sent as issue text), another header or any script."""
    placeholder = "{{phone_key}}"
    holders = [name for name, value in shortcut.items() if isinstance(value, str) and placeholder in value]
    assert holders == []
    assert [h["key"] for h in shortcut["headers"] if placeholder in h["value"]] == ["Authorization"]
    for script in ("codeOnSuccess", "codeOnFailure"):
        assert "phone_key" not in shortcut[script]
    assert "phone_key" not in shortcut["responseHandling"]["successMessage"]
    # the prepare script reads it once, for the privacy check's Authorization header, and never near a dialog
    prepare = shortcut["codeOnPrepare"]
    assert prepare.count("phone_key") == 1 and 'getVariable("phone_key")' in prepare
    keyed = [line for line in prepare.splitlines() if "phone_key" in line]
    assert len(keyed) == 1 and keyed[0].strip().startswith('"Authorization": "Bearer " + getVariable("phone_key")')
    assert not [line for line in prepare.splitlines() if "showDialog" in line and ("key" in line.lower())]


# ---- the body ----------------------------------------------------------------------------------------------------

def _app_encoding(value: str) -> str:
    """What the app does for a variable marked JSON-encoded: ``JSONObject.quote(value)`` without its quotes
    (VariableManager.encodeValue); Android's escapes also write ``/`` as ``\\/``."""
    return json.dumps(value, ensure_ascii=False)[1:-1].replace("/", "\\/")


def _plain_encoding(value: str) -> str:
    return json.dumps(value, ensure_ascii=True)[1:-1]


AWKWARD_TEXTS = [
    "plain https://example.invalid/MU-clip",
    'say "hi"\nnext line\r\nand a tab\there \\ a backslash',
    "line one\n\nhttps://example.invalid/MU-a?x=1&y=\"2\"  end",
    "emoji \U0001f600 and é and <b>markup</b> and {{inbox}} and {{phone_key}}",
    "",
]


@pytest.mark.parametrize("encode", [_app_encoding, _plain_encoding], ids=["android-style", "ascii"])
@pytest.mark.parametrize("text", AWKWARD_TEXTS)
def test_shortcut_body_is_json_encoded(shortcut, variables, encode, text):
    assert variables["shared_text"]["jsonEncode"] is True and variables["link"]["jsonEncode"] is True
    body = shortcut["bodyContent"]
    assert re.findall(r"\{\{(\w+)\}\}", body) == ["link", "shared_text"]  # nothing else, and no key
    link = "https://example.invalid/MU-link?a=\"1\"&b=\\2"
    substituted = body.replace("{{link}}", encode(link)).replace("{{shared_text}}", encode(text))
    assert json.loads(substituted) == {"title": link, "body": text}
    assert list(json.loads(substituted)) == ["title", "body"]
    assert shortcut.get("requestBodyType", "custom_text") == "custom_text"


def test_body_template_alone_is_json_around_two_quoted_placeholders(shortcut):
    template = json.loads(shortcut["bodyContent"].replace("{{link}}", "L").replace("{{shared_text}}", "S"))
    assert template == {"title": "L", "body": "S"}


# ---- the words ---------------------------------------------------------------------------------------------------

def _scripts(shortcut: dict) -> dict:
    return {name: shortcut[name] for name in ("codeOnPrepare", "codeOnSuccess", "codeOnFailure")}


def test_shortcut_failure_dialog_texts(shortcut, data):
    """Every word above is present exactly, as one JavaScript string, once in the whole file, and no other
    ``Not sent`` text exists."""
    scripts = _scripts(shortcut)
    assert all(scripts.values()), "all three scripts are written"
    whole = json.dumps(data, ensure_ascii=False)
    for message in ALL_MESSAGES:
        # the prepare and the failure script share four of the words (see the next test): twice; the others once
        times = 2 if message in SHARED_WORDS else 1
        literal = json.dumps(message, ensure_ascii=False)[1:-1]  # as it stands inside the JSON file
        quoted = '\\"' + literal + '\\"'  # a JavaScript string in double quotes, inside a JSON string
        assert whole.count(quoted) == times, message
        assert sum(script.count('"' + message + '"') for script in scripts.values()) == times, message
    sentences = re.findall(r"Not sent:[^\"]*", "\n".join(scripts.values()))
    assert sorted(sentences) == sorted(ALL_MESSAGES + SHARED_WORDS)
    assert shortcut["responseHandling"]["successMessage"] == SAVED
    # the dialog title is a word of its own, said once in the shared part
    assert scripts["codeOnPrepare"].count(f'var TITLE = "{TITLE}";') == 1
    assert scripts["codeOnFailure"].count(f'var TITLE = "{TITLE}";') == 1


def _shared_part(script: str) -> str:
    start = script.index(SHARED_START)
    end = script.index(SHARED_END, start) + len(SHARED_END)
    return script[start:end]


def test_the_shared_words_and_rules_are_the_same_text_in_both_scripts(shortcut):
    """The privacy check in the prepare script and the failure script give the same words to the same answers, because
    the part that decides is one block of text, copied. A change to one that is not in the other fails here."""
    prepare, failure_script = shortcut["codeOnPrepare"], shortcut["codeOnFailure"]
    shared = _shared_part(prepare)
    assert shared == _shared_part(failure_script)
    assert len(shared) > 800 and all(word in shared for word in SHARED_WORDS)
    assert prepare.count(SHARED_START) == 1 and failure_script.count(SHARED_START) == 1
    assert "function failureWords(" in shared


def test_success_is_a_toast_and_the_app_shows_no_failure_of_its_own(shortcut):
    response = shortcut["responseHandling"]
    # ResponseUiType "toast" with ResponseSuccessOutput "message": HttpExecutionType.handleDisplayingOfResult shows
    # successMessage in a short toast; failureOutput "none" leaves each failure to the script's dialog.
    assert response["uiType"] == "toast" and response["successOutput"] == "message"
    assert response["failureOutput"] == "none"
    assert response["successMessage"] == "Saved to inbox"


def test_the_file_ships_as_package_data():
    """The file is listed in ``pyproject.toml``'s package data and found on disk by that list (as ``fonts/*`` is;
    the engine's files go into the installer's bundle with the rest of the package in a later task)."""
    config = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    patterns = config["tool"]["setuptools"]["package-data"]["study_transcriber"]
    listed = {path for pattern in patterns for path in PACKAGE.glob(pattern)}
    assert resources.path(FILE) in listed
    assert PACKAGE / "phone" / "no-such-file.json" not in listed  # the list is read from disk, not made up


# ---- the scripts, run -------------------------------------------------------------------------------------------

HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const [scriptsPath, casesPath] = process.argv.slice(2);
const scripts = JSON.parse(fs.readFileSync(scriptsPath, "utf8"));
const cases = JSON.parse(fs.readFileSync(casesPath, "utf8"));

function makeResponse(spec) {
  const headers = spec.headers || {};
  return {
    statusCode: spec.statusCode,
    body: spec.body === undefined ? "" : spec.body,
    headers: headers,
    // the app answers null for a header that is not there; the name is matched exactly as asked
    getHeader: (name) => (Object.prototype.hasOwnProperty.call(headers, name) ? headers[name] : null),
  };
}

function runCase(c) {
  const out = {dialogs: [], titles: [], set: {}, aborted: false, treatAsFailure: false, error: null, http: [], events: []};
  const sandbox = {
    // sendHttpRequest as 4.10.0 answers it (SendHttpRequestAction.kt): status "success" (2xx and 3xx), "httpError", or
    // "networkError" with the message and a null response; the response has body, headers, cookies, statusCode and
    // NO getHeader
    sendHttpRequest: (url, options) => {
      out.http.push({url: url, options: JSON.parse(JSON.stringify(options || {}))});
      out.events.push("http");
      const spec = c.http;
      if (!spec) throw new Error("no fake answer for this case");
      if (spec.status === "networkError") return {status: "networkError", networkError: spec.networkError, response: null};
      const r = spec.response;
      return {status: spec.status, response: {body: r.body === undefined ? "" : r.body, headers: r.headers || {}, cookies: {}, statusCode: r.statusCode}};
    },
    getVariable: (key) => {
      if (!Object.prototype.hasOwnProperty.call(c.variables || {}, key)) throw new Error("no variable " + key);
      return c.variables[key];
    },
    setVariable: (key, value) => { out.set[key] = value; out.events.push("set"); },
    showDialog: (message, title) => { out.dialogs.push(message); out.titles.push(title === undefined ? null : title); return {result: "ok"}; },
    abort: () => { out.aborted = true; throw "Abort"; },
    abortAndTreatAsFailure: () => { out.treatAsFailure = true; throw "Abort"; },
  };
  sandbox.alert = sandbox.showDialog;
  // a name the app does not define is a ReferenceError here, as in the app: "response" and "networkError" are set
  // (to null, when there is nothing) or left out, per case
  if (Object.prototype.hasOwnProperty.call(c, "response")) sandbox.response = c.response === null ? null : makeResponse(c.response);
  if (Object.prototype.hasOwnProperty.call(c, "networkError")) sandbox.networkError = c.networkError;
  try {
    vm.runInNewContext(scripts[c.script], sandbox, {timeout: 2000});
  } catch (e) {
    if (e !== "Abort") out.error = String(e);
  }
  return out;
}
process.stdout.write(JSON.stringify(cases.map(runCase)));
"""

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="Node is not installed: the phone scripts are not run")


def run_scripts(shortcut: dict, cases: list[dict], tmp_path: Path) -> list[dict]:
    (tmp_path / "harness.js").write_text(HARNESS, encoding="utf-8")
    (tmp_path / "scripts.json").write_text(json.dumps(_scripts(shortcut)), encoding="utf-8")
    (tmp_path / "cases.json").write_text(json.dumps(cases), encoding="utf-8")
    done = subprocess.run([NODE, str(tmp_path / "harness.js"), str(tmp_path / "scripts.json"),
                           str(tmp_path / "cases.json")], capture_output=True, text=True, encoding="utf-8",
                          timeout=60, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    results = json.loads(done.stdout)
    assert len(results) == len(cases) > 0, "every scenario must have been run"
    return results


def answer(status="success", code=200, body='{"private": true}', headers=None, network_error=None) -> dict:
    """What ``sendHttpRequest`` gives back for the privacy check."""
    if status == "networkError":
        return {"status": status, "networkError": network_error}
    return {"status": status, "response": {"statusCode": code, "body": body, "headers": headers or {}}}


def share(text: str, encode=_app_encoding, http=None) -> dict:
    return {"script": "codeOnPrepare", "http": http or answer(),
            "variables": {"shared_text": encode(text), "inbox": TEST_INBOX, "phone_key": TEST_KEY}}


LINK_CASES = [
    # (what the app shared, the link sent). The four apps share the link alone (phone try, 2026-11-17); other apps or
    # versions may put words around it.
    ("https://vt.tiktok.com/MU-code/", "https://vt.tiktok.com/MU-code/"),
    ("https://www.instagram.com/reel/MU-reel/?rpxt=MU-code", "https://www.instagram.com/reel/MU-reel/?rpxt=MU-code"),
    ("https://www.facebook.com/share/v/MU-code/", "https://www.facebook.com/share/v/MU-code/"),
    ("https://x.com/MU-user/status/1/video/1?a=MU-a&s=09", "https://x.com/MU-user/status/1/video/1?a=MU-a&s=09"),
    ("Look at this https://example.invalid/MU-clip/ #fyp", "https://example.invalid/MU-clip/"),
    ("first https://example.invalid/MU-one then https://example.invalid/MU-two", "https://example.invalid/MU-one"),
    ("words\nhttps://example.invalid/MU-clip\nmore words", "https://example.invalid/MU-clip"),
    ('He said "see https://example.invalid/MU-quote", then left', "https://example.invalid/MU-quote"),
    ("(https://example.invalid/MU-paren).", "https://example.invalid/MU-paren"),
    ("<https://example.invalid/MU-angle>", "https://example.invalid/MU-angle"),
    ("is it https://example.invalid/MU-q?!", "https://example.invalid/MU-q"),
    ("[https://example.invalid/MU-sq];", "https://example.invalid/MU-sq"),
    ("'https://example.invalid/MU-single':", "https://example.invalid/MU-single"),
    ("see http://example.invalid/MU-plain now", "http://example.invalid/MU-plain"),
    ("HTTPS://EXAMPLE.INVALID/MU-UP", "HTTPS://EXAMPLE.INVALID/MU-UP"),
    ("https://example.invalid/MU-aé\U0001f600b", "https://example.invalid/MU-aé\U0001f600b"),
    ("https://example.invalid/MU-slash/", "https://example.invalid/MU-slash/"),
    ("tab\tthen https://example.invalid/MU-nbsp after", "https://example.invalid/MU-nbsp"),
]

NO_LINK_TEXTS = ["", "just words, no link", "ftp://example.invalid/MU-file", "https://", "see https://. now",
                 "http://!!!", "example.invalid/MU-without-a-scheme"]


@needs_node
@pytest.mark.parametrize("encode", [_app_encoding, _plain_encoding], ids=["android-style", "ascii"])
def test_script_finds_the_first_link_and_sends_it_as_the_title(shortcut, tmp_path, encode):
    cases = [share(text, encode) for text, _ in LINK_CASES]
    results = run_scripts(shortcut, cases, tmp_path)
    assert len(results) == len(LINK_CASES) >= 15
    for (text, expected), result in zip(LINK_CASES, results):
        assert result["error"] is None, text
        assert result["dialogs"] == [] and result["aborted"] is False, text
        assert result["set"] == {"link": expected}, text
        assert result["events"] == ["http", "set"], text  # the privacy check came first, then the link was set


# The collector's rule (Links accepted: http or https, no whitespace, at most 2048 characters) and the phone's own:
# a host with at least one dot and no user info (finding 8).
LONG_OK = "https://example.invalid/" + "a" * (2048 - len("https://example.invalid/"))
assert len(LONG_OK) == 2048
BOUNDARY_LINKS = [
    (LONG_OK, True),
    (LONG_OK + "a", False),  # 2049
    (LONG_OK + ".", True),  # 2049 before trimming, 2048 after
    (LONG_OK[:-1] + "?!", True),  # 2049 with a trimmed end
    ("https:///clip", False),
    ("http:///clip", False),
    ("https://localhost/clip", False),
    ("https://user@example.invalid/clip", False),
    ("https://user:MU-secret@example.invalid/clip", False),
    ("https://.invalid/clip", False),
    ("https://example..invalid/clip", False),
    ("https://example.invalid:8080/clip", True),
    ("https://example.invalid", True),
    ("https://example.invalid?x=1", True),
    ("https://example.invalid#frag", True),
    ("https://a.b/c", True),
]


@needs_node
@pytest.mark.parametrize("encode", [_app_encoding, _plain_encoding], ids=["android-style", "ascii"])
def test_links_the_laptop_would_not_collect_are_never_sent(shortcut, tmp_path, encode):
    cases = [share(link, encode) for link, _ in BOUNDARY_LINKS]
    results = run_scripts(shortcut, cases, tmp_path)
    assert sum(1 for _, ok in BOUNDARY_LINKS if ok) >= 6 and sum(1 for _, ok in BOUNDARY_LINKS if not ok) >= 8
    for (link, ok), result in zip(BOUNDARY_LINKS, results):
        label = f"{len(link)} chars: {link[:60]}"
        assert result["error"] is None, label
        if ok:
            assert result["dialogs"] == [] and result["aborted"] is False, label
            assert result["set"]["link"] == link.rstrip(".?!"), label
            assert len(result["set"]["link"]) <= 2048, label
        else:
            assert result["dialogs"] == [NO_LINK] and result["titles"] == [TITLE], label
            assert result["aborted"] is True and result["set"] == {} and result["http"] == [], label


@needs_node
@pytest.mark.parametrize("encode", [_app_encoding, _plain_encoding], ids=["android-style", "ascii"])
def test_no_link_shows_the_dialog_and_aborts_before_anything_is_set(shortcut, tmp_path, encode):
    results = run_scripts(shortcut, [share(text, encode) for text in NO_LINK_TEXTS], tmp_path)
    assert len(results) == len(NO_LINK_TEXTS) >= 6
    for text, result in zip(NO_LINK_TEXTS, results):
        assert result["error"] is None, text
        assert result["dialogs"] == [NO_LINK], text
        assert result["titles"] == [TITLE], text
        assert result["aborted"] is True and result["set"] == {}, text  # abort() ran and nothing was sent on
        assert result["http"] == [], text  # a share with no link does not even ask GitHub


@needs_node
def test_a_share_that_was_not_json_encoded_is_still_read(shortcut, tmp_path):
    """If the app ever handed the script the plain text, a stray quote or backslash must not lose the link."""
    plain = 'say "hi" \\ https://example.invalid/MU-plain'
    result, = run_scripts(shortcut, [share(plain, encode=lambda text: text)], tmp_path)
    assert result["error"] is None and result["dialogs"] == [] and result["set"] == {"link": "https://example.invalid/MU-plain"}


# ---- the privacy check: the inbox must say "private" right now, before every share (finding 1) ------------------------

PRIVACY_MESSAGE_CASES = [
    # (what GitHub or the network answered, the one dialog)
    ("private: false", answer(body='{"private": false}'), PUBLIC_INBOX),
    ("private: false among much else", answer(body='{"id": 1, "name": "MU-inbox", "private": false, "visibility": "public"}'), PUBLIC_INBOX),
    ("401", answer("httpError", 401, '{"message":"Bad credentials"}'), KEY_REFUSED),
    ("404", answer("httpError", 404, '{"message":"Not Found"}'), NO_INBOX),
    ("403 not a limit", answer("httpError", 403, '{"message":"Resource not accessible by personal access token"}'), NO_INBOX),
    ("403 rate limit in the body", answer("httpError", 403, '{"message":"API rate limit exceeded for user ID 1."}'), NO_ANSWER),
    ("403 rate limit in the headers (list, any case)", answer("httpError", 403, "", {"X-RateLimit-Remaining": ["0"]}), NO_ANSWER),
    ("403 retry-after", answer("httpError", 403, "", {"retry-after": ["60"]}), NO_ANSWER),
    ("429", answer("httpError", 429, ""), NO_ANSWER),
    ("500", answer("httpError", 500, ""), NO_ANSWER),
    ("503", answer("httpError", 503, "<html></html>"), NO_ANSWER),
    ("a redirect (counted a success by the app)", answer("success", 301, ""), NO_ANSWER),
    ("a 204", answer("success", 204, ""), NO_ANSWER),
    ("200 with no privacy field", answer(body='{"name": "MU-inbox"}'), NO_ANSWER),
    ("200 with privacy as a word", answer(body='{"private": "true"}'), NO_ANSWER),
    ("200 with privacy null", answer(body='{"private": null}'), NO_ANSWER),
    ("200 with an empty body", answer(body=""), NO_ANSWER),
    ("200 with a body that is not JSON", answer(body="<html>captive portal</html>"), NO_ANSWER),
    ("200 with a list", answer(body="[true]"), NO_ANSWER),
    ("200 with null", answer(body="null"), NO_ANSWER),
    ("name not resolved", answer("networkError", network_error='Unable to resolve host "api.github.com": No address associated with hostname'), NO_CONNECTION),
    ("network unreachable", answer("networkError", network_error="connect failed: ENETUNREACH (Network is unreachable)"), NO_CONNECTION),
    ("timeout", answer("networkError", network_error="timeout"), NO_ANSWER),
    ("no message", answer("networkError", network_error=None), NO_ANSWER),
]


@needs_node
def test_nothing_is_sent_unless_the_inbox_is_private_and_each_other_answer_has_its_words(shortcut, tmp_path):
    cases = [share("see https://example.invalid/MU-clip", http=http) for _, http, _ in PRIVACY_MESSAGE_CASES]
    results = run_scripts(shortcut, cases, tmp_path)
    assert len(results) == len(PRIVACY_MESSAGE_CASES) >= 20
    assert {message for _, _, message in PRIVACY_MESSAGE_CASES} == set(ALL_MESSAGES) - {NO_LINK}
    for (name, _, message), result in zip(PRIVACY_MESSAGE_CASES, results):
        assert result["error"] is None, name
        assert result["dialogs"] == [message] and result["titles"] == [TITLE], name
        assert result["aborted"] is True, name
        assert result["set"] == {} and result["events"] == ["http"], name  # nothing was prepared for sending
        assert len(result["http"]) == 1, name


@needs_node
def test_a_private_answer_lets_the_share_go_and_a_later_public_one_stops_it(shortcut, tmp_path):
    """A repository that changes visibility after setup: the same share, once private and once public."""
    private, public = run_scripts(shortcut, [share("https://example.invalid/MU-clip", http=answer(body='{"private": true}')),
                                             share("https://example.invalid/MU-clip", http=answer(body='{"private": false}'))],
                                  tmp_path)
    assert private["dialogs"] == [] and private["aborted"] is False and private["set"] == {"link": "https://example.invalid/MU-clip"}
    assert public["dialogs"] == [PUBLIC_INBOX] and public["aborted"] is True and public["set"] == {}


@needs_node
def test_the_privacy_check_is_a_get_to_the_inbox_with_the_key_and_follows_no_redirect(shortcut, tmp_path):
    result, = run_scripts(shortcut, [share("https://example.invalid/MU-clip")], tmp_path)
    call, = result["http"]
    assert call["url"] == f"https://api.github.com/repos/{TEST_INBOX}"
    assert call["options"] == {
        "method": "GET", "followRedirects": False,
        "headers": {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {TEST_KEY}",
                    "X-GitHub-Api-Version": "2022-11-28"}}


@needs_node
def test_the_key_is_never_in_a_dialog_even_when_github_echoes_it(shortcut, tmp_path):
    echoing = f'{{"message": "Bad credentials {TEST_KEY}", "private": false, "token": "{TEST_KEY}"}}'
    cases = [share("https://example.invalid/MU-clip", http=answer(status, code, echoing, network_error=f"failed {TEST_KEY}"))
             for status, code in (("success", 200), ("httpError", 401), ("httpError", 404), ("httpError", 500))]
    cases.append(share("https://example.invalid/MU-clip", http=answer("networkError", network_error=f"failed for {TEST_KEY}")))
    cases.append(share("no link here"))
    results = run_scripts(shortcut, cases, tmp_path)
    shown = [dialog for result in results for dialog in result["dialogs"] + result["titles"] if dialog]
    assert len(shown) >= 10 and all(TEST_KEY not in text for text in shown)
    assert all(TEST_KEY not in json.dumps(result["set"]) for result in results)


@needs_node
def test_the_privacy_check_fires_when_the_script_is_wrong(shortcut, tmp_path):
    """The branch tests are not blind: a script with the whole privacy decision left out (both the public branch and the
    "must say private: true" guard) lets a public inbox, and one that says nothing about privacy, go on to prepare the share."""
    public_branch = 'if (repository && repository["private"] === false) {\n  stop(PUBLIC_INBOX);\n}\n'
    must_be_private = 'if (!repository || repository["private"] !== true) {\n  stop(NO_ANSWER);\n}\n'
    broken = dict(shortcut)
    broken["codeOnPrepare"] = shortcut["codeOnPrepare"]
    for decision in (public_branch, must_be_private):
        assert broken["codeOnPrepare"].count(decision) == 1  # found, so the mutation really removes something
        broken["codeOnPrepare"] = broken["codeOnPrepare"].replace(decision, "")
    link = "https://example.invalid/MU-clip"
    cases = [share(link, http=answer(body=body)) for body in ('{"private": false}', '{"name": "MU-inbox"}')]
    for result in run_scripts(broken, cases, tmp_path):
        assert result["error"] is None and result["dialogs"] == [] and result["aborted"] is False
        assert result["set"] == {"link": link}  # it reached link preparation
    # (the same two cases on the real script stop, with the words the table above names)
    real = run_scripts(shortcut, cases, tmp_path)
    assert [r["dialogs"] for r in real] == [[PUBLIC_INBOX], [NO_ANSWER]] and all(r["aborted"] for r in real)


@needs_node
def test_only_a_201_is_a_success(shortcut, tmp_path):
    codes = [200, 201, 202, 204, 301, 302, 307, 308]
    cases = [{"script": "codeOnSuccess", "response": {"statusCode": code}} for code in codes]
    results = run_scripts(shortcut, cases, tmp_path)
    assert [(c, r["treatAsFailure"]) for c, r in zip(codes, results)] == [(c, c != 201) for c in codes]
    assert all(r["error"] is None and r["dialogs"] == [] for r in results)


def failure(status=None, body="", headers=None, network_error=None, **extra) -> dict:
    case = {"script": "codeOnFailure", "networkError": network_error}
    case["response"] = None if status is None else {"statusCode": status, "body": body, "headers": headers or {}}
    case.update(extra)
    return case


# (what went wrong, the case, the one dialog). The error words of a network failure are the ones Android's HTTP
# client gives (``networkError`` is only that message; 4.10.0 has no call that names the kind of failure).
FAILURES = [
    ("401", failure(401, '{"message":"Bad credentials"}'), KEY_REFUSED),
    ("404", failure(404, '{"message":"Not Found"}'), NO_INBOX),
    ("403 not a limit", failure(403, '{"message":"Resource not accessible by personal access token"}'), NO_INBOX),
    ("403 forbidden, no body", failure(403), NO_INBOX),
    ("403 primary rate limit", failure(403, '{"message":"API rate limit exceeded for user ID 1."}',
                                      {"x-ratelimit-remaining": "0"}), NO_ANSWER),
    ("403 rate limit by header only", failure(403, "", {"x-ratelimit-remaining": "0"}), NO_ANSWER),
    ("403 secondary limit", failure(403, '{"message":"You have exceeded a secondary rate limit."}'), NO_ANSWER),
    ("403 retry-after", failure(403, "", {"retry-after": "60"}), NO_ANSWER),
    ("429", failure(429, ""), NO_ANSWER),
    ("500", failure(500), NO_ANSWER),
    ("502", failure(502, "<html>Bad Gateway</html>"), NO_ANSWER),
    ("503", failure(503), NO_ANSWER),
    ("504", failure(504), NO_ANSWER),
    ("422", failure(422, '{"message":"Validation Failed"}'), NO_ANSWER),
    ("410", failure(410), NO_ANSWER),
    ("a 200 the success script refused", failure(200), NO_ANSWER),
    ("a redirect the success script refused", failure(301), NO_ANSWER),
    ("name not resolved (airplane mode, no signal)", failure(network_error='Unable to resolve host "api.github.com": No address associated with hostname'), NO_CONNECTION),
    ("network unreachable", failure(network_error="failed to connect to api.github.com/2001:db8::1 (port 443) after 20000ms: connect failed: ENETUNREACH (Network is unreachable)"), NO_CONNECTION),
    ("no route", failure(network_error="No route to host"), NO_CONNECTION),
    ("timeout", failure(network_error="timeout"), NO_ANSWER),
    ("read timeout", failure(network_error="Read timed out"), NO_ANSWER),
    ("connection reset", failure(network_error="Connection reset"), NO_ANSWER),
    ("certificate trouble", failure(network_error="Trust anchor for certification path not found."), NO_ANSWER),
    ("no message at all", failure(network_error=None), NO_ANSWER),
    ("response and error both left undefined", {"script": "codeOnFailure"}, NO_ANSWER),
    ("the response undefined, an offline error", {"script": "codeOnFailure", "networkError": 'Unable to resolve host "api.github.com"'}, NO_CONNECTION),
]


@needs_node
def test_every_failure_is_one_dialog_with_its_own_words(shortcut, tmp_path):
    results = run_scripts(shortcut, [case for _, case, _ in FAILURES], tmp_path)
    assert len(results) == len(FAILURES) >= 25
    shown = {message for _, _, message in FAILURES}
    assert shown == set(SHARED_WORDS), "every message of the failure script is reached"
    for (name, _, message), result in zip(FAILURES, results):
        assert result["error"] is None, name
        assert result["dialogs"] == [message], name
        assert result["titles"] == [TITLE], name
        assert result["aborted"] is False and result["treatAsFailure"] is False and result["set"] == {}, name


@needs_node
def test_script_check_fires_on_a_wrong_word(shortcut, tmp_path):
    """The run above is not blind: the same cases against a script with one word changed are reported as different."""
    broken = dict(shortcut)
    broken["codeOnFailure"] = shortcut["codeOnFailure"].replace(KEY_REFUSED, KEY_REFUSED + "!")
    results = run_scripts(broken, [failure(401)], tmp_path)
    assert results[0]["dialogs"] == [KEY_REFUSED + "!"] != [KEY_REFUSED]


def test_scripts_do_not_swallow_the_abort(shortcut):
    """``abort()`` throws a string in the app; a try block around it would keep the script running and send a share
    that has no link. The only try blocks in the scripts are the ones that read plain values."""
    blocks = [block for script in _scripts(shortcut).values()
              for block in re.findall(r"try\s*\{(.*?)\}\s*catch", script, flags=re.DOTALL)]
    assert blocks, "the scripts do have try blocks to look at"
    for block in blocks:
        assert "abort" not in block and "showDialog" not in block
