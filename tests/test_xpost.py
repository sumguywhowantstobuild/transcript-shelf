"""Written X posts: the status id of a link, the oEmbed address, and the post's words read out of the embed's html.

The embed's answer comes from a stranger's site and holds a stranger's text, so the reader keeps text nodes only, and
only those of the post's own blockquote. The recorded answers here are made up (shaped like the one real answer the
session read, with a made-up author, words, date and id); no test reaches the internet.
"""

import base64
import json
import random
import string
import time
from urllib.parse import parse_qs, urlsplit

import pytest

from transcript_shelf.net import NetError
from transcript_shelf.xpost import (
    DUMP_LINE_MAX, HTML_MAX, TEXT_MAX, XPost, XPostError, fetch_post, looks_cut, oembed_url, post_title, status_id,
    whole_text,
)

SID = "1234567890123"
LINK = f"https://x.com/pennyfield/status/{SID}"
WORDS = "testing my little notebook"
EMBED_HTML = ('<blockquote class="twitter-tweet" data-dnt="true"><p lang="en" dir="ltr">' + WORDS + "</p>"
              f'&mdash; pennyfield (@pennyfield) <a href="https://x.com/pennyfield/status/{SID}?ref_src=twsrc%5Etfw">'
              "June 9, 2031</a></blockquote>\n\n")


def answer(html=EMBED_HTML, **changes) -> dict:
    fields = {"url": LINK, "author_name": "pennyfield", "author_url": "https://x.com/pennyfield", "html": html,
              "width": 550, "height": None, "type": "rich", "cache_age": "3153600000", "provider_name": "Twitter",
              "provider_url": "https://twitter.com", "version": "1.0"}
    fields.update(changes)
    return fields


def reading(html) -> XPost:
    """The post read from ``html``; html that has no blockquote of its own is put inside one first."""
    if "<blockquote" not in html:
        html = "<blockquote>" + html + "</blockquote>"
    return fetch_post(LINK, lambda url: answer(html))


# -- the status id --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("url, wanted", [
    (f"https://x.com/pennyfield/status/{SID}", SID),
    (f"https://twitter.com/pennyfield/status/{SID}", SID),
    (f"https://www.x.com/pennyfield/status/{SID}", SID),
    (f"https://www.twitter.com/pennyfield/status/{SID}", SID),
    (f"https://mobile.twitter.com/pennyfield/status/{SID}", SID),
    (f"https://mobile.x.com/pennyfield/status/{SID}", SID),
    (f"HTTPS://X.COM/Pennyfield/Status/{SID}", SID),
    (f"http://x.com/pennyfield/status/{SID}", SID),
    (f"https://x.com/i/web/status/{SID}", SID),
    (f"https://x.com/i/status/{SID}", SID),
    (f"https://x.com/pennyfield/status/{SID}/photo/1", SID),
    (f"https://x.com/pennyfield/status/{SID}?s=20", SID),
    (f"https://x.com/pennyfield/status/{SID}?s=20&t=abc", SID),
    (f"https://x.com/pennyfield/status/{SID}#top", SID),
    (f"https://x.com/pennyfield/status/{SID}/", SID),
    ("https://x.com/a_b_1/status/007", "007"),
    (f"https://x.com/pennyfield/status/{SID}/../..", SID),  # nothing after the digits is read
    (f"https://x.com/web/status/{SID}", SID),  # "web" is a name here: /<name>/status/<digits>
])
def test_status_id_of_an_x_status_link(url, wanted):
    assert status_id(url) == wanted


@pytest.mark.parametrize("url", [
    "https://t.co/AbCdEf",
    "https://x.com/pennyfield",
    "https://x.com/pennyfield/status/",
    "https://x.com/pennyfield/status/abc",
    f"https://x.com/pennyfield/status/{SID}abc",
    "https://x.com/pennyfield/status/-20",
    f"https://x.com/pennyfield/likes/{SID}",
    f"https://x.com/a/b/status/{SID}",
    f"https://x.com/i/web/other/status/{SID}",
    f"https://x.com.evil.example/pennyfield/status/{SID}",
    f"https://evilx.com/pennyfield/status/{SID}",
    f"https://notx.com/pennyfield/status/{SID}",
    f"https://x.com@evil.example/pennyfield/status/{SID}",
    f"https://evil.example/x.com/pennyfield/status/{SID}",
    f"https://evil.example/?u=https://x.com/pennyfield/status/{SID}",
    f"https://example.com/pennyfield/status/{SID}",
    f"https://api.x.com/pennyfield/status/{SID}",
    f"https://x.com:8443/pennyfield/status/{SID}",
    f"https://x.com/penny field/status/{SID}",
    f"ftp://x.com/pennyfield/status/{SID}",
    f"x.com/pennyfield/status/{SID}",
    f"javascript:https://x.com/pennyfield/status/{SID}",
    "https://x.com/pennyfield/status/٢٠",  # Arabic-Indic digits are not digits here
    f"https://x.com/pennyfield/status/{SID} trailing",
    f"https://x.com/pennyfield/status/{SID}\nhttps://x.com/pennyfield/status/{SID}",
    "",
    "not a link",
])
def test_status_id_refuses_everything_else(url):
    assert status_id(url) is None


def test_status_id_never_fails_and_answers_with_digits_or_nothing():
    rng = random.Random(7)
    alphabet = string.ascii_letters + string.digits + "/:.?#&=@%-_ \n٢"
    seen = set()
    for round_ in range(3000):
        if round_ % 2:  # a link that is valid, damaged in one place
            chars = list(f"https://www.twitter.com/pennyfield/status/{SID}?s=1")
            at = rng.randrange(len(chars) + 1)
            chars[at : at + rng.randint(0, 2)] = rng.choices(alphabet, k=rng.randint(0, 2))
            candidate = "".join(chars)
        else:
            candidate = "".join(rng.choices(["https://", "x.com", "twitter.com", "/status/", "/i/web", "/pennyfield",
                                             "20", "?s=1", "#", "@"] + list(alphabet), k=rng.randint(0, 14)))
        found = status_id(candidate)
        assert found is None or (found.isascii() and found.isdigit())
        seen.add(found is None)
    assert seen == {True, False}  # the generator reached both kinds of answer


def test_status_id_fuzz_many_passing_links_and_the_slowest_is_fast():
    rng = random.Random(11)
    slowest = 0.0
    checked = 0
    for _ in range(2000):
        host = rng.choice(["x.com", "twitter.com", "www.x.com", "www.twitter.com", "mobile.twitter.com", "mobile.x.com"])
        name = "".join(rng.choices(string.ascii_letters + string.digits + "_", k=rng.randint(1, 15)))
        digits = "".join(rng.choices(string.digits, k=rng.randint(1, 25)))
        tail = rng.choice(["", "/", "/photo/1", "?s=20", "?s=20&t=" + "a" * rng.randint(0, 1500), "#" + "b" * 300, "/video/2"])
        mid = rng.choice([name + "/status/", "i/web/status/"])
        url = f"https://{host}/{mid}{digits}{tail}"
        began = time.perf_counter()
        found = status_id(url)
        slowest = max(slowest, time.perf_counter() - began)
        assert found == digits, url
        checked += 1
    assert checked == 2000
    assert slowest < 0.05, slowest


@pytest.mark.parametrize("url", [
    "https://x.com/" + "a" * 2000 + "/status/" + "1" * 30,
    "https://x.com/" + "/" * 2000,
    "https://x.com/pennyfield/status/" + "1" * 2000 + "x",
    "https://x.com/i/web/" * 100 + "status/1",
    "https://" + "x.com." * 300 + "/status/1",
])
def test_status_id_is_quick_on_hostile_long_input(url):
    began = time.perf_counter()
    status_id(url)
    assert time.perf_counter() - began < 0.05


# -- the embed address ----------------------------------------------------------------------------------------


def test_oembed_url_is_the_clean_link_encoded_whole():
    url = oembed_url(f"https://twitter.com/pennyfield/status/{SID}?s=20&t=abc#top")
    assert url == (f"https://publish.x.com/oembed?url=https%3A%2F%2Ftwitter.com%2Fpennyfield%2Fstatus%2F{SID}"
                   "&omit_script=1&dnt=true")
    parts = urlsplit(url)
    assert (parts.scheme, parts.netloc, parts.path) == ("https", "publish.x.com", "/oembed")
    assert parse_qs(parts.query) == {"url": [f"https://twitter.com/pennyfield/status/{SID}"], "omit_script": ["1"],
                                     "dnt": ["true"]}


def test_oembed_url_cannot_add_a_second_parameter_from_the_link():
    url = oembed_url(f"{LINK}?x=1&url=https://evil.example/&omit_script=0")
    assert parse_qs(urlsplit(url).query) == {"url": [LINK], "omit_script": ["1"], "dnt": ["true"]}


# -- reading the embed ----------------------------------------------------------------------------------------


def test_text_from_html_only():
    asked = []

    def get(url):
        asked.append(url)
        return answer()

    post = fetch_post(LINK, get)
    assert post == XPost(WORDS, "pennyfield", "https://x.com/pennyfield", "June 9, 2031")
    assert asked == [oembed_url(LINK)]
    assert not any(char in post.text + post.author + post.posted for char in "<>")


def test_the_default_get_is_the_net_modules_get_json():
    import inspect

    from transcript_shelf import net
    assert inspect.signature(fetch_post).parameters["get"].default is net.get_json


def test_markup_and_script_never_kept():
    html = ('<blockquote class="twitter-tweet"><p lang="en">Hello <b>bold</b> <script>alert(document.cookie)</script>'
            '<style>p { color: red }</style><!-- hidden words --><img src="https://evil.example/p.png" alt="ALT TEXT">'
            ' world <a href="https://t.co/abc" onclick="steal()">pic.x.com/abc</a></p>'
            '<script>top.location="https://evil.example"</script>&mdash; pennyfield (@pennyfield) '
            f'<a href="https://x.com/pennyfield/status/{SID}">June 9, 2031</a></blockquote>'
            '<script async src="https://platform.x.com/widgets.js"></script>')
    post = reading(html)
    assert post.text == "Hello bold world pic.x.com/abc"
    assert post.posted == "June 9, 2031"
    for kept in (post.text, post.author, post.author_url, post.posted):
        for never in ("<", ">", "alert", "cookie", "hidden", "evil", "ALT TEXT", "href", "onclick", "steal",
                      "color", "widgets", "top.location"):
            assert never not in kept, (never, kept)


def test_a_link_is_its_visible_text_and_its_address_is_dropped():
    post = reading('<p>read <a href="https://t.co/x">this thread</a> and <a href="https://evil.example">here</a>.</p>')
    assert post.text == "read this thread and here."
    assert "t.co" not in post.text and "evil" not in post.text


def test_br_is_a_line_break_and_each_p_is_a_line():
    post = reading("<blockquote><p>one<br>two<br/>three<BR />four</p><p>five</p></blockquote>")
    assert post.text == "one\ntwo\nthree\nfour\nfive"


def test_a_blank_line_between_two_lines_is_kept_in_the_text():
    assert reading("<p>one<br><br>two</p>").text == "one\n\ntwo"


def test_text_outside_every_p_is_not_the_post():
    post = reading("before <p>the words</p> &mdash; pennyfield (@pennyfield) after")
    assert post.text == "the words"


def test_a_p_that_is_never_closed_still_gives_its_words_and_a_new_p_ends_the_last():
    assert reading("<p>words with no end").text == "words with no end"
    assert reading("<p>first<p>second</p>").text == "first\nsecond"


def test_character_references_become_their_characters_once():
    post = reading("<p>fish &amp; chips &lt;b&gt;not bold&lt;/b&gt; &#39;q&#39; &copy; caf&eacute; &amp;lt;</p>")
    assert post.text == "fish & chips <b>not bold</b> 'q' © café &lt;"


def test_whitespace_in_the_html_is_a_space_and_controls_are_dropped():
    post = reading("<p>a\n   b\t\tc\x00d\x07e f</p>")
    assert post.text == "a b cde f"


def test_the_posted_text_is_the_last_link_after_the_last_p():
    html = ('<blockquote><p>see <a href="https://t.co/1">#tag</a></p>&mdash; pennyfield (@pennyfield) '
            f'<a href="https://x.com/pennyfield">profile</a> <a href="https://x.com/pennyfield/status/{SID}">June 9, 2031</a>'
            "</blockquote>")
    assert reading(html).posted == "June 9, 2031"


def test_a_link_inside_the_p_is_never_the_posted_text():
    post = reading('<blockquote><p>see <a href="https://t.co/1">#tag</a></p>&mdash; pennyfield (@pennyfield)</blockquote>')
    assert post.posted == ""


def test_posted_is_the_links_text_with_inner_markup_dropped():
    post = reading('<p>x</p><a href="u"><span>June</span> <b>9</b></a>')
    assert post.posted == "June 9"


def test_posted_is_empty_when_there_is_no_link():
    assert reading("<p>words</p>&mdash; pennyfield").posted == ""


def test_the_posted_text_is_cleaned_to_one_line():
    assert reading("<p>x</p><a>June\n9,  2031\x00</a>").posted == "June 9, 2031"


def test_the_author_is_cleaned_to_one_line_and_may_be_missing():
    assert fetch_post(LINK, lambda url: answer(author_name="  Pen\nny\x00  ")).author == "Pen ny"
    assert fetch_post(LINK, lambda url: {"html": EMBED_HTML}).author == ""
    for wrong in (None, 5, ["pennyfield"], {"a": 1}):
        assert fetch_post(LINK, lambda url: answer(author_name=wrong)).author == ""


@pytest.mark.parametrize("given, kept", [
    ("https://x.com/pennyfield", "https://x.com/pennyfield"),
    ("https://twitter.com/pennyfield", "https://twitter.com/pennyfield"),
    ("http://x.com/pennyfield", ""),
    ("https://x.com", ""),
    ("https://x.com.evil.example/pennyfield", ""),
    ("https://x.com@evil.example/pennyfield", ""),
    ("https://evil.example/https://x.com/", ""),
    ("javascript:alert(1)", ""),
    ("", ""),
    (None, ""),
    (5, ""),
])
def test_the_author_link_is_kept_only_for_x_and_twitter(given, kept):
    assert fetch_post(LINK, lambda url: answer(author_url=given)).author_url == kept


def test_a_missing_author_link_is_empty():
    reply = answer()
    del reply["author_url"]
    assert fetch_post(LINK, lambda url: reply).author_url == ""


def test_the_text_is_cut_at_25000_characters():
    post = reading("<p>" + "a" * 30000 + "</p>")
    assert len(post.text) == 25000 and set(post.text) == {"a"}
    assert len(reading("<p>" + "a" * 25000 + "</p>").text) == 25000


def test_a_post_with_only_an_author_is_still_a_post():
    post = reading("<blockquote>&mdash; pennyfield (@pennyfield)</blockquote>")
    assert (post.text, post.author) == ("", "pennyfield")


# -- only the post's own blockquote ---------------------------------------------------------------------------


def test_only_the_first_blockquote_is_the_post():
    html = ("<p>a paragraph before</p><a href='u'>a link before</a>"
            f'<blockquote class="twitter-tweet"><p>{WORDS}</p>&mdash; pennyfield <a href="x">June 9, 2031</a></blockquote>'
            "<p>a paragraph after</p><a href='v'>a link after</a>"
            "<blockquote><p>someone else's words</p><a href='w'>Jan 1, 2000</a></blockquote>"
            "<p>and more after</p>")
    post = reading(html)
    assert post == XPost(WORDS, "pennyfield", "https://x.com/pennyfield", "June 9, 2031")


def test_text_and_links_outside_the_blockquote_are_ignored_even_when_it_has_none_of_its_own():
    post = reading("<p>before</p><blockquote>&mdash; pennyfield</blockquote><p>after</p><a>after link</a>")
    assert (post.text, post.posted, post.author) == ("", "", "pennyfield")


def test_a_second_blockquote_never_adds_words_or_changes_the_date():
    html = ("<blockquote><p>first post</p><a>Mar 3, 2031</a></blockquote>"
            "<blockquote><p>second post</p><a>Apr 4, 2031</a></blockquote>")
    post = reading(html)
    assert (post.text, post.posted) == ("first post", "Mar 3, 2031")


def test_a_link_after_the_closing_tag_is_not_the_date():
    post = reading("<blockquote><p>words</p></blockquote><a>trailing link</a>")
    assert post.posted == ""


def test_a_paragraph_before_the_blockquote_is_not_the_post():
    post = reading("<p>an introduction</p><blockquote><p>the post</p></blockquote>")
    assert post.text == "the post"


def test_a_blockquote_inside_the_blockquote_belongs_to_the_post_and_does_not_end_it():
    post = reading("<blockquote><p>outer</p><blockquote><p>inner</p></blockquote><a>Mar 3, 2031</a></blockquote>"
                   "<p>after</p>")
    assert (post.text, post.posted) == ("outer\ninner", "Mar 3, 2031")


def test_a_blockquote_that_is_never_closed_runs_to_the_end():
    assert reading("<blockquote><p>words").text == "words"


def test_html_with_no_blockquote_is_an_error():
    for html in ("<p>words</p>", "<p>words</p><a>June 9, 2031</a>", "plain words", "<div><p>words</p></div>"):
        with pytest.raises(XPostError):
            fetch_post(LINK, lambda url: answer(html))


def test_a_script_before_the_blockquote_with_a_blockquote_inside_it_is_not_the_post():
    post = reading("<script><blockquote><p>fake</p></blockquote></script>"
                   "<blockquote><p>the real post</p></blockquote>")
    assert post.text == "the real post"


# -- sizes ----------------------------------------------------------------------------------------------------


def test_html_over_the_limit_is_refused_before_it_is_read():
    assert HTML_MAX == 200_000
    boom = "<blockquote><p>x</p></blockquote>"
    at_limit = boom + " " * (HTML_MAX - len(boom))
    assert len(at_limit) == HTML_MAX and fetch_post(LINK, lambda url: answer(at_limit)).text == "x"
    began = time.perf_counter()
    with pytest.raises(XPostError):
        fetch_post(LINK, lambda url: answer(at_limit + " "))
    assert time.perf_counter() - began < 0.5


def test_html_over_the_limit_is_never_given_to_the_parser(monkeypatch):
    from transcript_shelf import xpost

    fed = []
    monkeypatch.setattr(xpost._Reader, "feed", lambda self, data: fed.append(len(data)))
    with pytest.raises(XPostError):
        fetch_post(LINK, lambda url: answer("<blockquote>" + "x" * HTML_MAX + "</blockquote>"))
    assert fed == []
    with pytest.raises(XPostError):  # (the stand-in feeds nothing, so even a small answer finds no post)
        fetch_post(LINK, lambda url: answer())
    assert fed == [len(EMBED_HTML)]  # and it does record what the parser is given, so the empty list above means something


def test_the_date_text_is_cut_at_100_characters():
    post = reading("<p>x</p><a>" + "d" * 5000 + "</a>")
    assert post.posted == "d" * 100
    assert reading("<p>x</p><a>" + "d" * 100 + "</a>").posted == "d" * 100
    assert reading("<p>x</p><a>" + "d" * 99 + " " + "e" * 50 + "</a>").posted == "d" * 99  # no trailing space kept


def test_the_author_is_cut_at_200_characters_after_cleaning():
    long = fetch_post(LINK, lambda url: answer(author_name="n" * 5000)).author
    assert long == "n" * 200
    assert fetch_post(LINK, lambda url: answer(author_name="n" * 200)).author == "n" * 200
    spaced = fetch_post(LINK, lambda url: answer(author_name=("  " + "ab" * 150 + "\n") * 3)).author
    assert len(spaced) <= 200 and not spaced.endswith(" ") and spaced.startswith("abab")
    assert fetch_post(LINK, lambda url: answer(author_name="x" * 199 + " " + "y" * 50)).author == "x" * 199


# -- failures -------------------------------------------------------------------------------------------------


def test_a_net_error_is_an_x_post_error_without_the_nets_words():
    def get(url):
        raise NetError("The server did not give the file.")

    with pytest.raises(XPostError) as raised:
        fetch_post(LINK, get)
    assert "server" not in str(raised.value)


@pytest.mark.parametrize("given", [None, [], [answer()], "html", 5, True, b"{}"])
def test_an_answer_that_is_not_a_dict_is_an_error(given):
    with pytest.raises(XPostError):
        fetch_post(LINK, lambda url: given)


@pytest.mark.parametrize("changes", [
    {"html": None}, {"html": 5}, {"html": ["<p>x</p>"]}, {"html": b"<p>x</p>"},
    {"html": "", "author_name": ""}, {"html": "<blockquote></blockquote>", "author_name": ""},
    {"html": "<blockquote><p>  </p><script>x</script></blockquote>", "author_name": None},
])
def test_html_that_is_missing_or_gives_nothing_is_an_error(changes):
    with pytest.raises(XPostError):
        fetch_post(LINK, lambda url: answer(**changes))


def test_no_html_key_at_all_is_an_error():
    reply = answer()
    del reply["html"]
    with pytest.raises(XPostError):
        fetch_post(LINK, lambda url: reply)


def test_x_post_errors_never_hold_the_sites_text():
    with pytest.raises(XPostError) as raised:
        fetch_post(LINK, lambda url: answer(html="<blockquote><script>SECRET-SITE-WORDS</script></blockquote>",
                                            author_name=""))
    assert "SECRET-SITE-WORDS" not in str(raised.value)


@pytest.mark.parametrize("html", [
    "<p>" * 60000,
    "<a " * 60000,
    "<!--" + "x" * 190000,
    "<" * 190000,
    "&" * 190000,
    "<p>" + "&#" * 90000,
    "<p>" + "<br>" * 45000 + "</p>",
    "<p>" + "<b>" * 28000 + "text" + "</b>" * 28000 + "</p>",
    "<script>" + "x" * 190000,
    "<p>" + "a" * 190000,
    "<p " + 'a="b" ' * 30000 + ">x</p>",
    "<blockquote>" * 15000,
])
def test_hostile_html_is_read_quickly_or_refused(html):
    assert len(html) <= HTML_MAX
    began = time.perf_counter()
    try:
        post = reading(html if "<blockquote" in html else "<blockquote>" + html + "</blockquote>")
        assert len(post.text) <= 25000 and len(post.posted) <= 100
    except XPostError:
        pass
    assert time.perf_counter() - began < 5.0


# -- the title ------------------------------------------------------------------------------------------------


def post(text="", author="pennyfield"):
    return XPost(text, author, "", "")


def test_the_title_is_the_first_line():
    assert post_title(post(WORDS + "\nsecond line")) == WORDS


def test_the_title_is_cleaned_to_one_line():
    assert post_title(post("  spaced \t out\x00  words   here ")) == "spaced out words here"


def test_the_first_line_that_has_words_is_the_title():
    assert post_title(post("\n\n  \nreal words\nmore")) == "real words"


def test_a_line_of_exactly_80_characters_is_not_cut():
    line = ("word " * 16).strip()[:80].ljust(80, "w")
    assert len(line) == 80
    assert post_title(post(line)) == line


def test_a_longer_line_is_cut_at_the_last_space_before_80_and_gets_an_ellipsis():
    words = ["alpha"] * 20
    line = " ".join(words)  # 119 characters; spaces at 5, 11, ..., 77, 83
    title = post_title(post(line))
    assert title == " ".join(["alpha"] * 13) + "…"
    assert len(title) == 77 + 1
    assert line.startswith(title[:-1]) and not title[:-1].endswith(" ")


def test_a_space_at_exactly_position_80_cuts_there():
    line = "a" * 80 + " " + "b" * 10
    assert post_title(post(line)) == "a" * 80 + "…"
    line = "a" * 79 + " " + "b" * 10
    assert post_title(post(line)) == "a" * 79 + "…"


def test_a_single_word_longer_than_80_is_cut_at_80():
    assert post_title(post("w" * 200)) == "w" * 80 + "…"
    assert post_title(post("w" * 81)) == "w" * 80 + "…"


def test_a_cut_never_ends_in_a_space_before_the_ellipsis():
    line = "ab " * 60
    title = post_title(post(line))
    assert title.endswith("b…") and len(title) <= 81


def test_no_words_gives_the_author_then_nothing():
    assert post_title(post("", "pennyfield")) == "X post by pennyfield"
    assert post_title(post("  \n ", "pennyfield")) == "X post by pennyfield"
    assert post_title(post("", "")) == "X post"
    assert post_title(post("\x00", "\x00")) == "X post"


def test_a_hand_made_author_is_cleaned_in_the_title():
    assert post_title(post("", "pen\nny\x00")) == "X post by pen ny"


# -- a long post: the embed cuts it, yt-dlp's page dump holds the whole of it ---------------------------------------

LONG = "The whole of a long made-up post.\n\nIts R&D <notes> run on\n\nto the very last word."


def dump_line(value) -> str:
    return base64.b64encode(json.dumps(value).encode("utf-8")).decode("ascii")


def x_answer(text: object = LONG, sid: object = SID, wrapped: bool = False, short: object = "The whole of a long made-up",
             **changes) -> dict:
    """X's answer for one post, shaped like the real ones read on 2026-12-23, with made-up words. ``text=None`` is a post
    X does not mark as long. ``short`` is X's own short text: a long post's is cut with no ellipsis."""
    post = {"__typename": "Tweet", "rest_id": sid, "legacy": {"full_text": short}}
    if text is not None:
        post["note_tweet"] = {"is_expandable": True, "note_tweet_results": {"result": {"id": "MU-1", "text": text}}}
    post.update(changes)
    result = {"__typename": "TweetWithVisibilityResults", "tweet": post} if wrapped else post
    return {"data": {"tweetResult": {"result": result}}}


def dump(*answers) -> str:
    """yt-dlp's output with ``--dump-pages``: its own lines, and each answer as one base64 line."""
    lines = [f"[twitter] Extracting URL: {LINK}", f"[twitter] {SID}: Downloading guest token",
             "[twitter] Dumping request to https://api.x.com/1.1/guest/activate.json", dump_line({"guest_token": "0000"})]
    for value in answers:
        lines += ["[twitter] Dumping request to https://x.com/i/api/graphql/MU/TweetResultByRestId", dump_line(value)]
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize("text", [
    "words and more words…",
    "words and more words… https://t.co/AbCdEf1234",
    "words and more words… pic.twitter.com/AbCdEf1234",
    "words and more words… pic.x.com/AbCdEf1234",
    "first line\n\npress “S”… pic.twitter.com/AbCdEf1234\n",
])
def test_a_preview_that_ends_in_an_ellipsis_looks_cut(text):
    assert looks_cut(text)


@pytest.mark.parametrize("text", [
    "", WORDS, "well… then it went on", "words https://t.co/AbCdEf1234", "words... https://t.co/AbCdEf1234",
    "a … b pic.twitter.com/AbCdEf1234", "words… and https://t.co/AbCdEf1234",
])
def test_a_whole_preview_does_not_look_cut(text):
    assert not looks_cut(text)


def test_looks_cut_is_quick_on_long_hostile_text():
    started = time.perf_counter()
    for text in ("… " * 100_000, "…" * 200_000, "… https://t.co/a" * 20_000 + " x", "…" + " " * 200_000 + "x"):
        looks_cut(text)
    assert time.perf_counter() - started < 2


@pytest.mark.parametrize("wrapped", [False, True])
def test_the_whole_text_is_read_from_the_page_dump(wrapped):
    assert whole_text(dump(x_answer(wrapped=wrapped)), SID) == LONG


def test_the_whole_text_is_found_with_windows_line_ends():
    assert whole_text(dump(x_answer()).replace("\n", "\r\n"), SID) == LONG


@pytest.mark.parametrize("short", ["to be continued…", "to be continued… https://t.co/AbCdEf1234"])
def test_a_post_whose_author_wrote_the_ellipsis_has_no_other_text(short):
    """X's own short text ends that way too: the preview is all there is, which is not the same as not knowing."""
    assert whole_text(dump(x_answer(None, short=short)), SID) == ""


@pytest.mark.parametrize("short", ["The whole of a long made-up", "cut here https://t.co/AbCdEf1234", "", None, 5])
def test_an_answer_with_no_long_text_and_no_ellipsis_of_its_own_is_not_known(short):
    """The embed added the ellipsis, so the post is a long one whose whole text X no longer gives where it did."""
    assert whole_text(dump(x_answer(None, short=short)), SID) is None
    assert whole_text(dump(x_answer(None, legacy=None)), SID) is None


@pytest.mark.parametrize("out", [
    "", "\n\n", "ERROR: nothing here", dump(), dump({}), dump([]), dump(None), dump("text"), dump({"data": None}),
    dump({"data": {"tweetResult": None}}), dump({"data": {"tweetResult": {"result": []}}}),
    dump({"data": {"tweetResult": {"result": {"__typename": "TweetUnavailable"}}}}),
    dump(x_answer(sid="999")), dump(x_answer(sid=None)), dump(x_answer(sid=int(SID))),
    dump(x_answer(5)), dump(x_answer("")), dump(x_answer("  \n ")), dump(x_answer(["a"])),
    dump(x_answer(note_tweet="text")), dump(x_answer(note_tweet={"note_tweet_results": None})),
    dump(x_answer(note_tweet={})), dump(x_answer(tweet="text", wrapped=False, rest_id="999")),
    "eyJkYXRh", "!!!!", "AAAA", "é" * 40,
])
def test_an_answer_that_does_not_hold_the_post_is_not_known(out):
    assert whole_text(out, SID) is None


def test_only_the_links_own_post_is_read():
    """A quoted post sits inside the answer, and another post's answer may be in the dump: neither is taken for the link's."""
    quoted = x_answer("MU someone else's words", sid="999")["data"]["tweetResult"]
    mine = x_answer(quoted_status_result=quoted)
    assert whole_text(dump(x_answer("MU another post", sid="999"), mine), SID) == LONG
    assert whole_text(dump(x_answer(None, short="mine…", quoted_status_result=quoted)), SID) == ""


def test_the_whole_text_is_cleaned_like_the_embeds():
    dirty = "\n\none\u202e\u0000 two  \r\nthree\u2028four\n\n"
    found = whole_text(dump(x_answer(dirty)), SID)
    assert found == reading("<p>one\u202e\u0000 two  <br>three\u2028four</p>").text and "\u0000" not in found


def test_a_text_past_the_limit_is_cut_and_a_huge_line_is_never_decoded():
    assert whole_text(dump(x_answer("a" * TEXT_MAX)), SID) == "a" * TEXT_MAX
    assert len(whole_text(dump(x_answer("a" * (TEXT_MAX * 2))), SID)) == TEXT_MAX
    assert whole_text(dump(x_answer(filler="a" * DUMP_LINE_MAX)), SID) is None


def test_deeply_nested_json_is_not_known_rather_than_a_crash():
    deep = base64.b64encode(b"[" * 200_000).decode("ascii")
    assert whole_text(deep, SID) is None
    assert whole_text(deep + "\n" + dump(x_answer()), SID) == LONG  # and it does not hide the real answer
