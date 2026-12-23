"""The guides stay honest: every test name written in the docs is a real test, every setting name is one the tool reads, and
every relative link and #anchor between the docs resolves (the phone page's guide buttons included). Each check counts what
it found and fails on zero, and a made-up name or a wrong anchor is shown to be caught."""

import re
from pathlib import Path

import pytest

from transcript_shelf import phone_screen
from transcript_shelf.settings import NAMES

ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
DOCS = [ROOT / "README.md", ROOT / "CHANGELOG.md", *sorted((ROOT / "docs").glob("*.md"))]
TEST_NAME = re.compile(r"`(test_[A-Za-z0-9_]+)`")
SETTING_LIKE = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b")
LINK = re.compile(r"\]\(([^)\s]+)\)")
FENCE = re.compile(r"^\s*(```|~~~)")
# Names the docs may write that are not settings: the maintainer's private marker list, read only by scripts/check.py's
# private check and tests/test_public_repo.py.
# Not settings of the tool: the check script's marker list, and the site workflow's repository variables and secret (TESTING.md).
OTHER_ENVIRONMENT_NAMES: set[str] = {"TRANSCRIPT_SHELF_PRIVATE_MARKERS", "SITE_DEPLOY", "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"}


def real_test_names() -> set[str]:
    names: set[str] = set()
    for path in TESTS.glob("test_*.py"):
        names.update(re.findall(r"^\s*(?:async )?def (test_\w+)\(", path.read_text(encoding="utf-8"), re.MULTILINE))
    return names


def written_test_names(text: str) -> list[str]:
    return TEST_NAME.findall(text)


def setting_names_in(text: str) -> list[str]:
    return SETTING_LIKE.findall(re.sub(r"```.*?```", "", text, flags=re.DOTALL))


def slug(heading: str) -> str:
    """GitHub's anchor for a heading: lower case, punctuation dropped, spaces to hyphens."""
    text = re.sub(r"[^a-z0-9 _-]", "", heading.strip().lower().replace("`", ""))
    return text.replace(" ", "-")


def anchors_of(text: str) -> set[str]:
    found, fenced = set(), False
    for line in text.splitlines():
        if FENCE.match(line):
            fenced = not fenced
        elif not fenced and (heading := re.match(r"#{1,6} +(.+?)\s*#*$", line)):
            found.add(slug(heading.group(1)))
    return found


def broken_links(source: Path, text: str) -> tuple[int, list[str]]:
    """How many relative links ``text`` holds, and which of them do not resolve (a file, a folder, or a heading)."""
    count, broken = 0, []
    for target in LINK.findall(text):
        if re.match(r"[a-z][a-z0-9+.-]*:", target, re.IGNORECASE):
            continue  # an outside address
        count += 1
        path, _, anchor = target.partition("#")
        file = (source.parent / path) if path else source
        if not file.exists():
            broken.append(target)
        elif anchor and (not file.is_file() or anchor not in anchors_of(file.read_text(encoding="utf-8"))):
            broken.append(target)
    return count, broken


# ---- the checks themselves, shown to fire --------------------------------------------------------------------------------

def test_a_made_up_test_name_is_caught_and_a_real_one_is_not():
    real = real_test_names()
    assert real, "the scan found no tests at all"
    assert "test_made_up_name_that_does_not_exist" not in real
    assert "test_a_made_up_test_name_is_caught_and_a_real_one_is_not" in real
    assert written_test_names("see `test_made_up_name_that_does_not_exist` and `test_x`") == [
        "test_made_up_name_that_does_not_exist", "test_x"]


def test_the_real_checks_fail_when_they_find_nothing():
    """Each of the three checks the docs tests run is run here on an empty input (and on text with none of what it looks
    for): it must raise, not pass."""
    real = real_test_names()
    for empty in ({}, {"A.md": ""}, {"A.md": "no names, settings or links here"}):
        with pytest.raises(AssertionError, match="no test names"):
            unknown_test_names(empty, real)
        with pytest.raises(AssertionError, match="no setting names"):
            unknown_setting_names(empty)
        with pytest.raises(AssertionError, match="too few links"):
            broken_links_in({ROOT / "README.md": text for text in empty.values()}, minimum=1)
    assert unknown_test_names({"A.md": "`test_made_up_name_that_does_not_exist`"}, real) == {
        "test_made_up_name_that_does_not_exist": "A.md"}
    assert unknown_setting_names({"A.md": "`TRANSCRIPT_PATH`"}) == ["TRANSCRIPT_PATH"]


def test_a_misspelt_setting_and_a_wrong_anchor_are_caught(tmp_path):
    assert [n for n in setting_names_in("`TRANSCRIPT_PATH` and `TRANSCRIPTS_PATH`") if n not in NAMES] == ["TRANSCRIPT_PATH"]
    page = tmp_path / "a.md"
    page.write_text("# Real heading\n\n```\n# not a heading\n```\n", encoding="utf-8")
    count, broken = broken_links(page, "[x](#real-heading) [y](#nope) [z](missing.md) [w](https://example.invalid/)")
    assert (count, broken) == (3, ["#nope", "missing.md"])
    assert slug("Making the phone key") == "making-the-phone-key" and "not-a-heading" not in anchors_of(page.read_text("utf-8"))


# ---- the docs ---------------------------------------------------------------------------------------------------------

def read_docs() -> dict[str, str]:
    return {path.name: path.read_text(encoding="utf-8") for path in DOCS}


def unknown_test_names(docs: dict[str, str], real: set[str]) -> dict[str, str]:
    """The test names the docs write that no test file defines (name to the doc that holds it). Fails on finding none."""
    written: dict[str, str] = {}
    for name, text in docs.items():
        for test in written_test_names(text):
            written.setdefault(test, name)
    assert written, "no test names found in the docs"
    return {test: name for test, name in written.items() if test not in real}


def unknown_setting_names(docs: dict[str, str]) -> list[str]:
    """The setting-like names the docs write that the tool does not read. Fails on finding none."""
    found = {name for text in docs.values() for name in setting_names_in(text)}
    assert found, "no setting names found in the docs"
    return sorted(found - set(NAMES) - OTHER_ENVIRONMENT_NAMES)


def broken_links_in(docs: dict[Path, str], minimum: int) -> dict[str, list[str]]:
    """The relative links and anchors that do not resolve (document to its bad links). Fails on finding too few links."""
    total, broken = 0, {}
    for path, text in docs.items():
        count, bad = broken_links(path, text)
        total += count
        if bad:
            broken[path.name] = bad
    assert total >= minimum, "too few links found in the docs"
    return broken


def test_every_test_name_in_the_guides_is_a_test_that_exists():
    docs = read_docs()
    assert len(written_test_names(docs["TESTING.md"])) > 20  # the table is there
    assert unknown_test_names(docs, real_test_names()) == {}


def test_every_setting_name_in_the_guides_is_one_the_tool_reads():
    assert unknown_setting_names(read_docs()) == []


PIP_INSTALL = re.compile(r"pip install ([^`]*)")


def hashed_installs(docs: dict[str, str]) -> list[tuple[str, str]]:
    """Every ``pip install ... -r <file>`` the guides give (doc, the command's words), with line breaks made into spaces so a
    command wrapped over two lines is read whole. Fails on finding none."""
    found = [(name, match.group(1)) for name, text in docs.items()
             for match in PIP_INSTALL.finditer(" ".join(text.split())) if " -r " in f" {match.group(1)}"]
    assert found, "no pip install commands found in the docs"
    return found


def installs_without_the_binary_only_flag(docs: dict[str, str]) -> list[str]:
    return [f"{name}: pip install {words}" for name, words in hashed_installs(docs)
            if "--only-binary=:all:" not in words or "--require-hashes" not in words]


def test_every_pinned_install_the_guides_give_is_hashed_and_binary_only():
    """The Global Constraints: every pinned file is installed with ``--require-hashes --only-binary=:all:`` (a source build
    would run a package's own code on the person's machine). Reviewer 2's finding 5: TESTING.md's command had dropped it."""
    docs = read_docs()
    assert len(hashed_installs(docs)) >= 3 and {name for name, _ in hashed_installs(docs)} >= {"README.md", "SETUP.md", "TESTING.md"}
    assert installs_without_the_binary_only_flag(docs) == []


def test_the_install_check_fails_when_it_finds_no_install_command():
    with pytest.raises(AssertionError, match="no pip install commands"):
        hashed_installs({"X.md": "Nothing here installs anything. `pip install -e . --no-deps` has no -r file."})


def test_a_pinned_install_without_the_flag_is_caught():
    assert installs_without_the_binary_only_flag({"X.md": "`pip install --require-hashes -r requirements-dev.txt`"}) == [
        "X.md: pip install --require-hashes -r requirements-dev.txt"]
    assert installs_without_the_binary_only_flag({"X.md": "`pip install\n--require-hashes --only-binary=:all: -r a.txt`"}) == []


def test_the_guides_say_the_installer_also_refuses_while_a_run_is_working():
    """End-of-plan review, F2: a running ``tshelf run`` holds the app's mutex like the window, so the installer refuses
    underneath it too. SETUP.md and UPKEEP.md each say so where they say the installer refuses, and say a quick ``add``
    does not hold it."""
    for name in ("SETUP.md", "UPKEEP.md"):
        text = " ".join((ROOT / "docs" / name).read_text(encoding="utf-8").split())
        sentences = [s for s in re.split(r"(?<=\.)\s", text) if "installer refuses" in s]
        assert sentences, name
        assert any("tshelf run" in s for s in sentences), (name, sentences)
        assert any("tshelf add" in s for s in sentences), (name, sentences)


def test_setup_describes_the_kept_captions_as_the_code_does():
    """Review finding F4 (worker.py's ``_keep_captions``): the short lines are made when the note is filed; when they fail their
    check, the engine's long captions (about 30 seconds each) are kept instead, saved under their own label. The guide must
    not say the button makes the short lines from the captions."""
    text = " ".join((ROOT / "docs" / "SETUP.md").read_text(encoding="utf-8").split())
    section = text.partition("## Where subtitles live")[2].partition(" ## ")[0]  # (the next heading, once lines are joined)
    assert section, "the section was not found"
    assert "makes short lines" not in section
    for needed in ("short lines", "when the note is filed", "fail", "long captions", "about 30 seconds", "Save long captions"):
        assert needed in section, needed


def test_every_relative_link_and_anchor_between_the_docs_resolves():
    assert broken_links_in({path: path.read_text(encoding="utf-8") for path in DOCS}, minimum=11) == {}


# ---- the guides a stranger reads from the download page (plan 3 Task 6) --------------------------------------------------

GUIDES = [ROOT / "README.md", ROOT / "docs" / "SETUP.md", ROOT / "docs" / "PHONE.md", ROOT / "docs" / "UPKEEP.md"]
PAGE = "https://transcript-shelf.arielmaningas.com/"
REPOSITORY = "https://github.com/sumguywhowantstobuild/transcript-shelf"
# A real person's folder: a drive's Users folder or a home folder followed by an actual name (a <placeholder> or an
# environment variable such as %LOCALAPPDATA% is not one), or a path into a maintainer's own projects or notes.
PRIVATE_PATH = re.compile(r"(?i)(?:[a-z]:[\\/]+users[\\/]+(?!<|%)[^\\/\s`]+|/home/(?!<)[^/\s`]+|~[\\/]projects\b|"
                          r"[\\/]projects[\\/]notes\b|\.claude[\\/])")
OUTSIDE_ADDRESS = re.compile(r"https?://[^\s)`\"'\]]+")  # a <placeholder> stays inside the address it belongs to


def private_paths_in(texts: dict[str, str]) -> dict[str, list[str]]:
    """The private-looking paths each guide writes. Fails when it is given no text at all."""
    assert any(text.strip() for text in texts.values()), "no guide text to read"
    return {name: found for name, text in texts.items() if (found := PRIVATE_PATH.findall(text))}


def outside_addresses_in(texts: dict[str, str]) -> tuple[int, dict[str, list[str]]]:
    """How many web addresses the guides write, and those that are neither the download page nor the repository (an
    address holding a <placeholder> is an example, not a link). Fails on finding none."""
    total, other = 0, {}
    for name, text in texts.items():
        for address in OUTSIDE_ADDRESS.findall(text):
            address = address.rstrip(".,;:")  # the end of a sentence is not part of the address
            total += 1
            if "<" in address or address.startswith(PAGE) or address == REPOSITORY or address.startswith(REPOSITORY + "/"):
                continue
            other.setdefault(name, []).append(address)
    assert total, "no web addresses found in the guides"
    return total, other


def test_the_guide_checks_fire_on_a_private_path_and_an_outside_address():
    assert private_paths_in({"A.md": r"Open C:\Users\Sam\Transcripts"}) == {"A.md": [r"C:\Users\Sam"]}
    assert private_paths_in({"A.md": "see ~/projects/notes and /home/sam/x"}) == {"A.md": ["~/projects", "/home/sam"]}
    assert private_paths_in({"A.md": r"%LOCALAPPDATA%\transcript-shelf and C:\Users\<you>\Transcripts"}) == {}
    with pytest.raises(AssertionError, match="no guide text"):
        private_paths_in({"A.md": "  "})
    total, other = outside_addresses_in({"A.md": f"[page]({PAGE}download/) {REPOSITORY}/releases https://example.com/x "
                                                 "`https://github.com/<owner>/<name>` https://github.com/someone/else"})
    assert total == 5 and other == {"A.md": ["https://example.com/x", "https://github.com/someone/else"]}
    with pytest.raises(AssertionError, match="no web addresses"):
        outside_addresses_in({"A.md": "nothing to open here"})


def test_guides_name_no_private_path():
    assert private_paths_in({path.name: path.read_text(encoding="utf-8") for path in GUIDES}) == {}


def test_guides_link_only_the_page_and_the_repository():
    total, other = outside_addresses_in({path.name: path.read_text(encoding="utf-8") for path in GUIDES})
    assert other == {}
    texts = {path.name: path.read_text(encoding="utf-8") for path in GUIDES}
    for name in ("README.md", "SETUP.md"):
        assert PAGE in texts[name], f"{name} does not point a reader at the download page"


# The optional backup sends the notes to the person's own GitHub, so no guide may promise that nothing leaves the laptop
# without that qualifier (the same ban test_public_repo.py puts on SECURITY.md).
ABSOLUTE_PRIVACY = re.compile(r"(?i)sent\s+anywhere|leaves?\s+your\s+laptop")
BACKUP_QUALIFIER = "unless you choose to back up your notes to your own GitHub"


def absolute_privacy_in(texts: dict[str, str]) -> dict[str, list[str]]:
    """The absolute 'sent anywhere / leaves your laptop' promises each guide makes. Fails when it is given no text."""
    assert any(text.strip() for text in texts.values()), "no guide text to read"
    return {name: found for name, text in texts.items() if (found := ABSOLUTE_PRIVACY.findall(" ".join(text.split())))}


def test_the_privacy_ban_fires_on_an_absolute_promise_and_not_on_the_qualified_one():
    assert absolute_privacy_in({"A.md": "nothing you transcribe leaves your laptop"}) == {"A.md": ["leaves your laptop"]}
    assert absolute_privacy_in({"A.md": "nothing you transcribe is\nsent anywhere."}) == {"A.md": ["sent anywhere"]}
    assert absolute_privacy_in({"A.md": f"nothing leaves the laptop {BACKUP_QUALIFIER}."}) == {}
    with pytest.raises(AssertionError, match="no guide text"):
        absolute_privacy_in({"A.md": " "})


def test_guides_make_no_absolute_privacy_promise_and_the_first_two_carry_the_backup_qualifier():
    texts = {path.name: path.read_text(encoding="utf-8") for path in GUIDES}
    assert absolute_privacy_in(texts) == {}
    for name in ("README.md", "SETUP.md"):
        assert BACKUP_QUALIFIER in " ".join(texts[name].split()), f"{name} does not qualify what stays on the laptop"


def test_the_setup_guide_tells_the_two_windows_blocks_apart_and_allows_only_this_file():
    """Ariel, 2026-12-05: say how to let this one app through Windows Security without its warning. Only per-file ways are
    given (Run anyway, Unblock in the file's Properties, Allow on device in Protection history, each after the fingerprint
    matches); the guide never tells a reader to switch SmartScreen off or to add an exclusion, and says Smart App Control
    has no per-app allow."""
    text = " ".join((ROOT / "docs" / "SETUP.md").read_text(encoding="utf-8").split())
    for needed in ("Windows protected your PC", "More info", "Run anyway", "Unblock", "Protection history",
                   "Allow on device", "Smart App Control", "no way past", "signed release", "Windows 11, 64-bit",
                   "Windows 10", "untested"):
        assert needed in text, needed
    assert lowering_advice(text) == []


# Advice that lowers protection for everything: SmartScreen or Smart App Control switched off, or a scan exclusion. The one
# sentence that says the guide never asks for these is taken out first.
LOWERING = re.compile(r"(?i)\b(?:switch|turn|disabl|deactivat)\w*\s+(?:\w+\s+){0,3}?(?:off\s+)?(?:smartscreen|reputation|"
                      r"smart app control)|(?:smartscreen|reputation-based protection|smart app control)\w*\s+off\b|"
                      r"\bexclu(?:de|sion)")
NEVER_ASKS = re.compile(r"This guide never asks you to [^.]*\.")


def lowering_advice(text: str) -> list[str]:
    """The phrases in ``text`` that advise lowering Windows' protection beyond one file, the disclaimer sentence and the
    one line that names Smart App Control's off switch only to say the guide does not ask for it left out."""
    flat = NEVER_ASKS.sub("", " ".join(text.split()))
    flat = flat.replace("Turning Smart App Control off would switch it off for every app, so this guide does not ask you to",
                        "")
    return LOWERING.findall(flat)


def test_the_lowering_check_catches_advice_to_switch_protection_off():
    for wrong in ("Turn SmartScreen off first.", "switch off SmartScreen", "Disable Reputation-based protection.",
                  "Add a Defender exclusion for the folder.", "Exclude the Downloads folder from scans.",
                  "turn Smart App Control off", "Set Reputation-based protection off."):
        assert lowering_advice(wrong), wrong
    assert lowering_advice("This guide never asks you to switch off SmartScreen or to exclude a folder from scans.") == []
    assert lowering_advice("Choose More info, then Run anyway.") == []


def test_the_phone_pages_guide_buttons_land_on_sections_that_exist():
    """The page opens ``GUIDE_ADDRESS#<section>`` for four sections; each must be a heading in the file the address names."""
    name = phone_screen.GUIDE_ADDRESS.rsplit("/", 1)[1]
    guide = ROOT / "docs" / name
    assert guide.is_file() and name == "PHONE.md"
    anchors = anchors_of(guide.read_text(encoding="utf-8"))
    assert len(phone_screen.GUIDE_SECTIONS) == 6
    assert [s for s in phone_screen.GUIDE_SECTIONS if s not in anchors] == []


# ---- the phone guide a stranger follows --------------------------------------------------------------------------------

PHONE_GUIDE = ROOT / "docs" / "PHONE.md"
APP_NAME = re.compile(r"HTTP (?:Request )?Shortcuts")
MENU = "⋮"  # the three dots that open the phone app's menu
# The phone app's own labels, as HTTP Shortcuts 4.10.0 writes them (res/values/strings.xml at its tag v4.10.0, read on
# 2026-12-08; each key is the string's name there). The guide's steps are held to these, so no label comes from memory.
# The main menu (MainMenu.kt) holds Global Variables, Import / Export and Settings; the share switch is on the shortcut
# editor's Trigger & Execution Settings screen (ExecutionSettingsContent.kt); the lock closes again after 10 minutes
# (AppLockController.kt, AUTO_LOCK_TIMEOUT). Both stores list the app as "HTTP Request Shortcuts"; its app_name is
# "HTTP Shortcuts".
APP_LABELS = {
    "title_settings": "Settings",
    "settings_lock_app_title": "Lock App",
    "title_variables": "Global Variables",
    "label_allow_share_into": "Allow Receiving Value from Share Dialog",
    "action_edit": "Edit",
    "label_execution_settings": "Trigger & Execution Settings",
    "label_launcher_shortcut": "Show as app shortcut on launcher",
    "title_import_export": "Import / Export",
    "settings_import_from_file": "Import from File",
}


def section_of(text: str, heading: str) -> str:
    """The lines under ``## heading``, up to the next heading of that level. Fails when there is no such section."""
    lines = text.splitlines()
    assert f"## {heading}" in lines, f"no section {heading!r}"
    start = lines.index(f"## {heading}") + 1
    end = next((at for at in range(start, len(lines)) if lines[at].startswith("## ")), len(lines))
    return "\n".join(lines[start:end])


def numbered_steps(section: str) -> list[str]:
    """The numbered steps of a section, in order, each with its wrapped and indented lines joined into one. Fails when
    there are none, and when they are not numbered 1, 2, 3 and so on."""
    steps: list[tuple[int, str]] = []
    for line in section.splitlines():
        if match := re.match(r"(\d+)\. (.+)", line):
            steps.append((int(match.group(1)), match.group(2).strip()))
        elif steps and line.startswith("   ") and line.strip():
            steps[-1] = (steps[-1][0], f"{steps[-1][1]} {line.strip()}")
    assert steps, "no numbered steps found"
    assert [number for number, _ in steps] == list(range(1, len(steps) + 1)), "the steps are not numbered 1, 2, 3"
    return [words for _, words in steps]


def in_order(text: str, *pieces: str) -> bool:
    """Whether every piece is in ``text``, each after the one before it."""
    at = 0
    for piece in pieces:
        at = text.find(piece, at)
        if at < 0:
            return False
        at += len(piece)
    return True


def first_app_mention(text: str) -> tuple[str, str]:
    """The phone app's name as a guide first writes it, and the paragraph it stands in (its lines joined). Fails when the
    guide never names the app."""
    for paragraph in re.split(r"\n\s*\n", text):
        flat = " ".join(paragraph.split())  # a name wrapped over two lines is still the name
        if match := APP_NAME.search(flat):
            return match.group(0), flat
    raise AssertionError("the guide never names the phone app")


def check_the_making_steps(guide: str) -> None:
    """The inbox and the laptop key each have numbered steps of their own, in the order the phone page asks for them
    (THIS LAPTOP wants the inbox name and the laptop key before step 1's phone key), naming what GitHub and the phone page
    show, and the key's repository as the one just made."""
    assert in_order(guide, "\n## Making the inbox\n", "\n## Making the laptop key\n", "\n## Making the phone key\n"), (
        "the inbox, the laptop key and the phone key are not in the order the phone page asks for them")
    inbox = numbered_steps(section_of(guide, "Making the inbox"))
    assert len(inbox) >= 4, inbox
    assert in_order(" ".join(inbox), "**New repository**", "**Private**", "**Create repository**"), inbox
    laptop = numbered_steps(section_of(guide, "Making the laptop key"))
    assert len(laptop) >= 7, laptop
    assert in_order(" ".join(laptop), "**Settings**", "**Developer settings**", "**Fine-grained tokens**",
                    "**Generate new token**", "**Only select repositories**", "**Issues**", "**Read and write**",
                    "**Generate token**", "**Laptop key**", "**Check and save**"), laptop
    access = [step for step in laptop if "Only select repositories" in step]
    assert len(access) == 1, access
    assert "the repository you just made" in access[0] and "`<your-github-name>/transcript-shelf-inbox`" in access[0], access
    for name in ("Making the laptop key", "Making the phone key"):
        assert "pick the inbox" not in section_of(guide, name), name
    assert "the repository you just made" in " ".join(section_of(guide, "Making the phone key").split())


def check_the_first_mention(name: str, text: str) -> None:
    """A stranger searches the store for the name a guide gives first, so that name is the listing's."""
    first, around = first_app_mention(text)
    assert first == "HTTP Request Shortcuts", (name, first)
    assert "Google Play" in around, (name, around)
    if name == "PHONE.md":
        assert in_order(around, "HTTP Request Shortcuts", "once installed", "HTTP Shortcuts"), around


def check_the_lock_and_the_share_switch(guide: str) -> None:
    """The import steps say where the app's lock and the share switch are, in the app's own labels, and what each does."""
    steps = numbered_steps(section_of(guide, "Importing the shortcut"))
    lock = [step for step in steps if APP_LABELS["settings_lock_app_title"] in step]
    assert len(lock) == 1, lock
    assert in_order(lock[0], MENU, f"**{APP_LABELS['title_settings']}**", f"**{APP_LABELS['settings_lock_app_title']}**"), lock
    assert "password" in lock[0] and "10 minutes" in lock[0], lock
    share = [step for step in steps if APP_LABELS["label_launcher_shortcut"] in step]
    assert len(share) == 1, share
    assert in_order(share[0], MENU, f"**{APP_LABELS['title_variables']}**", "`shared_text`",
                    f'"{APP_LABELS["label_allow_share_into"]}"'), share
    assert in_order(share[0], f"**{APP_LABELS['action_edit']}**", f"**{APP_LABELS['label_execution_settings']}**",
                    f'"{APP_LABELS["label_launcher_shortcut"]}"'), share
    assert "Share menu" in share[0], share
    bring_in = [step for step in steps if APP_LABELS["settings_import_from_file"] in step]
    assert len(bring_in) == 1 and in_order(bring_in[0], MENU, f"**{APP_LABELS['title_import_export']}**",
                                           f"**{APP_LABELS['settings_import_from_file']}**"), bring_in
    whole = " ".join(section_of(guide, "Importing the shortcut").split())
    assert re.search(r"HTTP Shortcuts 4\.10\.0[^.]*20\d\d-[01]\d-[0-3]\d", whole), "the labels' version and date are not named"
    assert APP_LABELS["label_execution_settings"] in section_of(guide, "Detours")


def check_get_the_shortcut(guide: str) -> None:
    """The button opens the guide's import section (``phone_screen._get_shortcut`` once the repository is public), so the
    guide no longer says it shows the file in a folder window."""
    first = numbered_steps(section_of(guide, "Importing the shortcut"))[0]
    assert "**Get the shortcut**" in first and "opens this section" in first, first
    assert "folder window" not in guide


# The guide's shape before these checks: prose where the steps should be, the phone key first, the app's installed name
# first, and neither place named. Each check must refuse it.
GUIDE_BEFORE = """# The phone route

## Making the inbox

On GitHub, make a new repository. Make it **private**, and leave it empty.

## Making the phone key

- Repository access: **Only select repositories**, and pick the inbox, only.

## Making the laptop key

Make it the same way. The phone key lives only in HTTP Shortcuts.

## Importing the shortcut

1. **Get the file.** **Get the shortcut** shows the file in a folder window.
2. **Turn on the app's lock** in HTTP Shortcuts' own settings.
3. On the shortcut, "Show as app shortcut on launcher" must be ticked.

## Detours

- Tick "Show as app shortcut on launcher" on the shortcut.
"""


def test_the_phone_guide_checks_fire_on_a_guide_without_the_steps():
    for check in (check_the_making_steps, check_the_lock_and_the_share_switch, check_get_the_shortcut):
        with pytest.raises(AssertionError):
            check(GUIDE_BEFORE)
    with pytest.raises(AssertionError, match="HTTP Shortcuts"):
        check_the_first_mention("PHONE.md", GUIDE_BEFORE)
    with pytest.raises(AssertionError, match="never names"):
        first_app_mention("A guide about something else.")
    with pytest.raises(AssertionError, match="no numbered steps"):
        numbered_steps("Prose only.\n\n- a bullet\n")
    with pytest.raises(AssertionError, match="not numbered"):
        numbered_steps("1. first\n3. third\n")
    with pytest.raises(AssertionError, match="no section"):
        section_of(GUIDE_BEFORE, "Renewing keys")
    assert numbered_steps("1. first\n   and more\n\n2. second\n\nAfter the list.\n") == ["first and more", "second"]
    assert in_order("a then b then c", "a", "b", "c") and not in_order("b then a", "a", "b")
    assert first_app_mention("x\n\nGet HTTP Request\nShortcuts on Google Play.")[0] == "HTTP Request Shortcuts"


def test_the_phone_guide_numbers_the_steps_to_make_the_inbox_and_the_laptop_key():
    check_the_making_steps(PHONE_GUIDE.read_text(encoding="utf-8"))


def test_the_phone_guide_names_the_play_store_listing_at_first_mention():
    """ "HTTP Request Shortcuts" on Google Play (and on F-Droid), "HTTP Shortcuts" once installed: every guide that names
    the app gives the listing's name first, and the phone guide says which is which."""
    named = 0
    for path in GUIDES:
        if path.name == "UPKEEP.md":
            continue  # it names the app only where it is uninstalled from the phone, which shows the installed name
        text = path.read_text(encoding="utf-8")
        if APP_NAME.search(text):
            named += 1
            check_the_first_mention(path.name, text)
    assert named == 3, "the README, the setup guide and the phone guide each name the phone app"
    install = " ".join(section_of(PHONE_GUIDE.read_text(encoding="utf-8"), "Installing HTTP Shortcuts").split())
    assert in_order(install, "Google Play", "F-Droid", "HTTP Request Shortcuts") and "4.10.0" in install, install


def test_the_phone_guide_says_where_the_lock_and_the_share_switch_are():
    check_the_lock_and_the_share_switch(PHONE_GUIDE.read_text(encoding="utf-8"))


def test_get_the_shortcut_is_described_as_opening_the_guide():
    assert phone_screen.REPO_IS_PUBLIC is True  # were it False, the button would show the file's folder and the guide must say so
    check_get_the_shortcut(PHONE_GUIDE.read_text(encoding="utf-8"))


# ---- the 0.2.0 release documents --------------------------------------------------------------------------------------

def changelog_section(version: str) -> str:
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    start = text.index(f"\n## [{version}]")
    following = re.search(r"\n## \[", text[start + 1:])
    return text[start:start + 1 + following.start()] if following else text[start:]


def test_the_changelog_holds_no_template_placeholder():
    """The changelog is published with the repository: no template stub such as a ``<YYYY-MM-DD>`` date or an HTML comment
    left from the project kit. The check is shown to fire on the kit's own stub."""
    def placeholders(text: str) -> list[str]:
        return re.findall(r"<YYYY-MM-DD>|<!--|\[Unreleased\]: <", text)

    assert placeholders("## [0.1.0] - <YYYY-MM-DD>\n<!-- the first release -->") != []
    assert placeholders((ROOT / "CHANGELOG.md").read_text(encoding="utf-8")) == []


def test_the_0_2_0_entry_stays_unreleased_and_says_what_is_unsigned():
    """``[0.2.0]`` stays "Unreleased" until the release is promoted, when its date is written in the same place (so either
    is accepted, and nothing else), and says plainly that the installer is not signed and that Windows warns about it,
    with the per-file ways past in SETUP. It names this release's public pieces: the new name, the MIT licence, the
    security policy, the download page, the build record and the download link in Settings."""
    section = changelog_section("0.2.0")
    flat = re.sub(r"\s+", " ", section)
    heading = re.compile(r"\n## \[0\.2\.0\] - (?:Unreleased|20\d\d-[01]\d-[0-3]\d)\n")
    assert heading.match(section)
    assert heading.match("\n## [0.2.0] - 2026-12-20\n") and not heading.match("\n## [0.2.0] - soon\n")
    assert "not signed" in flat and "Windows" in flat and "SmartScreen" in flat
    assert "docs/SETUP.md#what-windows-shows" in flat
    for piece in ("new name", "MIT", "SECURITY.md", "transcript-shelf.arielmaningas.com", "build record",
                  "Open the download page"):
        assert piece in flat, piece


def test_the_prd_names_this_release_and_what_comes_later():
    """The PRD's releases: the public preview is an unsigned installer from GitHub's releases and the download page, and the
    section names the first one (0.2.0); a signed installer and a winget listing come later, and the page claims neither until
    they are true. (Which release is this one, and that it stays a pre-release, is ``test_the_prd_names_0_3_3_as_this_release_and_a_pre_release``.)"""
    text = (ROOT / "docs" / "PRD.md").read_text(encoding="utf-8")
    start = text.index("\n## Releases\n")
    following = re.search(r"\n## ", text[start + 1:])
    section = re.sub(r"\s+", " ", text[start:start + 1 + following.start()] if following else text[start:])
    now, _, later = section.partition("Later")
    assert later, "the section names what comes later"
    bullets = [bullet for bullet in now.split(" - **") if "public preview" in bullet]
    assert "0.2.0" in now and len(bullets) == 1, bullets  # one bullet is the public preview (not two bullets sharing the words)
    assert "unsigned" in bullets[0] and "download page" in bullets[0] and "GitHub" in bullets[0]
    assert "signed" in later and "SignPath" in later and "winget" in later


# ---- the 0.3.0 release documents --------------------------------------------------------------------------------------

def test_the_newest_changelog_entry_is_the_apps_version_and_says_x_articles_are_saved():
    """The changelog's first entry is the version ``_version.py`` holds (0.3.3), above 0.3.2, 0.3.1, 0.3.0, 0.2.0 and 0.1.0,
    and stays "Unreleased" until the release is promoted, when its date is written in the same place. It says in plain words
    that an X Article is saved in full, what is left out, which address can't be read, and how to save one that failed
    before. The buttons it names are the app's own."""
    from transcript_shelf import _version

    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    headings = re.findall(r"^## \[([^\]]+)\]", text, re.MULTILINE)
    assert headings[:6] == ["0.3.3", "0.3.2", "0.3.1", "0.3.0", "0.2.0", "0.1.0"] and headings[0] == _version.__version__
    section = changelog_section("0.3.3")
    assert re.match(r"\n## \[0\.3\.3\] - (?:Unreleased|20\d\d-[01]\d-[0-3]\d)\n", section)
    assert re.findall(r"^### (\w+)", section, re.MULTILINE) == ["Added", "Fixed"]
    flat = re.sub(r"\s+", " ", section)
    for piece in ("pre-release", "not signed", "X Articles are now saved in full", "x.com/i/article can't be read",
                  "Pictures, videos, quoted posts and the addresses behind links are not saved", "Needs you", "Templater"):
        assert piece in flat, piece
    window = (ROOT / "src" / "transcript_shelf" / "window.py").read_text(encoding="utf-8")
    assert re.findall(r"\*\*([^*]+)\*\*", flat) == ["Open link", "Retry"]
    for name, words in (("openLinkButton", "Open link"), ("retryButton", "Retry")):
        assert f'_outlined_button("{name}", "{words}"' in window
    assert "ask claude" not in flat.lower()
    assert not re.search(r"\b(?:TODO|TBD|XXX)\b", section)


def test_the_0_3_2_changelog_entry_says_long_x_posts_are_whole():
    """The 0.3.2 entry stays "Unreleased" until a promotion writes its date in the same place. It says in plain words that a
    long X post is saved whole, what a note says when only the preview could be read, and how to replace a note that was
    cut short."""
    section = changelog_section("0.3.2")
    assert re.match(r"\n## \[0\.3\.2\] - (?:Unreleased|20\d\d-[01]\d-[0-3]\d)\n", section)
    assert re.findall(r"^### (\w+)", section, re.MULTILINE) == ["Fixed"]
    flat = re.sub(r"\s+", " ", section)
    for piece in ("pre-release", "not signed", "Long X posts are now saved whole", "may be cut short", "**File it anyway**"):
        assert piece in flat, piece
    assert "ask claude" not in flat.lower()
    assert not re.search(r"\b(?:TODO|TBD|XXX)\b", section)


def test_the_0_3_1_changelog_entry_says_what_closing_does():
    """The 0.3.1 entry stays "Unreleased" until a promotion writes its date in the same place. It says in plain words what
    closing the window does, with the tray menu's and the setting's words as the app shows them."""
    from transcript_shelf import settings_screen

    section = changelog_section("0.3.1")
    assert re.match(r"\n## \[0\.3\.1\] - (?:Unreleased|20\d\d-[01]\d-[0-3]\d)\n", section)
    assert re.findall(r"^### (\w+)", section, re.MULTILINE) == ["Changed", "Fixed"]
    flat = re.sub(r"\s+", " ", section)
    for piece in ("tray", "**Quit**", "**When I close the window**", "pre-release", "not signed"):
        assert piece in flat, piece
    for item in settings_screen._CLOSE_ITEMS:  # the setting's two choices, as Settings labels them
        assert f"**{item}**" in flat, item
    assert "ask claude" not in flat.lower()
    assert not re.search(r"\b(?:TODO|TBD|XXX)\b", section)


def test_the_0_3_0_changelog_entry_stays_unreleased_with_its_entries():
    """The 0.3.0 entry stays "Unreleased" until a promotion writes its date in the same place (so either is accepted, and
    nothing else). It has entries, says what a person can now do in plain words (never "ask Claude"), and names the delete
    and the Obsidian buttons as the app labels them."""
    section = changelog_section("0.3.0")
    flat = re.sub(r"\s+", " ", section)
    heading = re.compile(r"\n## \[0\.3\.0\] - (?:Unreleased|20\d\d-[01]\d-[0-3]\d)\n")
    assert heading.match(section)
    assert heading.match("\n## [0.3.0] - 2026-12-20\n") and not heading.match("\n## [0.3.0] - soon\n")
    entries = re.findall(r"^- ", section, re.MULTILINE)
    assert len(entries) >= 8, f"{len(entries)} entries"
    assert re.findall(r"^### (\w+)", section, re.MULTILINE) == ["Added", "Changed", "Fixed"]
    for piece in ("Delete", "Finish deleting", "Save my edit", "Bring it back", "Recycle Bin", "Open in Obsidian",
                  "SSLKEYLOGFILE", "download page"):
        assert piece in flat, piece
    assert "ask claude" not in flat.lower() and "claude session" not in flat.lower()
    assert not re.search(r"\b(?:TODO|TBD|XXX)\b", section)


def test_the_guides_say_nothing_that_was_only_true_while_0_2_0_was_the_only_release():
    """TESTING and UPKEEP were written when 0.2.0 was the only release. Each sentence that leaned on that now says what holds for
    any release: the release workflow's first live run was v0.2.0 (it has run since), a pre-release has nothing newer to find
    until a newer full release is out, and only the first release has no older one to go back to."""
    testing = re.sub(r"\s+", " ", (ROOT / "docs" / "TESTING.md").read_text(encoding="utf-8"))
    upkeep = re.sub(r"\s+", " ", (ROOT / "docs" / "UPKEEP.md").read_text(encoding="utf-8"))
    for stale in ("its first live run is the first release", "the first release has nothing newer to find from its own install"):
        assert stale not in testing, stale
    assert "The first public release, 0.2.0, has no older release to go back to." not in upkeep
    assert "its first live run was the release of v0.2.0" in testing
    assert "leaves out pre-releases, so an install of a pre-release has nothing newer to find until a newer full release is out" in testing
    assert "Only the first public release, 0.2.0, has no older release to go back to." in upkeep
    # The check can fail: on the sentences as they were.
    assert "its first live run is the first release" in "and its first live run is the first release."


def test_the_0_3_0_entry_says_what_the_code_does_about_obsidian_copy_folder_and_the_backup_check():
    """Three lines of the 0.3.0 entry were wrong or missing when the review read them against the code: the Filed today header had
    Open in Obsidian already (what is new on the board is the row's Open note, and in Read the button), Read's Copy folder was not
    listed. The backup check's promise says "a few minutes", not the code's two: the two minutes run from the end of the check (after
    GitHub's answer and up to a minute of ls-remote) to the gate's read, and the push can follow the read by up to a minute more, so
    the review of 2026-12-09 measured about four at worst (SECURITY and UPKEEP say the same)."""
    from transcript_shelf import commit

    assert commit.PRIVATE_ANSWER_SECONDS == 120  # if this grows, "a few minutes" below needs looking at again
    flat = re.sub(r"\s+", " ", changelog_section("0.3.0"))
    assert "**Open in Obsidian** in the Read panel. On the board, a row's **Open note** now opens in Obsidian" in flat
    assert "**Open in Obsidian** in the Read panel and on the board" not in flat
    assert "**Copy folder** in the Read panel" in flat
    for name, text in (("CHANGELOG", flat), ("SECURITY", (ROOT / "SECURITY.md").read_text(encoding="utf-8")),
                       ("UPKEEP", (ROOT / "docs" / "UPKEEP.md").read_text(encoding="utf-8"))):
        text = re.sub(r"\s+", " ", text)
        assert "used for one push" in text and "few minutes" in text, name
        assert "two minutes" not in text, name
    # The check can fail on the words it replaced.
    assert "two minutes" in "only if it is at most two minutes old"


def test_the_prd_names_0_3_3_as_this_release_and_a_pre_release():
    """The PRD's releases: 0.3.3 is this release and stays a pre-release (a public preview, not promoted), with X Articles
    saved in full as what is new; 0.3.2, 0.3.1, 0.3.0 and 0.2.0 are earlier previews, no longer "this release"."""
    text = (ROOT / "docs" / "PRD.md").read_text(encoding="utf-8")
    start = text.index("\n## Releases\n")
    following = re.search(r"\n## ", text[start + 1:])
    section = text[start:start + 1 + following.start()] if following else text[start:]
    items = [re.sub(r"\s+", " ", item) for item in re.split(r"\n(?=- )", section) if item.startswith("- ")]
    this = [item for item in items if "(this release)" in item]
    assert len(this) == 1 and this[0].startswith("- **0.3.3") and "pre-release" in this[0] and "public preview" in this[0]
    assert "X Articles are now saved in full" in this[0]
    for version in ("0.3.2", "0.3.1", "0.3.0", "0.2.0"):
        earlier = [item for item in items if item.startswith(f"- **{version}")]
        assert len(earlier) == 1 and "this release" not in earlier[0] and "earlier" in earlier[0], version
        assert "preview" in earlier[0] and "unsigned" in earlier[0] and "pre-release" in earlier[0], version


def test_the_live_press_of_the_download_button_is_one_this_release_can_run():
    """TESTING's live press of **Open the download page** names a check this release can run: after the release is
    published, a build with a lower version (made locally, never published) in a spare Windows account, not "the older of
    two installs" after a newer release, which the first release never has."""
    text = re.sub(r"\s+", " ", (ROOT / "docs" / "TESTING.md").read_text(encoding="utf-8"))
    at = text.index("**Open the download page**")
    around = text[max(0, at - 700):at + 400]
    assert "older of the two installs" not in text
    assert "lower version" in around and "never published" in around and "spare" in around
    # The app's check reads GitHub's newest full release, so the press waits until the release is promoted.
    assert "promoted to a full release" in around and "pre-release" in around
    assert "__version__" in around and "build.ps1" in around  # how to make the lower-version build
