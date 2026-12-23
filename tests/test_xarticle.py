"""X Articles: the two address shapes, and X's answer read into pieces. Every article here is made up; only the shape
of the answer is X's."""

import copy

import pytest

from transcript_shelf import xarticle
from transcript_shelf.xarticle import Article, Piece, XArticleError, read_article

PID = "1234567890123"
NOV_30_2026 = 1795996800


def block(kind="unstyled", text="MU words", keys=()):
    return {"key": "mu", "type": kind, "text": text, "inline_style_ranges": [],
            "entity_ranges": [{"key": key, "offset": 0, "length": 1} for key in keys]}


def entity(key, kind, **data):
    """An entry of X's entity map: the map's key is a string, the block's reference to it a number."""
    return {"key": str(key), "value": {"type": kind, "data": data}}


def answer(blocks=None, entities=(), *, rest_id=PID, title="MU a made-up title", name="MU Author", posted=NOV_30_2026,
           deeper=False):
    post = {
        "__typename": "Tweet",
        "core": {"user_results": {"result": {"core": {"name": name, "screen_name": "mu_author"}}}},
        "article": {"article_results": {"result": {
            "title": title,
            "plain_text": "MU the plain text, which holds no code and is never read",
            "content_state": {"blocks": [block()] if blocks is None else blocks, "entity_map": list(entities)},
            "metadata": {"first_published_at_secs": posted},
        }}},
    }
    result = {"__typename": "TweetWithVisibilityResults", "tweet": post} if deeper else post
    return {"data": {"tweet_result_by_rest_id": {"rest_id": rest_id, "result": result}}}


def read(blocks=None, entities=(), **changes) -> Article:
    return read_article(answer(blocks, entities, **changes), PID)


def pieces(blocks, entities=()):
    return [(piece.kind, piece.text) for piece in read(blocks, entities).pieces]


def code_of(markdown):
    return pieces([block("atomic", " ", [0])], [entity(0, "MARKDOWN", markdown=markdown)])


# -- the two address shapes --------------------------------------------------------------------------------------


@pytest.mark.parametrize("url", [
    f"https://x.com/mu_author/article/{PID}",
    f"http://x.com/mu_author/article/{PID}",
    f"https://www.x.com/mu_author/article/{PID}",
    f"https://mobile.twitter.com/mu_author/article/{PID}",
    f"https://twitter.com/mu_author/article/{PID}?s=20&t=abc",
    f"HTTPS://X.COM/MU_Author/Article/{PID}",
    f"https://x.com/mu_author/article/{PID}/",
    f"https://x.com/mu_author/article/{PID}/media/1",
    f"https://x.com/mu_author/article/{PID}#top",
    f"https://x.com/i_am/article/{PID}",
])
def test_the_two_address_shapes(url):
    assert xarticle.post_id(url) == PID
    assert xarticle.is_entity_link(url) is False


@pytest.mark.parametrize("url", [
    f"https://x.com/i/article/{PID}",
    f"http://www.twitter.com/i/article/{PID}?s=20",
    f"https://mobile.x.com/I/Article/{PID}/",
])
def test_the_i_article_shape_is_its_own(url):
    assert xarticle.is_entity_link(url) is True
    assert xarticle.post_id(url) is None


@pytest.mark.parametrize("url", [
    f"https://x.com.evil.example/mu/article/{PID}",
    f"https://evilx.com/mu/article/{PID}",
    f"https://x.com:443/mu/article/{PID}",
    f"https://mu@x.com/mu/article/{PID}",
    f"https://evil.example/?u=https://x.com/mu/article/{PID}",
    f"ftp://x.com/mu/article/{PID}",
    f"x.com/mu/article/{PID}",
    f"https://x.com/mu/status/{PID}",
    f"https://x.com/mu/articles/{PID}",
    "https://x.com/mu/article/",
    "https://x.com/mu/article/12a",
    "https://x.com/mu/article/１２３",  # full-width digits
    "https://x.com/mu/article/١٢٣",
    f"https://x.com/article/{PID}",
    f"https://x.com/a/b/article/{PID}",
    f"https://x.com/mu/article/{PID} and words",
    f"https://x.com/i/web/article/{PID}",
    "",
])
def test_look_alike_addresses_are_neither_shape(url):
    assert xarticle.post_id(url) is None
    assert xarticle.is_entity_link(url) is False


# -- the pieces --------------------------------------------------------------------------------------------------


def test_every_block_type_becomes_its_piece_in_order():
    article = read([
        block("header-one", "MU big part"),
        block("unstyled", "MU first line\nMU second line\n\n  MU   third  "),
        block("header-two", "MU small\npart"),
        block("header-three", "MU smaller part"),
        block("unordered-list-item", "MU a bullet\nover two lines"),
        block("ordered-list-item", "MU a number"),
        block("blockquote", "MU quoted\nMU quoted too"),
        block("unstyled", ""),
        block("atomic", "MU x^2 + y^2"),
        block("MU-new-kind", "MU words of a new kind"),
    ])
    assert [(p.kind, p.text) for p in article.pieces] == [
        ("heading", "MU big part"),
        ("text", "MU first line"),
        ("text", "MU second line"),
        ("text", "MU third"),
        ("subheading", "MU small part"),
        ("subheading", "MU smaller part"),
        ("bullet", "MU a bullet over two lines"),
        ("number", "MU a number"),
        ("quote", "MU quoted"),
        ("quote", "MU quoted too"),
        ("text", "MU x^2 + y^2"),
        ("text", "MU words of a new kind"),
    ]
    assert article == Article("MU a made-up title", "MU Author", "November 30, 2026", article.pieces, False)


def test_code_comes_from_the_markdown_entity_without_its_fence():
    assert code_of("```python\nx = 1\n\ty = 2\n```") == [("code", "x = 1\n    y = 2")]
    assert code_of("\n\n~~~\nMU tilde\n~~~\n\n") == [("code", "MU tilde")]
    assert code_of("````\n```\ninner\n```\n````") == [("code", "```\ninner\n```")]
    assert code_of("```js\r\n\r\none\r\n\x00\x1btwo\rthree\u2028four\r\n\r\n```") == [("code", "one\ntwo\nthree\nfour")]
    assert code_of("plain\n    indented  \n") == [("code", "plain\n    indented  ")]
    empty = [entity(0, "MARKDOWN", markdown="```\n```")]  # nothing inside: nothing to keep
    assert pieces([block(), block("atomic", " ", [0])], empty) == [("text", "MU words")]


def test_a_table_and_two_fences_in_one_entity_stay_as_typed():
    table = "| a | b |\n|---|---|\n| 1 | 2 |"
    two = "```\nMU one\n```\n\n```\nMU two\n```"
    mismatched = "```\nMU open\n~~~"
    for markdown in (table, two, mismatched):
        assert code_of(markdown) == [("code", markdown)]


def test_pictures_posts_and_dividers_are_left_out_and_captions_kept():
    entities = [
        entity(0, "MEDIA", media_items=[{"media_id": "1"}], caption="MU a picture\nof a thing"),
        entity(1, "MEDIA", media_items=[]),
        entity(2, "TWEET", tweet_id="99"),
        entity(3, "DIVIDER"),
        entity(4, "LINK", url="https://mu.invalid/"),
        entity(5, "TWEMOJI", url="https://mu.invalid/e.svg"),
        entity(6, "MEDIA", caption="   "),
    ]
    article = read([block("unstyled", "MU before"), *(block("atomic", " ", [key]) for key in range(7)),
                    block("unstyled", "MU a link here", [4])], entities)
    assert [(p.kind, p.text) for p in article.pieces] == [
        ("text", "MU before"), ("text", "Caption: MU a picture of a thing"), ("text", "MU a link here")]
    assert article.incomplete is False


@pytest.mark.parametrize("odd, entities", [
    (block("atomic", " "), []),
    (block("MU-new-kind", ""), []),
    (block("atomic", " ", [0]), [entity(0, "MU-NEW", thing="MU")]),
    (block("atomic", " ", [7]), [entity(0, "DIVIDER")]),
    (block("unstyled", "", [0]), [entity(0, "LATEX")]),
    (block("unstyled", "MU words", [7]), []),
    (block("atomic", " ", [0]), [entity(0, "MARKDOWN", markdown=5)]),
    (block("atomic", " ", [0]), [entity(0, "MARKDOWN")]),
    (block("atomic", " ", [0]), [entity(0, "MEDIA", caption=["MU"])]),
])
def test_a_part_of_an_unknown_kind_is_said(odd, entities):
    assert read([block(), odd], entities).incomplete is True


@pytest.mark.parametrize("quiet, entities", [
    (block("unstyled", ""), []),
    (block("unstyled", "   "), []),
    (block("header-two", ""), []),
    (block("unordered-list-item", ""), []),
    (block("atomic", " ", [0]), [entity(0, "DIVIDER")]),
    (block("atomic", " ", [0]), [entity(0, "TWEET", tweet_id="9")]),
    (block("unstyled", "MU words", [0]), [entity(0, "MU-NEW")]),  # the words are there, whatever decorates them
])
def test_an_empty_line_and_the_left_out_parts_say_nothing(quiet, entities):
    assert read([block(), quiet], entities).incomplete is False


def test_a_block_with_words_and_code_gives_both():
    both = [entity(0, "MARKDOWN", markdown="```\nx = 1\n```")]
    assert pieces([block("unstyled", "MU words", [0, 0])], both) == [("text", "MU words"), ("code", "x = 1")]
    assert pieces([block("atomic", "MU words", [0])], both) == [("text", "MU words"), ("code", "x = 1")]


def test_an_answer_one_level_deeper_is_read():
    article = read(deeper=True)
    assert article.pieces == (Piece("text", "MU words"),)
    assert (article.title, article.author) == ("MU a made-up title", "MU Author")


def test_an_article_over_the_limit_is_refused_not_cut():
    whole = "m" * 300_000
    assert read([block("unstyled", whole)]).pieces == (Piece("text", whole),)
    for blocks, entities in (
        ([block("unstyled", whole + "m")], []),
        ([block("unstyled", whole), block("unstyled", "m")], []),
        ([block("atomic", " ", [0])] * 2000, [entity(0, "MARKDOWN", markdown="m" * 200_000)]),
    ):
        with pytest.raises(XArticleError):
            read(blocks, entities)


@pytest.mark.parametrize("held", [
    entity(0, "MARKDOWN", markdown="\n" * 50), entity(0, "MARKDOWN", markdown="```\n\n\n```"), entity(0, "MARKDOWN", markdown="m"),
    entity(0, "MEDIA", caption=" " * 50), entity(0, "MEDIA", caption="m"),
])
def test_an_entity_many_blocks_name_is_read_once(held, monkeypatch):
    """An entity that comes out empty never reaches the limit, so reading it again for each block could hold the line up
    for hours."""
    calls = []
    for name in ("clean_code", "clean_line"):
        real = getattr(xarticle, name)
        monkeypatch.setattr(xarticle, name, lambda text, real=real: calls.append(text) or real(text))
    made = {}
    for count in (1, 500):
        calls.clear()
        made[count] = read([block()] + [block("atomic", "", [0])] * count, [held]).pieces[1:]
        reads = [text for text in calls if text and not text.startswith("MU")]  # the block's own words are read each time
        assert 1 <= len(reads) <= 2, count  # code is cleaned a second time once its fence is off
    assert made[500] == made[1] * 500


@pytest.mark.parametrize("blocks", [[], [block("unstyled", "")], [block("atomic", " ", [0])]])
def test_an_article_with_nothing_to_keep_is_refused(blocks):
    with pytest.raises(XArticleError):
        read(blocks, [entity(0, "DIVIDER")])


@pytest.mark.parametrize("rest_id", ["999", "", None, int(PID), PID + "4"])
def test_an_answer_for_another_post_is_refused(rest_id):
    with pytest.raises(XArticleError):
        read(rest_id=rest_id)


# -- odd answers -------------------------------------------------------------------------------------------------


def paths(value, here=()):
    """Every place in the answer: the keys and indexes that lead to it."""
    yield here
    items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for key, item in items:
        yield from paths(item, (*here, key))


def changed(value, path, odd):
    if not path:
        return odd
    out = copy.deepcopy(value)
    at = out
    for key in path[:-1]:
        at = at[key]
    if odd == "<gone>":
        del at[path[-1]]
    else:
        at[path[-1]] = odd
    return out


def test_odd_answers_raise_only_the_modules_own_error():
    good = answer([block("unstyled", "MU words", [0]), block("atomic", " ", [1])],
                  [entity(0, "MARKDOWN", markdown="x"), entity(1, "MEDIA", caption="MU")])
    holder = ("data", "tweet_result_by_rest_id")
    article = (*holder, "result", "article", "article_results", "result")
    needed = [(), ("data",), holder,(*holder, "rest_id"), (*holder, "result"), (*holder, "result", "article"),
              article[:-1], article, (*article, "content_state"), (*article, "content_state", "blocks")]
    tried = 0
    for path in paths(good):
        for odd in ("<gone>", None, 5, -1, 1.5, True, "MU", [], {}, [None], {"MU": 1}):
            if odd == "<gone>" and not path:
                continue
            try:
                result = read_article(changed(good, path, odd), PID)
            except XArticleError as error:
                assert "MU" not in str(error)  # fixed words, never X's text
            else:
                assert isinstance(result, Article)
                assert path not in needed, (path, odd)
            tried += 1
    assert tried > 300


@pytest.mark.parametrize("bad", [
    "MU not a block",
    {"type": "unstyled", "text": 5, "entity_ranges": []},
    {"type": "unstyled", "entity_ranges": []},
    {"type": "unstyled", "text": "MU", "entity_ranges": "MU"},
])
def test_a_block_that_cannot_be_read_refuses_the_article(bad):
    """Its words would be missing, so the article is not saved without them."""
    with pytest.raises(XArticleError):
        read([block(), bad])


# -- title, author and day ---------------------------------------------------------------------------------------


def test_title_author_and_day_fallbacks():
    assert read(title="  MU\ntitle\x00 ").title == "MU title"
    assert read(title="").title == "X Article by MU Author"
    assert read(title=None).title == "X Article by MU Author"
    assert read(title="", name="").title == "X Article"
    assert read(title="t" * 400).title == "t" * 300
    assert read(name="a" * 400).author == "a" * 200
    assert read(name=5).author == ""
    assert read(posted=0 + 1).posted == "January 1, 1970"
    assert read(posted=NOV_30_2026 + 86399).posted == "November 30, 2026"
    for odd in (None, "1795996800", True, 0, -5, 10**30, 4_102_444_800, 1.5, float("nan")):
        assert read(posted=odd).posted == "", odd
