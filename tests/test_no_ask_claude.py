"""No text the app shows tells a person to ask Claude.

A stranger who installs the app has no Claude to ask, so every string the app can show (the Python sources' text, the files
copied into a library, the user guides) is searched for the words, with a short allow-list for the library's own Claude setup
files, which stay: the local ``CLAUDE.md`` (stored as ``local-claude.md``), the README's section about it and the ``.gitignore``
line. The search is shown to count what it read, to fail when it read nothing, and to catch a planted phrase."""

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# "ask Claude", "Ask Claude to ...", "asks a Claude session": the word ask, then Claude within a few words, on one line.
# A line wrap (one newline, and the indent after it) inside the phrase does not hide it; a blank line or a full stop ends it.
# "Ask a session" / "ask the session" is the same instruction with no name in it.
_GAP = r"(?:[^.\n]|\n(?!\s*\n)){0,24}?"
ASK = re.compile(rf"\bask(?:s|ed|ing)?\b{_GAP}\bclaude\b|\bask(?:s|ing)?\s+(?:a|the|your)\s+session\b", re.IGNORECASE)
# The library's own Claude setup files (see the plan: they stay). Paths are from the source folder, with "/". Two whole files, and
# one section of the library's README (README_SECTION), never the rest of that README.
ALLOWED = ("scaffold/local-claude.md", "scaffold/README.md", "scaffold/gitignore.txt")
WHOLE_FILES = ("scaffold/local-claude.md", "scaffold/gitignore.txt")
README = "scaffold/README.md"
README_SECTION = "## Local `CLAUDE.md`"


def without_the_claude_section(text: str) -> str:
    """The README's text with its section about the local ``CLAUDE.md`` left out: from the heading to the next ``## `` heading
    that is not inside a code fence (the section holds the file's own content, in a fence, with ``## `` lines of its own)."""
    kept: list[str] = []
    inside = fenced = False
    for line in text.splitlines(keepends=True):
        if line.startswith("```"):
            fenced = not fenced
        if not fenced and line.startswith("## ") and inside:
            inside = False
        if not inside and line.rstrip() == README_SECTION:
            inside = True
        if not inside:
            kept.append(line)
    return "".join(kept)


def collect(root: Path) -> dict[str, list[str]]:
    """Every string the app can show, by where it comes from: each string constant in the Python sources (so whatever
    reaches ``ui.plain``, ``setText``, ``Notice``, ``Reply`` or a message is in it), each file of the scaffold, and the user
    guides (``README.md`` and ``docs/*.md``, not the design documents)."""
    source = root / "src" / "transcript_shelf"
    found: dict[str, list[str]] = {}
    for path in sorted(source.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found[f"src/{path.name}"] = [node.value for node in ast.walk(tree)
                                      if isinstance(node, ast.Constant) and isinstance(node.value, str)]
    for path in sorted((source / "scaffold").glob("*")):
        if path.is_file():
            found[f"scaffold/{path.name}"] = [path.read_text(encoding="utf-8")]
    guides = [root / "README.md", *sorted((root / "docs").glob("*.md"))]
    for path in guides:
        if path.is_file():
            found[f"guide/{path.name}"] = [path.read_text(encoding="utf-8")]
    return found


def offenders(root: Path) -> tuple[int, list[tuple[str, str]]]:
    """How many strings were read, and the ones (with where they are) that tell a person to ask Claude. Reading nothing is
    an error, never a pass."""
    found = collect(root)
    count = sum(len(texts) for texts in found.values())
    assert count > 0, "no text was collected, so the search proves nothing"
    bad = []
    for where, texts in found.items():
        if where in WHOLE_FILES:
            continue
        for text in texts:
            text = without_the_claude_section(text) if where == README else text
            if ASK.search(text):
                bad.append((where, ASK.search(text).group(0)))
    return count, bad


def test_no_text_the_app_shows_says_ask_claude():
    count, bad = offenders(ROOT)
    found = collect(ROOT)
    assert count > 2000  # the sources' strings, counted: a collector that found nothing could not pass this
    assert sum(1 for where in found if where.startswith("src/")) > 30
    assert sum(1 for where in found if where.startswith("scaffold/")) >= 8  # how-to.md, the READMEs, CLAUDE.md's source...
    assert sum(1 for where in found if where.startswith("guide/")) >= 5
    assert "src/notices.py" in found and "scaffold/how-to.md" in found and "guide/SETUP.md" in found
    assert bad == []


def test_the_search_catches_a_planted_phrase_wherever_it_is_and_reads_nothing_as_an_error(tmp_path):
    source = tmp_path / "src" / "transcript_shelf"
    (source / "scaffold").mkdir(parents=True)
    (tmp_path / "docs").mkdir()
    (source / "window.py").write_text('def f(ui, label):\n    ui.plain(label, "Fine words. Ask Claude to finish it.")\n',
                                      encoding="utf-8")
    (source / "notices.py").write_text('TEXT = ("a long text, "\n        "and then ask a Claude session")\n',
                                       encoding="utf-8")
    (source / "scaffold" / "how-to.md").write_text("If it is deleted, ask Claude to finish deleting it.\n", encoding="utf-8")
    (source / "scaffold" / "local-claude.md").write_text("Ask Claude about this folder.\n", encoding="utf-8")  # allow-listed
    (tmp_path / "docs" / "SETUP.md").write_text("Then you can ask your Claude.\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("A clean readme.\n", encoding="utf-8")
    count, bad = offenders(tmp_path)
    assert count == 6  # one string in each of 2 sources, 2 scaffold files, 2 guides
    assert sorted(where for where, _ in bad) == ["guide/SETUP.md", "scaffold/how-to.md", "src/notices.py", "src/window.py"]
    assert not any(where in WHOLE_FILES for where, _ in bad)  # the setup files that stay are not reported
    empty = tmp_path / "nothing"
    (empty / "src" / "transcript_shelf").mkdir(parents=True)
    with pytest.raises(AssertionError, match="no text was collected"):
        offenders(empty)


def test_only_the_readmes_section_about_claude_md_is_exempt_not_the_rest_of_that_readme(tmp_path):
    source = tmp_path / "src" / "transcript_shelf"
    (source / "scaffold").mkdir(parents=True)
    (tmp_path / "docs").mkdir()
    (tmp_path / "README.md").write_text("A clean readme.\n", encoding="utf-8")
    readme = source / "scaffold" / "README.md"
    section = ("## Local `CLAUDE.md`\n\nAsk Claude to keep this file.\n\n````markdown\n# Transcripts library\n\n"
               "## My setup\n\nAsk Claude to read it.\n````\n\n")
    readme.write_text("# Transcripts\n\nA library.\n\n" + section + "## The table\n\nThe table is here.\n", encoding="utf-8")
    count, bad = offenders(tmp_path)
    assert count == 2 and bad == []  # the section's own words (and its fence's own "## My setup") stay
    # a phrase planted in any other section of that README is reported: before the section, after it, or in a heading
    for planted in ("# Transcripts\n\nAsk Claude to file this.\n\n" + section + "## The table\n\nx\n",
                    "# Transcripts\n\n" + section + "## The table\n\nYou can ask your Claude.\n",
                    "# Transcripts\n\n" + section + "## Ask Claude\n\nx\n"):
        readme.write_text(planted, encoding="utf-8")
        count, bad = offenders(tmp_path)
        assert [where for where, _ in bad] == [README] and count == 2, planted
    readme.write_text("# Transcripts\n\nAsk Claude.\n", encoding="utf-8")  # no section at all: nothing is exempt
    assert [where for where, _ in offenders(tmp_path)[1]] == [README]
    # the two files that stay are exempt whole
    (source / "scaffold" / "local-claude.md").write_text("Ask Claude about this folder.\n", encoding="utf-8")
    (source / "scaffold" / "gitignore.txt").write_text("CLAUDE.md\n", encoding="utf-8")
    assert [where for where, _ in offenders(tmp_path)[1]] == [README]


@pytest.mark.parametrize("words", [
    'Ask Claude "finish deleting it"', "ask Claude to finish deleting it", "ask Claude to save it.", "Ask Claude to fix it.",
    "you can ask a Claude session", "asked Claude", "Asking your Claude",
    "then ask\nClaude to finish it", "then ask\n  Claude to finish it",  # a phrase wrapped across Markdown lines
    "Ask a session to delete a note (see the folder's how-to.md)", "then ask the session",  # it names no Claude
])
def test_the_words_that_used_to_be_in_the_notices_are_the_ones_it_looks_for(words):
    assert ASK.search(words)


@pytest.mark.parametrize("words", [
    "A Claude session reads this file.", "Create CLAUDE.md in the repo root", "task Claude", "Claude saves the deletion.",
    "Ask for the key. Claude is a name.", "Ask for the key.\n\nClaude is a name.",  # a paragraph break ends the phrase
    "Sessions are asked nothing.",
])
def test_other_mentions_are_not_the_phrase(words):
    assert ASK.search(words) is None


def test_the_library_s_claude_setup_files_stay_and_are_the_ones_on_the_allow_list():
    found = collect(ROOT)
    for where in ALLOWED:
        assert where in found, where  # a renamed file would silently leave the allow-list
    assert "CLAUDE.md" in found["scaffold/gitignore.txt"][0].splitlines()  # the .gitignore line
    readme = found[README][0]
    assert README_SECTION in readme.splitlines()  # the README's section about it (a renamed heading is caught here)
    assert without_the_claude_section(readme) != readme  # and the cut takes something out of the real file
    assert "Create `CLAUDE.md`" not in without_the_claude_section(readme) and "## The table and the how-to" in without_the_claude_section(readme)
    assert "Read how-to.md first" in found["scaffold/local-claude.md"][0]
