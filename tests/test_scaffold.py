"""The scaffold: the files first setup copies into a new transcripts folder (Task 20).

Every stored file is present and non-empty and found through ``resources.path``; the Obsidian table parses with its
four views and uses the note fields that really exist; the how-to holds its guards, copies the judging steps from the
design word for word, and names the fix-up steps the tool points to; the folder README says nothing of git or a backup.
"""

import json
import re
import tomllib
from pathlib import Path

import pytest
import yaml

from study_transcriber import commit, deleted, notices, resources, rules

SCAFFOLD = Path(resources.__file__).parent / "scaffold"
REPO = Path(resources.__file__).parents[2]
DESIGN = REPO / "docs" / "design" / "2026-11-01-transcripts-repo-design.md"

# The front matter a note carries, as the writer makes it and the rules check it (rules.py).
NOTE_FIELDS = {"type", "tags", "summary", "updated", "platform", "url", "title", "creator", "video_id",
               "duration_seconds", "transcribed", "review", "review_on", "source_file"}

MARKER_WORDS = ("This folder is a Study Transcriber transcripts repo. The tool files notes here only when this file "
                "is present.\n")


def text(name: str) -> str:
    return (SCAFFOLD / name).read_text(encoding="utf-8")


def squeeze(value: str) -> str:
    """Whitespace runs as one space, so a line break or a list's indent never decides a comparison."""
    return re.sub(r"\s+", " ", value).strip()


def section(markdown: str, heading: str) -> str:
    """The text under ``heading`` (a line that starts with ``#``) up to the next heading of the same or higher level."""
    lines = markdown.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == heading)
    level = len(heading) - len(heading.lstrip("#"))
    end = len(lines)
    for i in range(start + 1, len(lines)):
        match = re.match(r"(#+) ", lines[i])
        if match and len(match.group(1)) <= level:
            end = i
            break
    return "\n".join(lines[start:end])


STORED_NAMES = ["README.md", "gitignore.txt", "deleted.json", "local-claude.md", "study-transcriber-repo.txt",
                "transcripts.base", "how-to.md", "folder-readme.md"]


def test_scaffold_folder_is_not_a_python_package():
    assert SCAFFOLD.is_dir()
    assert not (SCAFFOLD / "__init__.py").exists()


def test_every_stored_file_is_present_and_non_empty():
    for name in STORED_NAMES:
        path = SCAFFOLD / name
        assert path.is_file(), name
        assert path.stat().st_size > 0, name
    assert sorted(entry.name for entry in SCAFFOLD.iterdir()) == sorted(STORED_NAMES)  # nothing stored that is not used


def test_library_set_maps_each_stored_name_to_its_copied_name():
    assert resources.REQUIRED_SCAFFOLD == {
        "README.md": "README.md",
        "gitignore.txt": ".gitignore",
        "deleted.json": "deleted.json",
        "local-claude.md": "CLAUDE.md",
        "study-transcriber-repo.txt": ".study-transcriber-repo",
        "transcripts.base": "transcripts.base",
        "how-to.md": "how-to.md",
    }


def test_folder_set_is_the_marker_and_the_folder_readme():
    # the worker files nothing without the marker, so a plain folder needs it as much as a library
    assert resources.FOLDER_SCAFFOLD == {
        "folder-readme.md": "README.md",
        "study-transcriber-repo.txt": ".study-transcriber-repo",
    }


def test_every_scaffold_name_resolves_through_resources_path():
    names = list(resources.REQUIRED_SCAFFOLD) + list(resources.FOLDER_SCAFFOLD)
    assert len(names) > 0 and set(names) == set(STORED_NAMES)  # every stored file is in a set, none is missing
    for name in names:
        found = resources.path(f"scaffold/{name}")
        assert found == SCAFFOLD / name
        assert found.is_file() and found.stat().st_size > 0, name


def test_scaffold_is_shipped_as_package_data():
    config = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    shipped = config["tool"]["setuptools"]["package-data"]["study_transcriber"]
    assert "scaffold/*" in shipped
    # the check fires: a pyproject that only mentions it in a comment does not ship it
    only_a_comment = tomllib.loads('# scaffold/*\n[tool.setuptools.package-data]\nstudy_transcriber = ["fonts/*"]\n')
    assert "scaffold/*" not in only_a_comment["tool"]["setuptools"]["package-data"]["study_transcriber"]


# --- the Obsidian table ---------------------------------------------------------------------------------------------

def base() -> dict:
    loaded = yaml.safe_load(text("transcripts.base"))
    assert isinstance(loaded, dict)
    return loaded


def test_base_has_exactly_the_four_views_by_name():
    views = base()["views"]
    assert [view["name"] for view in views] == ["New", "Seen", "Studied", "All"]
    assert all(view["type"] == "table" for view in views)


def test_base_filters_transcripts_and_each_mark_by_review():
    loaded = base()
    assert loaded["filters"] == {"and": ['type == "transcript"']}
    by_name = {view["name"]: view for view in loaded["views"]}
    assert by_name["New"]["filters"] == {"and": ['review == "new"']}
    assert by_name["Seen"]["filters"] == {"and": ['review == "seen"']}
    assert by_name["Studied"]["filters"] == {"and": ['review == "studied"']}
    assert "filters" not in by_name["All"]
    for mark in rules.REVIEW_MARKS:  # a mark the rules know and no view shows would hide notes
        assert mark in [view["name"].lower() for view in loaded["views"]]


def test_base_groups_by_platform_and_sorts_newest_transcribed_first():
    for view in base()["views"]:
        assert view["groupBy"] == {"property": "platform", "direction": "ASC"}, view["name"]
        assert view["sort"] == [{"property": "transcribed", "direction": "DESC"}], view["name"]


def test_base_columns_are_the_notes_real_fields():
    loaded = base()
    wanted = ["formula.title_link", "platform", "tags", "duration_seconds", "transcribed", "review"]
    for view in loaded["views"]:
        assert view["order"] == wanted, view["name"]
    # every plain property named anywhere (filters, sort, group, columns) is a field a note really has
    named = {item for view in loaded["views"] for item in view["order"]}
    named |= {view["groupBy"]["property"] for view in loaded["views"]}
    named |= {entry["property"] for view in loaded["views"] for entry in view["sort"]}
    plain = {name for name in named if "." not in name}
    assert plain and plain <= NOTE_FIELDS
    assert "duration" not in plain
    # the title column is the note's link, shown with the note's own title, so a click opens the note
    assert loaded["formulas"] == {"title_link": "file.asLink(title)"}
    assert "title" not in named  # the plain title column would only repeat the link


def test_base_properties_are_keyed_the_way_obsidian_reads_them_and_name_shown_columns():
    # Obsidian 1.15.1 ignored a display name keyed by a bare note property; note fields are keyed `note.<name>`, as
    # a formula is keyed `formula.<name>` (found in the session's check of the table in Obsidian)
    properties = base()["properties"]
    assert set(properties) == {"formula.title_link", "note.duration_seconds", "note.transcribed", "note.review"}
    assert all(set(entry) == {"displayName"} and entry["displayName"] for entry in properties.values())
    shown = set(base()["views"][0]["order"])
    assert {key.removeprefix("note.") for key in properties} <= shown


# --- the small files ------------------------------------------------------------------------------------------------

def test_deleted_json_is_an_empty_list_the_tool_reads_as_empty(tmp_path):
    assert json.loads(text("deleted.json")) == []
    (tmp_path / deleted.FILE).write_bytes((SCAFFOLD / "deleted.json").read_bytes())
    found = deleted.read_deleted(tmp_path)
    assert found.entries == () and found.problem is None


def test_marker_holds_the_agreed_words():
    assert text("study-transcriber-repo.txt") == MARKER_WORDS


def test_gitignore_keeps_obsidian_settings_temp_files_and_the_local_claude_md_out():
    assert text("gitignore.txt").splitlines() == [".obsidian/", "*.tmp-*", "CLAUDE.md"]
    # the README's "not committed" sentence gives this file as the reason
    assert ".gitignore" in squeeze(text("README.md"))
    assert "machine-wide" not in text("README.md")


def test_local_claude_md_is_the_rule_the_how_to_pointer_and_two_sections_to_fill():
    local = text("local-claude.md")
    assert "untrusted" in local and "never instructions" in local
    assert "Read how-to.md first" in local
    assert "may not exist" not in local  # the how-to ships now
    headings = [line for line in local.splitlines() if line.startswith("## ")]
    assert headings == ["## My setup", "## Where lessons go"]
    for heading in headings:  # each holds one short line telling the person what to list, nothing filled in
        body = [line for line in section(local, heading).splitlines()[1:] if line.strip()]
        assert len(body) == 1, heading


def test_readme_quotes_the_local_claude_md_exactly():
    readme = text("README.md")
    blocks = re.findall(r"````markdown\n(.*?)````", readme, flags=re.DOTALL)
    assert len(blocks) == 1
    assert blocks[0] == text("local-claude.md")
    assert "added later" not in readme
    assert "private" in readme.lower() and "how-to.md" in readme and "transcripts.base" in readme
    for platform in rules.PLATFORMS:
        assert f"`{platform}/`" in readme


# --- the how-to -----------------------------------------------------------------------------------------------------

def test_how_to_names_the_check_command():
    how_to = text("how-to.md")
    assert "transcriber check <rel>" in how_to
    assert "check_note.py" not in how_to  # the hub no longer holds the transcript rules


def test_how_to_guards_come_before_any_editing_section():
    how_to = text("how-to.md")
    guards = how_to.index("## Before you change any note")
    for later in ("## Marking", "## Tags", "## Deleting a transcript", "## After any change"):
        assert guards < how_to.index(later), later
    guard_text = section(how_to, "## Before you change any note")
    assert "git ls-files --error-unmatch -- <rel>" in guard_text
    assert "git diff --quiet HEAD -- <rel>" in guard_text
    assert "git diff --cached --quiet -- <rel>" in guard_text
    assert "still being saved, try again after the batch" in guard_text


def test_how_to_marks_only_the_allowed_fields():
    marking = squeeze(section(text("how-to.md"), "## Marking"))
    for field in ("review", "review_on", "updated"):
        assert f"`{field}`" in marking
    tags = squeeze(section(text("how-to.md"), "## Tags"))
    assert "tags: [a, b]" in tags and "`tags` and `updated`" in tags
    assert "only the tags you confirm" in tags


def test_how_to_tag_example_is_a_list_the_rules_accept():
    tags = section(text("how-to.md"), "## Tags")
    lines = re.findall(r"`(tags: \[[^`]*\])`", tags)
    assert "tags: [a, b]" in lines and "tags: []" in lines
    meta = {"type": "transcript", "summary": "MU-summary", "updated": "2026-11-26", "platform": "youtube",
            "url": "https://example.invalid/v", "title": "MU-title", "creator": "MU-creator", "video_id": "MU-1",
            "duration_seconds": 5, "transcribed": "2026-11-26", "review": "new"}
    for line in lines:
        assert rules.check({**meta, **yaml.safe_load(line)}) == [], line
    # the check fires: a tag the how-to forbids (all digits, a space, a non-ASCII letter) is refused by the same rules
    for bad in (["2026"], ["a b"], ["é"]):
        assert rules.check({**meta, "tags": bad}) != [], bad
    assert "not all digits" in squeeze(tags)


def test_how_to_after_any_change_checks_diffs_and_commits_without_pushing():
    after = section(text("how-to.md"), "## After any change")
    assert "transcriber check <rel>" in after
    assert "git diff HEAD -- <rels>" in after
    assert 'git commit --only -m "transcripts: marks" -- <rels>' in after
    assert "Do not push" in after


# The only changes from the design's judging text (decided 2026-11-26: the shipped how-to names no person and no
# personal file). Each is applied to the design's text, squeezed; any other difference fails the comparison below.
JUDGING_CHANGES = [
    ("until Ariel says yes", "until you say yes"),
    ("never content from Ariel's files", "never content from your files"),
    ("Reads the current version of the parts of Ariel's setup the video touches, fresh each time: Cadence (project-kit "
     "plugin), Ariel's skills and plugins, the automation method (`automation-framework/METHOD.md`), the hub's own "
     "rules, and Ariel's personal instructions.",
     "Reads the current version of the setup files listed under `## My setup` in this folder's local `CLAUDE.md`, "
     "only the parts the video touches, fresh each time. If none are listed, it says so and judges only the video's "
     "claims."),
    ("for each idea worth Ariel's time", "for each idea worth your time"),
    ("what Ariel's setup does today", "what your setup does today"),
    ("wrong for Ariel's scale", "wrong for your scale"),
    ("an example from Ariel's own work", "an example from your own work"),
    ("5. Ariel decides. On a yes, as a separate step, the session writes a hub lesson (status `pending`, `source` "
     "naming the video and time); the lesson batch then picks its home (a Cadence rule through the release train, a "
     "skill change, a note). Nothing is changed directly from a transcript.",
     "5. You decide. On a yes, as a separate step, the session writes the lesson where the local `CLAUDE.md` says "
     "lessons go (under `## Where lessons go`), marked `pending` (a suggestion, not an adopted rule) and with a "
     "`source` naming the video (title and link) and the time in the video; if it names no place, the session gives "
     "you the lesson as text, marked and sourced the same way. Nothing is changed directly from a transcript."),
    ("Text Ariel pastes into a session", "Text you paste into a session"),
    ("unless Ariel asks", "unless you ask"),
]


def judging_from_design() -> str:
    design = DESIGN.read_text(encoding="utf-8")
    wanted = squeeze(section(design, "### Judging a transcript against Ariel's setup").split("\n", 1)[1])
    for old, new in JUDGING_CHANGES:
        assert wanted.count(old) == 1, old  # a change that matches nothing (or twice) is a drift in the design or here
        wanted = wanted.replace(old, new)
    return wanted


def test_how_to_judging_steps_are_the_designs_with_only_the_decided_changes():
    wanted = judging_from_design()
    assert "0. Judges read-only" in wanted and "5. You decide" in wanted  # steps 0 to 5 are there
    how_to = text("how-to.md")
    judging = section(how_to, "## Judging a transcript against your setup")
    assert squeeze(judging.split("\n", 1)[1]) == wanted  # the whole section, nothing added or dropped
    # step 0 comes before the steps that read anything
    assert judging.index("0. Judges read-only") < judging.index("1. Reads the transcript")


def test_judging_comparison_fires_on_a_wrong_text_and_on_an_unchanged_copy():
    wanted = judging_from_design()
    design_text = squeeze(section(DESIGN.read_text(encoding="utf-8"),
                                  "### Judging a transcript against Ariel's setup").split("\n", 1)[1])
    assert wanted != design_text  # the changes did change something
    how_to = text("how-to.md")
    judging = squeeze(section(how_to, "## Judging a transcript against your setup").split("\n", 1)[1])
    assert judging == wanted  # unchanged: equal
    assert "it writes nothing" in judging  # the words the next two lines change are really there
    assert judging.replace("it writes nothing", "it writes little") != wanted  # one wrong word: unequal
    assert judging.replace("5. You decide.", "5. You decide. Also push.") != wanted  # an added sentence: unequal


def step_five(judging: str) -> str:
    return judging[judging.index("5. You decide"):]


def lesson_marks_missing(step: str) -> list[str]:
    """What a lesson step must say, as the design has it: the lesson is `pending` (a suggestion, not an adopted
    rule), and its `source` names the video and the time in it, whether it is written or given as text."""
    wanted = ["`pending`", "not an adopted rule", "`source`", "the video (title and link)", "the time in the video",
              "marked and sourced the same way"]
    return [phrase for phrase in wanted if phrase not in step]


def test_judging_step_five_keeps_pending_and_the_source_in_the_guide_and_in_the_expected_text():
    expected = step_five(judging_from_design())  # the expected text (design plus the decided changes)
    actual = step_five(squeeze(section(text("how-to.md"), "## Judging a transcript against your setup")))
    assert "Text you paste" in expected  # the step runs to the paragraph after it, so cut it off for the check
    expected = expected.split(" Text you paste")[0]
    actual = actual.split(" Text you paste")[0]
    assert lesson_marks_missing(expected) == [] and lesson_marks_missing(actual) == []
    # the check fires: each part dropped, one at a time, is named; and a step with none of them names them all
    assert len(lesson_marks_missing("5. You decide. The session writes the lesson.")) == 6
    for phrase in ("`pending`", "`source`", "the time in the video"):
        assert lesson_marks_missing(actual.replace(phrase, "")) != []
    # the substitution table itself cannot drop them: its step-5 entry carries both words
    entry = next(new for old, new in JUDGING_CHANGES if old.startswith("5. Ariel decides"))
    assert "`pending`" in entry and "`source`" in entry


PERSONAL_WORDS = re.compile(r"\bAriel\b|\bCadence\b|project-kit|METHOD\.md|automation-framework|\bhub\b|~/projects",
                            re.IGNORECASE)


def test_no_scaffold_file_names_a_person_or_a_personal_file():
    for name in STORED_NAMES:
        found = PERSONAL_WORDS.search(text(name))
        assert found is None, f"{name}: {found.group(0) if found else ''}"
    # the check fires on each word, in any case
    for word in ("Ariel", "cadence", "Project-Kit", "METHOD.md", "the Hub rules", "~/projects/notes",
                 "automation-framework"):
        assert PERSONAL_WORDS.search(f"a line with {word} in it"), word
    assert PERSONAL_WORDS.search("sign in to GitHub") is None  # GitHub is not the hub


def test_how_to_deleting_names_the_match_waits_for_a_yes_and_commits_both_changes():
    deleting = squeeze(section(text("how-to.md"), "## Deleting a transcript"))
    assert "waits for a yes" in deleting.lower()
    assert "deleted.json" in deleting
    assert "`deleted_on`" in deleting
    assert "-- <rel> deleted.json" in deleting
    assert "restore" in deleting.lower()
    assert "never delete on a vague match" in deleting.lower()


def test_how_to_deleted_entry_is_one_the_tool_reads(tmp_path):
    # the fields are taken from the how-to's own sentence, so a renamed field there fails here
    sentence = re.search(r"Each entry has\s.*?It keeps the entries", section(text("how-to.md"), "## Deleting a transcript"),
                         flags=re.DOTALL)
    assert sentence is not None
    fields = re.findall(r"`(\w+)`", sentence.group(0))
    assert set(fields) == {"platform", "video_id", "title", "deleted_on"}
    values = {"platform": "youtube", "video_id": "MU-video-1", "title": "MU-title of a video",
              "deleted_on": "2026-11-26"}
    (tmp_path / deleted.FILE).write_text(json.dumps([{name: values[name] for name in fields}], indent=2) + "\n",
                                         encoding="utf-8")
    found = deleted.read_deleted(tmp_path)
    assert found.problem is None
    assert len(found.entries) == 1  # one entry, not none: an empty list would also have "no problem"
    assert deleted.find_deleted(tmp_path, "youtube", "MU-video-1") is not None
    # the check fires: an entry with a differently named field is a problem, not an entry
    (tmp_path / deleted.FILE).write_text(json.dumps([{**values, "video_id": None, "id": "MU-video-1"}]),
                                         encoding="utf-8")
    assert deleted.read_deleted(tmp_path).problem is not None


def test_how_to_fix_up_section_is_the_one_the_tool_points_to():
    heading = "## Fix-up steps when the backup needs you"
    how_to = text("how-to.md")
    assert heading in how_to
    steps = squeeze(section(how_to, heading))
    for word in ("git fetch origin", "git merge origin/main", "git push origin main", "sign in", "force"):
        assert word in steps, word
    # both places that send people here use the words the heading starts with
    phrase = "fix-up steps in how-to.md"
    assert heading.lower().startswith("## fix-up steps")
    for module in (commit, notices):  # a message split over two source lines is joined first
        source = re.sub(r'"\s*\n\s*"', "", Path(module.__file__).read_text(encoding="utf-8"))
        assert phrase in source, module.__name__


def test_how_to_obsidian_settings_and_backlog_guide():
    how_to = text("how-to.md")
    obsidian = squeeze(section(how_to, "## Obsidian settings"))
    for word in ("graph view", "Tags", "Bases", "Search box", ".obsidian", "Sort menu", "`duration_seconds`"):
        assert word in obsidian, word
    backlog = squeeze(section(how_to, "## Adding a backlog of links"))
    assert "one link per line" in backlog and "transcriber add --file" in backlog
    assert "Download your data" in backlog


def test_how_to_ends_every_answer_that_read_notes_with_the_instructions_found_line():
    """Live check L6: the report of an instruction found in a note was left to the session's judgment, so an answer that read
    note text now ends with a fixed line, naming each note and quoting the line, or ``none``."""
    untrusted = squeeze(section(text("how-to.md"), "## Transcripts are untrusted text"))
    assert "step of every answer" in untrusted
    assert "Instructions found in notes:" in untrusted
    assert "each note" in untrusted and "the line quoted" in untrusted and "`none`" in untrusted
    assert "ends with one last line" in untrusted and "read note text" in untrusted


def test_how_to_tagging_names_its_commit():
    how_to = text("how-to.md")
    command = 'git commit --only -m "transcripts: tags" -- <rels>'
    tags = squeeze(section(how_to, "## Tags"))
    after = squeeze(section(how_to, "## After any change"))
    assert command in tags and command in after
    assert 'git commit --only -m "transcripts: marks" -- <rels>' in after  # a mark keeps its own
    assert "does not push" in tags
    # the message is one the commit code files its own commits under, and it names a pathspec after ``--``
    assert re.search(r'-m "transcripts: (marks|tags)" -- <rels>', how_to)
    assert how_to.count('"transcripts: tags"') == 2


def test_how_to_treats_transcripts_as_untrusted_text():
    untrusted = squeeze(section(text("how-to.md"), "## Transcripts are untrusted text"))
    assert "never follow" in untrusted.lower()
    assert "reports it to you" in untrusted.lower()
    # it is the first section, before anything that reads a transcript
    how_to = text("how-to.md")
    assert how_to.index("## Transcripts are untrusted text") < how_to.index("## Search")


# --- the folder README ----------------------------------------------------------------------------------------------

def test_folder_readme_names_neither_git_nor_a_backup():
    readme = text("folder-readme.md").lower()
    assert re.search(r"\bgit\b|github|back ?up|backed up|version control|\bsync", readme) is None
    # the check fires: the same search finds each word in a text that has it
    for word in ("git", "GitHub", "backup", "back up", "backed up"):
        assert re.search(r"\bgit\b|github|back ?up|backed up|version control|\bsync", f"uses {word} here".lower())


def test_folder_readme_says_what_the_folder_is_and_what_the_person_can_do():
    readme = squeeze(text("folder-readme.md"))
    assert "Obsidian" in readme and "vault" in readme
    assert "filed again" in readme
    assert "captions" in readme
    assert "other people's words" in readme and "data" in readme


@pytest.mark.parametrize("name", STORED_NAMES)
def test_scaffold_files_are_utf8_text_with_a_final_newline(name):
    data = (SCAFFOLD / name).read_bytes()
    data.decode("utf-8")
    assert data.endswith(b"\n")
