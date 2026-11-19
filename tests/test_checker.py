"""The tool's own note checker: the transcript rules, the note's path, the front matter, and the way a shell runs it.

Every note is checked here before it is written, so strangers' text (a title, a creator, a caption) must never make
the check run code, spend more than a moment, or crash. The notes under test are the ones ``test_note.py`` renders.
"""

import os
import random
import re
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

import pytest
import yaml

import test_note
from study_transcriber import checker, rules
from study_transcriber.checker import FRONT_MATTER_MAX, check_file, check_note, main
from study_transcriber.note import note_rel
from study_transcriber.paragraphs import Paragraph

TODAY = test_note.TODAY
SRC = str(Path(checker.__file__).resolve().parent.parent)  # absolute, so a child started elsewhere finds this code

ESCAPE = "the note's path must stay inside the transcripts repo"
SHAPE = "the note's path must be <platform>/<YYYY-MM-DD>-<name>.md"
TAGS = "tags must be valid Obsidian tags (letters, digits, _, -, /, not all digits)"
USAGE = "usage: python -m study_transcriber.checker [--root <transcripts repo>] <rel>"
NAME = "2026-10-29-how-to-x-7696244076152229151.md"
REL = f"tiktok/{NAME}"


def good() -> str:
    return test_note.render(test_note.make_info(), tags=["motion", "video-editing"])


def change(text: str, field: str, new: str | None) -> str:
    """The note with the front matter line of ``field`` replaced by ``new`` (which may hold more lines), or
    removed when ``new`` is None."""
    lines = text.split("\n")
    index = next(i for i, line in enumerate(lines) if line.startswith(f"{field}:"))
    if new is None:
        del lines[index]
    else:
        lines[index] = new
    return "\n".join(lines)


def front_block(text: str) -> str:
    return text.split("\n---\n", 1)[0][4:]


# -- notes the tool writes pass ------------------------------------------------------------------


def rendered_cases():
    """Every kind of note ``test_note.py`` renders: hostile titles, tags, each site, gaps in the details."""
    info = test_note.make_info
    cases = [(f"title-{i}", info(title=title), [], None) for i, title in enumerate(test_note.HOSTILE_TITLES)]
    cases += [
        ("hostile-title", info(title=test_note.HOSTILE), ["motion"], None),
        ("hostile-words", info(), [], [Paragraph(0.0, test_note.HOSTILE)]),
        ("tags", info(), ["motion", "video-editing", "a/b", "n8n"], None),
        ("no-tags", info(), [], None),
        ("no-creator-or-duration", info(creator="", duration_seconds=None), [], None),
        ("blank-id", info(video_id="\x00"), [], None),
        ("odd-id", info(video_id="../a b"), [], None),
        ("long-id", info(video_id="v" * 200), [], None),
        ("long-title", info(title="word " * 60 + "end"), [], None),
        ("emoji-title", info(title="🎬🔥 日本語"), [], None),
        ("no-paragraphs", info(), [], []),
        ("no-page-url", info(page_url=""), [], None),
        ("page-url-image", info(page_url='https://x/a)![p](https://t.example/p.png)">'), [], None),
    ]
    for platform, video_id, page in [
        ("youtube", "abc_DEF-123", "https://www.youtube.com/watch?v=abc_DEF-123"),
        ("instagram", "DRk3xYzAbCd", "https://www.instagram.com/reel/DRk3xYzAbCd/?rpxt=7a3f9c#x"),
        ("facebook", "123456", "https://www.facebook.com/watch/?v=123456"),
        ("x", "1990000000000000001", "https://x.com/pennyfield/status/1990000000000000001"),
        ("other", "3", "https://v.example/play?id=3&utm=x#frag"),
        ("tiktok", "7696244076152229151", "https://www.tiktok.com/@c/video/7696244076152229151"),
    ]:
        cases.append((platform, info(platform=platform, video_id=video_id, page_url=page), ["python"],
                      [Paragraph(0.0, "first"), Paragraph(64.0, "second")]))
    return cases


@pytest.mark.parametrize("name, video, tags, paragraphs", rendered_cases(), ids=[case[0] for case in rendered_cases()])
def test_rendered_note_passes(name, video, tags, paragraphs):
    paragraphs = [Paragraph(0.0, "hello there")] if paragraphs is None else paragraphs
    text = test_note.render_note(video, tags, paragraphs, TODAY, "https://vm.tiktok.com/abc/")
    assert check_note(note_rel(video, TODAY), text) == []


def test_every_platform_the_tool_files_has_a_passing_rendered_case():
    assert {case[1].platform for case in rendered_cases()} >= set(rules.PLATFORMS)


def test_a_note_with_a_review_date_passes():
    text = change(good(), "review", "review: studied\nreview_on: 2026-11-02")
    assert check_note(REL, text) == []


def test_a_note_saved_by_windows_and_obsidian_still_passes():
    text = good()
    assert check_note(REL, "\ufeff" + text) == []  # a byte-order mark
    assert check_note(REL, text.replace("\n", "\r\n")) == []
    assert check_note(REL, text.replace("\n", "\r")) == []


# -- one problem per rule ------------------------------------------------------------------------


RULE_CASES = [
    ("type-other", "type", "type: doc", "type must be transcript"),
    ("type-missing", "type", None, "type must be transcript"),
    ("tags-missing", "tags", None, "tags is required"),
    ("tags-not-a-list", "tags", "tags: motion", "tags must be a list"),
    ("tags-with-space", "tags", 'tags: ["a b"]', TAGS),
    ("tags-all-digits", "tags", 'tags: ["2026"]', TAGS),
    ("tags-not-text", "tags", "tags: [1]", TAGS),
    ("summary-missing", "summary", None, "summary is required"),
    ("summary-blank", "summary", 'summary: "  "', "summary is required"),
    ("summary-not-text", "summary", "summary: [a]", "summary must be a one-line text value"),
    ("summary-two-lines", "summary", 'summary: "a\\nb"', "summary must be a single line"),
    ("updated-missing", "updated", None, "updated is required"),
    ("updated-not-a-date", "updated", "updated: soon", "updated must be a date (YYYY-MM-DD)"),
    ("platform-missing", "platform", None, "platform is required"),
    ("platform-unknown", "platform", 'platform: "vimeo"',
     "platform must be one of tiktok, facebook, instagram, youtube, x, other"),
    ("url-missing", "url", None, "url is required"),
    ("url-not-http", "url", 'url: "ftp://x"', "url must start with http"),
    ("title-missing", "title", None, "title is required"),
    ("creator-missing", "creator", None, "creator is required"),
    ("video_id-missing", "video_id", None, "video_id is required"),
    ("title-two-lines", "title", 'title: "a\\nb"', "title must be a single line"),
    ("duration-missing", "duration_seconds", None, "duration_seconds is required"),
    ("duration-negative", "duration_seconds", "duration_seconds: -1",
     "duration_seconds must be a whole number of 0 or more"),
    ("duration-fraction", "duration_seconds", "duration_seconds: 1.5",
     "duration_seconds must be a whole number of 0 or more"),
    ("duration-bool", "duration_seconds", "duration_seconds: true",
     "duration_seconds must be a whole number of 0 or more"),
    ("transcribed-missing", "transcribed", None, "transcribed is required"),
    ("transcribed-not-a-date", "transcribed", "transcribed: soon", "transcribed must be a date (YYYY-MM-DD)"),
    ("review-missing", "review", None, "review is required"),
    ("review-unknown", "review", "review: maybe", "review must be one of new, seen, studied"),
    ("review-needs-a-date", "review", "review: studied", "review_on is required unless review is new"),
    ("review-on-not-a-date", "review", "review: new\nreview_on: soon", "review_on must be a date (YYYY-MM-DD)"),
]


@pytest.mark.parametrize("name, field, new, problem", RULE_CASES, ids=[case[0] for case in RULE_CASES])
def test_each_rule_has_a_failing_case(name, field, new, problem):
    assert check_note(REL, change(good(), field, new)) == [problem]


def other_cases():
    longer = "#" + "x" * (FRONT_MATTER_MAX - len(front_block(good())))  # one character past the limit
    return [
        ("path-shape", "tiktok/notes.md", good(), SHAPE),
        ("folder-is-not-the-platform", f"youtube/{NAME}", good(), "platform must match the note's folder"),
        ("no-front-matter", REL, "just words\n", "front matter is missing"),
        ("front-matter-never-closed", REL, "---\ntype: transcript\n", "front matter is missing"),
        ("front-matter-not-first", REL, "\n" + good(), "front matter is missing"),
        ("empty", REL, "", "front matter is missing"),
        ("too-long", REL, change(good(), "type", f"type: transcript\n{longer}"),
         "front matter is too long"),
        ("anchor", REL, change(good(), "creator", 'creator: &c "Some Creator"'),
         "front matter must not use YAML anchors or aliases"),
        ("alias", REL, change(change(good(), "creator", 'creator: &c "Some Creator"'), "title", "title: *c"),
         "front matter must not use YAML anchors or aliases"),
        ("a-list", REL, "---\n- a\n- b\n---\nbody\n", "front matter must be a mapping of fields"),
        ("a-word", REL, "---\njust a word\n---\nbody\n", "front matter must be a mapping of fields"),
    ]


@pytest.mark.parametrize("name, rel, text, problem", other_cases(), ids=[case[0] for case in other_cases()])
def test_each_rule_has_a_failing_case_beyond_the_fields(name, rel, text, problem):
    assert check_note(rel, text) == [problem]


def test_the_front_matter_limit_is_exact():
    block = front_block(good())
    padding = "#" + "x" * (FRONT_MATTER_MAX - len(block) - 2)  # one line, so the block is exactly the limit
    text = change(good(), "type", f"type: transcript\n{padding}")
    assert len(front_block(text)) == FRONT_MATTER_MAX
    assert check_note(REL, text) == []
    assert check_note(REL, change(text, "type", "type: transcript\n#")) == ["front matter is too long"]


def test_an_empty_front_matter_is_reported_field_by_field_not_as_a_crash():
    problems = check_note(REL, "---\n---\nbody\n")
    assert "type must be transcript" in problems and "summary is required" in problems
    assert all(isinstance(problem, str) for problem in problems)


def test_several_problems_come_in_the_rules_order_then_the_folder():
    text = change(change(good(), "type", "type: doc"), "url", 'url: "ftp://x"')
    assert check_note(f"youtube/{NAME}", text) == ["type must be transcript", "url must start with http",
                                                   "platform must match the note's folder"]


def test_a_bad_path_does_not_hide_the_front_matter_problems():
    text = change(good(), "summary", None)
    assert check_note("tiktok/notes.md", text) == [SHAPE, "summary is required"]


@pytest.mark.parametrize("rel", [f"{platform}/2028-02-29-a_b-C.md" for platform in rules.PLATFORMS])
def test_a_valid_path_for_each_platform_is_accepted(rel):
    text = change(good(), "platform", f'platform: "{rel.split("/")[0]}"')
    assert check_note(rel, text) == []


# -- a note made from a file with no link (Task 10) --------------------------------------------------------------

FILE_REL = "other/2026-10-29-course-week-3-file-0123456789ab.md"


def file_note_text() -> str:
    return test_note.render_file()


def test_the_note_of_a_file_with_no_link_passes():
    text = file_note_text()
    assert "\nurl: \"\"\n" in text and "\nsource_file: \"Course week 3.mp4\"\n" in text  # the case is really there
    assert check_note(FILE_REL, text) == []


def other_path(platform: str) -> str:
    return f"{platform}/2026-10-29-course-week-3-file-0123456789ab.md"


EMPTY_URL_CASES = [
    # (name, platform, field, new line, problems)
    ("no source file", "other", "source_file", None, ["url is required"]),
    ("blank source file", "other", "source_file", 'source_file: "  "', ["url is required", "source_file is required"]),
    ("source file not text", "other", "source_file", "source_file: [a]",
     ["url is required", "source_file must be a one-line text value"]),
    ("source file two lines", "other", "source_file", 'source_file: "a\\nb"',
     ["url is required", "source_file must be a single line"]),
    ("facebook", "facebook", "platform", 'platform: "facebook"', ["url is required"]),
    ("x", "x", "platform", 'platform: "x"', ["url is required"]),
    ("youtube", "youtube", "platform", 'platform: "youtube"', ["url is required"]),
    ("a url of spaces", "other", "url", 'url: "  "', ["url is required"]),
]


@pytest.mark.parametrize("name, platform, field, new, problems", EMPTY_URL_CASES,
                         ids=[case[0] for case in EMPTY_URL_CASES])
def test_empty_url_refused_unless_other_with_source_file(name, platform, field, new, problems):
    assert check_note(other_path(platform), change(file_note_text(), field, new)) == problems


def test_the_url_left_out_or_blank_in_obsidian_counts_as_empty_for_a_file_note():
    assert check_note(FILE_REL, change(file_note_text(), "url", None)) == []
    assert check_note(FILE_REL, change(file_note_text(), "url", "url:")) == []


def test_a_file_note_with_a_link_still_needs_http_and_a_valid_source_file():
    ok = file_note_text()
    assert check_note(FILE_REL, change(ok, "url", 'url: "ftp://x"')) == ["url must start with http"]
    assert check_note(FILE_REL, change(ok, "url", 'url: "https://example.com/a"')) == []
    assert check_note(FILE_REL, change(change(ok, "url", 'url: "https://example.com/a"'), "source_file",
                                       'source_file: "a\\nb"')) == ["source_file must be a single line"]


def test_the_exception_is_not_made_by_a_source_file_alone():
    no_url = change(good(), "url", None)  # a tiktok note with no url but a source file stays refused
    with_file = change(no_url, "title", 'title: "T"\nsource_file: "a.mp4"')
    assert check_note(REL, no_url) == ["url is required"]
    assert check_note(REL, with_file) == ["url is required"]


# -- the path stays in the repo ------------------------------------------------------------------


ESCAPES = [
    "", "/tiktok/x.md", "\\tiktok\\x.md", f"tiktok\\{NAME}", "C:/x.md", f"tiktok/a:b.md", f"{REL}\x00",
    f"../{REL}", f"tiktok/../{NAME}", f"tiktok/./{NAME}", f"tiktok//{NAME}", "tiktok/", ".", "..", f"{REL}/",
    f"//host/share/{NAME}", f"{REL}::$DATA", "\\\\?\\C:\\x", "tiktok/..", "./tiktok/x.md", f"{REL}\\",
]
SHAPES = [
    "tiktok/notes.md", "tiktok/2026-13-01-x.md", "tiktok/2026-02-30-x.md", "tiktok/0000-01-01-x.md",
    "tiktok/2026-11-02-.md", "tiktok/2026-11-02-x.txt", "tiktok/2026-11-02-x", "vimeo/2026-11-02-x.md",
    "tiktok/sub/2026-11-02-x.md", "2026-11-02-x.md", "tiktok/2026-11-02-x y.md", "tiktok/2026-11-02-é.md",
    "tiktok/２０２６-11-02-x.md", "TikTok/2026-11-02-x.md", "tiktok/2026-11-02-x.md ", "tiktok/2026-11-02-x.md\n",
    "tiktok/2026-1-2-x.md", "tiktok/26-11-02-x.md", "tiktok/2026-11-02x.md", "tiktok/ 2026-11-02-x.md",
    "tiktok/2026-11-02-x.md.", "tiktok/2026-11-02-x.MD",
]


@pytest.mark.parametrize("rel", ESCAPES)
def test_rel_outside_repo_refused(rel, tmp_path):
    assert check_note(rel, good()) == [ESCAPE]  # one problem, nothing else is looked at
    (tmp_path / "tiktok").mkdir()
    (tmp_path / REL).write_text(good(), encoding="utf-8", newline="\n")  # a real note a loose path might reach
    assert check_file(tmp_path, rel) == [ESCAPE]


@pytest.mark.parametrize("rel", SHAPES)
def test_a_path_of_the_wrong_shape_is_one_problem_and_the_note_is_still_checked(rel):
    assert check_note(rel, good()) == [SHAPE]
    assert check_note(rel, change(good(), "summary", None)) == [SHAPE, "summary is required"]


def make_link(link: Path, target: Path) -> bool:
    """A junction (needs no rights on Windows), else a directory symlink; False when neither can be made."""
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
    if made.returncode == 0:
        return True
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        return False
    return True


def test_a_junction_or_link_out_of_the_repo_is_refused_for_the_file_and_the_command(tmp_path, capsys):
    repo, outside = tmp_path / "repo", tmp_path / "outside"
    repo.mkdir()
    outside.mkdir()
    (outside / NAME).write_text(good(), encoding="utf-8", newline="\n")
    if not make_link(repo / "tiktok", outside):
        pytest.skip("neither a junction nor a symbolic link could be made here")
    assert (repo / REL).is_file()  # the note really is reachable through the link
    assert check_file(repo, REL) == [ESCAPE]
    assert main(["--root", str(repo), REL]) == 2
    assert capsys.readouterr().err == f"{REL} must be a path inside the transcripts repo\n"


def test_a_link_to_a_file_outside_the_repo_is_refused(tmp_path):
    repo, outside = tmp_path / "repo", tmp_path / "outside.md"
    (repo / "tiktok").mkdir(parents=True)
    outside.write_text(good(), encoding="utf-8", newline="\n")
    try:
        os.symlink(outside, repo / REL)
    except OSError:
        pytest.skip("a file symbolic link needs a right this account does not have")
    assert check_file(repo, REL) == [ESCAPE]


def test_a_link_that_stays_inside_the_repo_is_fine(tmp_path):
    repo = tmp_path / "repo"
    (repo / "real").mkdir(parents=True)
    (repo / "real" / NAME).write_text(good(), encoding="utf-8", newline="\n")
    if not make_link(repo / "tiktok", repo / "real"):
        pytest.skip("neither a junction nor a symbolic link could be made here")
    assert check_file(repo, REL) == []


def test_check_file_says_why_a_note_cannot_be_read(tmp_path, monkeypatch):
    (tmp_path / "tiktok").mkdir()
    assert check_file(tmp_path, REL) == ["the note was not found"]
    (tmp_path / "tiktok" / NAME).mkdir()  # a folder where the note should be
    assert check_file(tmp_path, REL) == ["the note was not found"]
    (tmp_path / "tiktok" / NAME).rmdir()
    note = tmp_path / REL
    note.write_bytes(b"---\ntitle: \xff\xfe\n---\n")
    assert check_file(tmp_path, REL) == ["the note is not UTF-8 text"]
    note.write_text(good(), encoding="utf-8-sig", newline="\n")
    assert check_file(tmp_path, REL) == []  # a byte-order mark is read past
    monkeypatch.setattr(Path, "read_bytes", lambda self: (_ for _ in ()).throw(PermissionError("locked")))
    assert check_file(tmp_path, REL) == ["the note could not be read"]


# -- front matter from strangers is data, never code ---------------------------------------------

RAN: list = []


def record(*args):
    RAN.append(args)
    return "done"


class Probe:
    def __new__(cls, *args):
        RAN.append(("new", args))
        return super().__new__(cls)


def payloads(tmp_path: Path):
    made = tmp_path / "made"
    return {
        "apply-os-mkdir": (f"x: !!python/object/apply:os.mkdir ['{made}']", lambda: made.exists()),
        "apply-a-function": (f"x: !!python/object/apply:{__name__}.record [seen]", lambda: bool(RAN)),
        "new-a-class": (f"x: !!python/object/new:{__name__}.Probe [seen]", lambda: bool(RAN)),
        "object-with-state": (f"x: !!python/object:{__name__}.Probe {{a: 1}}", lambda: bool(RAN)),
        "name": (f"x: !!python/name:{__name__}.record", lambda: False),
        "module": ("x: !!python/module:os", lambda: False),
    }


@pytest.fixture(autouse=True)
def forget_ran():
    RAN.clear()


@pytest.mark.parametrize("kind", ["apply-os-mkdir", "apply-a-function", "new-a-class", "object-with-state",
                                  "name", "module"])
def test_yaml_tags_and_aliases_refused_safely(kind, tmp_path):
    line, ran = payloads(tmp_path)[kind]
    text = change(good(), "creator", f"{line}\ncreator: fine")
    problems = check_note(REL, text)
    assert len(problems) == 1 and re.fullmatch(r"front matter is not valid YAML \(line \d+\)", problems[0]), problems
    assert not ran()  # nothing ran
    if kind.startswith(("apply", "new", "object")):
        # The control: the same line under an unsafe loader does run, so "nothing ran" above means something.
        yaml.load(line, Loader=yaml.UnsafeLoader)
        assert ran()


@pytest.mark.parametrize("loader", [yaml.Loader, yaml.UnsafeLoader])
def test_the_loader_is_what_stands_between_a_tag_and_the_run(loader, tmp_path, monkeypatch):
    """Mutation check: were the checker to use an unsafe loader, the payload would run and this test shows it."""
    line, ran = payloads(tmp_path)["apply-os-mkdir"]
    text = change(good(), "creator", f"{line}\ncreator: fine")
    monkeypatch.setattr(checker, "_LOADER", loader)
    check_note(REL, text)
    assert ran()


def test_the_checker_loads_with_a_safe_loader_only():
    assert checker._LOADER in (yaml.SafeLoader, getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    assert issubclass(checker._LOADER, yaml.constructor.SafeConstructor)
    assert not issubclass(checker._LOADER, yaml.constructor.FullConstructor)
    # The constructor a SafeLoader has builds plain data only: the Python tags are not in its table.
    assert not [tag for tag in checker._LOADER.yaml_constructors if tag and "python" in tag]
    assert checker._LOADER.yaml_constructors[None] == yaml.constructor.SafeConstructor.construct_undefined


def test_anchors_and_aliases_are_refused_before_anything_is_built():
    anchored = change(good(), "creator", 'creator: &c "Some Creator"')
    assert check_note(REL, anchored) == ["front matter must not use YAML anchors or aliases"]
    aliased = change(anchored, "title", "title: *c")
    assert check_note(REL, aliased) == ["front matter must not use YAML anchors or aliases"]
    assert check_note(REL, change(good(), "tags", "tags: &t [a]\nx: [*t, *t]")) == [
        "front matter must not use YAML anchors or aliases"]
    assert check_note(REL, change(good(), "creator", "creator: &c !!str x")) == [
        "front matter must not use YAML anchors or aliases"]  # an anchor on a tagged value, and the merge key:
    assert check_note(REL, change(good(), "creator", "base: &b {a: 1}\ncreator: {<<: *b}")) == [
        "front matter must not use YAML anchors or aliases"]


def bomb(depth: int = 9, width: int = 9) -> str:
    """The billion laughs: each level holds ``width`` copies of the level before, by alias."""
    lines = [f'a: &a [{",".join(["lol"] * width)}]']
    previous = "a"
    for name in "bcdefghijklmnop"[: depth - 1]:
        lines.append(f"{name}: &{name} [{','.join(f'*{previous}' for _ in range(width))}]")
        previous = name
    return "---\n" + "\n".join(lines) + "\n---\n"


def test_an_alias_bomb_is_refused_not_expanded():
    # The control: a small one really does multiply under the loader, so the large one would be a billion items.
    def leaves(value):
        return sum(leaves(item) for item in value) if isinstance(value, list) else 1

    small = yaml.load(front_block(bomb(4, 9)), Loader=checker._LOADER)
    assert leaves(small["a"]) == 9 and leaves(small["d"]) == 9 ** 4  # four lines of text, 6561 items
    text = bomb(9, 9)
    assert FRONT_MATTER_MAX > len(front_block(text))  # small enough to pass the length limit
    start = time.perf_counter()
    assert check_note(REL, text) == ["front matter must not use YAML anchors or aliases"]
    assert time.perf_counter() - start < 2


def test_deep_and_wide_front_matter_within_the_limit_finishes_quickly_and_does_not_crash():
    # Each is as large as the limit allows. Deeply nested brackets cost more than their size under PyYAML (reading
    # 32,000 levels takes seconds), so nesting past a few levels is refused before it is read.
    wide = "---\ntags: [" + ",".join(["a"] * 30000) + "]\n---\n"
    deep_flow = "---\nx: " + "[" * 32000 + "]" * 32000 + "\n---\n"
    deep_flow_map = "---\nx: " + "{a: " * 13000 + "1" + "}" * 13000 + "\n---\n"
    deep_block = "---\n" + "\n".join(" " * i + "- " for i in range(350)) + "\n---\n"
    many_keys = "---\n" + "a: 1\n" * 12000 + "---\n"
    for text in (wide, deep_flow, deep_flow_map, deep_block, many_keys):
        assert len(front_block(text)) <= FRONT_MATTER_MAX
        start = time.perf_counter()
        problems = check_note(REL, text)
        assert time.perf_counter() - start < 1
        assert problems and all(isinstance(problem, str) for problem in problems)


def test_nesting_deeper_than_the_tool_ever_writes_is_refused_at_that_line():
    def nested(levels: int) -> str:
        return "---\ntype: transcript\nx: " + "[" * levels + "]" * levels + "\n---\n"

    # the mapping itself is the first level, so ten levels are the mapping and nine brackets
    assert not [problem for problem in check_note(REL, nested(9)) if "valid YAML" in problem]
    assert check_note(REL, nested(10)) == ["front matter is not valid YAML (line 3)"]  # a line of the note file


# -- text that is not a note is a problem, not a crash -------------------------------------------


MANGLED = [
    "---\ntype: [unclosed\n---\n", "---\ntype: transcript\n\ttags: []\n---\n", "---\n\ttype: transcript\n---\n",
    "---\n---\n", "---", "---\n", "---\n---", "\x00\x01\x02\xff", "\x00", "---\n\x00\n---\n", "---\n\x07\n---\n",
    "---\ntype: \ud800\n---\n", "\ud800", "---\n: : :\n---\n", "---\n? [a]\n: b\n---\n", "---\n{a: b\n---\n",
    "---\n'unterminated\n---\n", "---\nkey: value: more\n---\n", "---\n- a\nb: c\n---\n", "---\n%YAML 1.1\n---\n",
    "---\n--- \nx: 1\n---\n", "---\nx: 1\n--- # two documents\ny: 2\n---\n", "---\nupdated: 2026-13-45\n---\n",
    "---\nupdated: 9999-12-31T23:59:59+99:00\n---\n", "---\nx: !!binary !!!\n---\n", "---\nx: !!int abc\n---\n",
    "---\nx: !!timestamp 2026-02-30\n---\n", "---\nx: !!set {a, b}\n---\n", "---\nx: !!omap [a]\n---\n",
    "---\nx: !!float .nan\n---\n", "---\nx: 1" + "0" * 5000 + "\n---\n", "---\n\ufeff\n---\n", "\ufeff\ufeff---\n---\n",
    "---\n" + "\u2028" * 5 + "\n---\n", "---\n\x85type: transcript\n---\n", "\r\r\r", "\n" * 100, "---\r\n---\r\n",
]


@pytest.mark.parametrize("text", MANGLED)
def test_unreadable_front_matter_is_a_problem_not_a_crash(text):
    problems = check_note(REL, text)
    assert problems and all(isinstance(problem, str) and problem for problem in problems)


def test_a_yaml_error_names_the_line_and_never_quotes_the_stranger():
    problems = check_note(REL, "---\ntype: transcript\ntags: [STRANGERTEXT\n---\n")
    assert len(problems) == 1 and re.fullmatch(r"front matter is not valid YAML \(line \d+\)", problems[0])
    assert "STRANGERTEXT" not in problems[0]
    # the line is the line of the note file: the front matter starts on line 2, under the first ``---``
    assert check_note(REL, "---\n: :\n---\n") == ["front matter is not valid YAML (line 2)"]
    assert check_note(REL, "---\nok: 1\n: :\n---\n") == ["front matter is not valid YAML (line 3)"]
    assert check_note(REL, "---\r\nok: 1\r\n\tbad: 2\r\n---\r\n") == ["front matter is not valid YAML (line 3)"]


def test_an_error_without_a_line_has_none():
    # A date that cannot exist fails while it is built, not while it is read, so there is no place to name.
    assert check_note(REL, "---\nupdated: 2026-13-45\n---\n") == ["front matter is not valid YAML"]


def test_a_note_cut_short_or_mangled_is_always_answered_and_never_repeats_the_text():
    rng = random.Random(20261118)
    original = test_note.render(test_note.make_info(), tags=["motion"])
    stranger = "ZZSTRANGERZZ"
    pieces = ["---", ":", "[", "]", "{", "}", "&a ", "*a", "!!python/object:os.system ", "\t", "\x00", "'", '"', "#",
             "\n", "- ", "? ", "%", stranger, "\ud800", "\ufeff", "\r", "é", "...", "<<: "]
    slowest = 0.0
    for _ in range(3000):
        text = original
        for _ in range(rng.randint(1, 4)):
            at = rng.randrange(len(text) + 1)
            kind = rng.randrange(4)
            if kind == 0:
                text = text[:at] + rng.choice(pieces) + text[at:]
            elif kind == 1:
                text = text[:at] + text[at + rng.randint(1, 30):]
            elif kind == 2:
                text = text[:at]
            else:
                text = text.replace(rng.choice(["\n", ":", "---", '"']), rng.choice(pieces), 1)
        rel = rng.choice([REL, "youtube/" + NAME, "tiktok/notes.md", "", "../x"])
        start = time.perf_counter()
        problems = check_note(rel, text)
        slowest = max(slowest, time.perf_counter() - start)
        assert isinstance(problems, list) and all(isinstance(p, str) and p for p in problems)
        assert not any(stranger in problem for problem in problems), problems
    assert slowest < 1.0, slowest


def test_any_text_at_all_is_answered_with_problems_and_never_raises():
    rng = random.Random(7)
    slowest = 0.0
    for _ in range(3000):
        length = rng.randint(0, 60)
        text = "".join(chr(rng.choice([rng.randrange(0x20), rng.randrange(0x80), rng.randrange(0x110000)]))
                       for _ in range(length))
        if rng.random() < 0.7:
            text = "---\n" + text + rng.choice(["\n---\n", "\n---", ""])
        rel = rng.choice([REL, "".join(chr(rng.randrange(0x110000)) for _ in range(rng.randint(0, 8)))])
        start = time.perf_counter()
        problems = check_note(rel, text)
        slowest = max(slowest, time.perf_counter() - start)
        assert problems and all(isinstance(problem, str) and problem for problem in problems)
    assert slowest < 1.0, slowest


def test_a_large_note_body_costs_nothing_extra():
    body = "[0:00] " + "word " * 4_000_000  # a very long transcript: only the front matter is read
    start = time.perf_counter()
    assert check_note(REL, good() + body) == []
    assert time.perf_counter() - start < 2


# -- the command ---------------------------------------------------------------------------------


def run_checker(*args, home: Path | None = None, **env):
    environment = {key: value for key, value in os.environ.items() if key not in ("PYTHONIOENCODING", "PYTHONUTF8")}
    environment["PYTHONPATH"] = SRC
    if home is not None:
        environment["STUDY_TRANSCRIBER_HOME"] = str(home)
        environment["USERPROFILE"] = str(home)  # so no run ever reads the real transcripts folder
    environment.update(env)
    done = subprocess.run([sys.executable, "-m", "study_transcriber.checker", *args], capture_output=True,
                          env=environment, cwd=home or Path.cwd(), timeout=60, stdin=subprocess.DEVNULL)
    # Windows ends printed lines with CRLF; the bytes are read as UTF-8 whatever the console would have used.
    return done.returncode, done.stdout.decode("utf-8").replace("\r\n", "\n"), done.stderr.decode("utf-8").replace("\r\n", "\n")


@pytest.fixture
def repo(tmp_path):
    folder = tmp_path / "transcripts"
    (folder / "tiktok").mkdir(parents=True)
    (folder / REL).write_text(good(), encoding="utf-8", newline="\n")
    return folder


def test_checker_module_exit_codes(tmp_path, repo):
    # 0: a note that passes prints nothing
    assert run_checker("--root", str(repo), REL, home=tmp_path) == (0, "", "")
    # 1: problems, one per line, each with the note's path
    bad = "tiktok/2026-10-29-bad-1.md"
    (repo / bad).write_text(change(change(good(), "summary", None), "url", 'url: "ftp://x"'), encoding="utf-8")
    assert run_checker("--root", str(repo), bad, home=tmp_path) == (
        1, f"{bad}: summary is required\n{bad}: url must start with http\n", "")
    # 1: a note that is not there
    missing = "tiktok/2026-10-29-none-1.md"
    assert run_checker("--root", str(repo), missing, home=tmp_path) == (1, f"{missing}: the note was not found\n", "")
    # 2: wrong usage
    for args in ([], [REL, REL], ["--root", str(repo)], ["--root", "--root", str(repo), REL],
                 ["--root", str(repo), "--root", str(repo), REL], ["--root", "-x", REL], ["-x", REL],
                 ["--root=" + str(repo), REL], ["--root", "", REL], ["--help"], ["--root", str(repo), REL, "-v"]):
        code, out, err = run_checker(*args, home=tmp_path)
        assert (code, out, err) == (2, "", USAGE + "\n"), args
    # 2: a root that is not a folder
    code, out, err = run_checker("--root", str(repo / REL), REL, home=tmp_path)
    assert (code, out, err) == (2, "", "--root must be an existing folder\n")
    code, out, err = run_checker("--root", str(tmp_path / "nowhere"), REL, home=tmp_path)
    assert (code, out, err) == (2, "", "--root must be an existing folder\n")
    # 2: a path that leaves the repo
    for rel in ("../x.md", "/x.md", "tiktok\\x.md", "C:x.md", "", f"tiktok/../{NAME}"):
        code, out, err = run_checker("--root", str(repo), rel, home=tmp_path)
        assert (code, out, err) == (2, "", f"{rel} must be a path inside the transcripts repo\n"), rel


def test_checker_module_reads_the_repo_from_the_settings_file(tmp_path, repo):
    home = tmp_path / "home"
    home.mkdir()
    (home / "settings.env").write_text(f"TRANSCRIPTS_PATH={repo}\n", encoding="utf-8")
    assert run_checker(REL, home=home) == (0, "", "")
    (home / "settings.env").write_text("HUB_PATH=D:\\notes\n", encoding="utf-8")
    assert run_checker(REL, home=home) == (
        2, "", "settings.env line 1 has HUB_PATH, which is no longer used: the tool checks notes itself now. "
               "Remove that line.\n")
    (home / "settings.env").write_text("NOT A SETTING\n", encoding="utf-8")
    assert run_checker(REL, home=home)[0] == 2
    # --root is used as it is: the settings file is not even read.
    assert run_checker("--root", str(repo), REL, home=home) == (0, "", "")


def test_checker_module_prints_utf8_whatever_the_console_uses(tmp_path, repo):
    rel = "tiktok/2026-10-29-é-1.md"
    code, out, err = run_checker("--root", str(repo), rel, home=tmp_path)
    assert (code, out, err) == (1, f"{rel}: the note was not found\n", "")


def test_main_in_process_returns_the_codes(repo, capsys):
    assert main(["--root", str(repo), REL]) == 0
    assert capsys.readouterr().out == ""
    assert main(["--root", str(repo), "tiktok/2026-10-29-none-1.md"]) == 1
    assert main([]) == 2
    assert capsys.readouterr().err == USAGE + "\n"
