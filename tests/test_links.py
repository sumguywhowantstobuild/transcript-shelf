"""Cleaner links: the address a note stores keeps only what addresses the video.

The pasted link goes to yt-dlp as it was; ``clean_page_url`` only shapes what is written down.
"""

import random
import string
import time

import pytest

from study_transcriber.links import clean_page_url, platform_for_host


def test_instagram_rpxt_dropped():
    url = "https://www.instagram.com/reel/DRk3xYzAbCd/?rpxt=7a3f9c"
    assert clean_page_url(url, "instagram") == "https://www.instagram.com/reel/DRk3xYzAbCd/"


def test_x_a_and_s_dropped():
    url = "https://x.com/someone/status/1990000000000000000/video/1?a=Qm3xZ&s=09"
    assert clean_page_url(url, "x") == "https://x.com/someone/status/1990000000000000000/video/1"


def test_tiktok_short_link_kept_clean():
    short = "https://vt.tiktok.com/ZSabc123/"
    assert clean_page_url(short, "tiktok") == short
    page = "https://www.tiktok.com/@someone/video/7696244076152229151?is_from_webapp=1&sender_device=pc#top"
    assert clean_page_url(page, "tiktok") == "https://www.tiktok.com/@someone/video/7696244076152229151"


def test_youtube_keeps_v_only():
    url = "https://www.youtube.com/watch?si=zz&v=abc123&t=42s&list=PL1&pp=x"
    assert clean_page_url(url, "youtube") == "https://www.youtube.com/watch?v=abc123"
    assert clean_page_url("https://youtu.be/abc123?si=zz", "youtube") == "https://youtu.be/abc123"


def test_facebook_watch_keeps_v():
    url = "https://www.facebook.com/watch/?mibextid=zz&v=1234567890&ref=sharing"
    assert clean_page_url(url, "facebook") == "https://www.facebook.com/watch/?v=1234567890"
    permalink = "https://www.facebook.com/permalink.php?id=77&story_fbid=88&__tn__=x"
    assert clean_page_url(permalink, "facebook") == "https://www.facebook.com/permalink.php?id=77&story_fbid=88"


def test_fragment_dropped():
    assert clean_page_url("https://www.youtube.com/watch?v=abc#t=30", "youtube") == (
        "https://www.youtube.com/watch?v=abc")
    assert clean_page_url("https://www.tiktok.com/@a/video/1#x?v=2", "tiktok") == "https://www.tiktok.com/@a/video/1"
    assert clean_page_url("https://example.org/page#section", "other") == "https://example.org/page"


def test_other_keeps_parameters_drops_fragment():
    url = "https://vimeo.example/watch?id=12&utm_source=x&t=3#frag"
    assert clean_page_url(url, "other") == "https://vimeo.example/watch?id=12&utm_source=x&t=3"
    assert clean_page_url(url, "somethingnew") == "https://vimeo.example/watch?id=12&utm_source=x&t=3"


def test_kept_parameters_keep_their_order_and_encoding():
    url = "https://www.youtube.com/watch?x=1&v=a%20b+c&y=2"
    assert clean_page_url(url, "youtube") == "https://www.youtube.com/watch?v=a%20b+c"
    both = "https://www.facebook.com/p?id=%7E1&junk=1&v=2&story_fbid=%2F3"
    assert clean_page_url(both, "facebook") == "https://www.facebook.com/p?id=%7E1&v=2&story_fbid=%2F3"


def test_parameter_names_are_exact_and_case_sensitive():
    url = "https://www.youtube.com/watch?V=1&vv=2&xv=3&v=4&%76=5"
    assert clean_page_url(url, "youtube") == "https://www.youtube.com/watch?v=4"


def test_no_parameter_left_means_no_question_mark():
    assert clean_page_url("https://www.youtube.com/watch?si=1&t=2", "youtube") == "https://www.youtube.com/watch"
    assert clean_page_url("https://www.tiktok.com/@a/video/1?", "tiktok") == "https://www.tiktok.com/@a/video/1"


def test_scheme_host_and_path_are_untouched():
    url = "HTTPS://WWW.Instagram.COM/Reel/AbC/;x=1/../%7Eq?rpxt=1"
    assert clean_page_url(url, "instagram") == "HTTPS://WWW.Instagram.COM/Reel/AbC/;x=1/../%7Eq"


def test_a_value_that_is_not_a_url_comes_back_unchanged():
    for text in ("", "not a link?a=1#b", "www.youtube.com/watch?v=1&x=2", "mailto:a@b?x=1"):
        assert clean_page_url(text, "youtube") == text


def test_x_is_in_the_table_and_the_platform_mapping_gives_x():
    from study_transcriber.download import platform_for
    assert platform_for("Twitter") == "x"
    assert clean_page_url("https://x.com/u/status/1?s=09", "x") == "https://x.com/u/status/1"


def test_fuzz_clean_page_url_never_raises_and_is_fast():
    rng = random.Random(4)
    alphabet = string.ascii_letters + string.digits + "?&=#%/:.-_ []@!"
    platforms = ["youtube", "facebook", "tiktok", "instagram", "x", "other", "", "?"]
    slowest = slowest_wall = 0.0
    for _ in range(3000):
        body = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 300)))
        for url in (body, "https://" + body, "https://a.example/p?" + body):
            platform = rng.choice(platforms)
            # This thread's own processor time, so other programs cannot push it over; the wall clock gets a wide limit of
            # its own, for a call that waits on something and so costs no processor time.
            started, started_wall = time.thread_time(), time.perf_counter()
            cleaned = clean_page_url(url, platform)
            slowest = max(slowest, time.thread_time() - started)
            slowest_wall = max(slowest_wall, time.perf_counter() - started_wall)
            assert cleaned == url if "://" not in url else "#" not in cleaned and len(cleaned) <= len(url)
    assert slowest < 0.05 and slowest_wall < 1


def test_a_very_long_link_is_still_quick():
    url = "https://www.youtube.com/watch?" + "&".join(f"p{i}=" + "x" * 50 for i in range(20000)) + "&v=a"
    started = time.perf_counter()
    assert clean_page_url(url, "youtube") == "https://www.youtube.com/watch?v=a"
    assert time.perf_counter() - started < 1.0


@pytest.mark.parametrize("platform", ["youtube", "facebook", "tiktok", "instagram", "x"])
def test_a_second_cleaning_changes_nothing(platform):
    url = "https://h.example/p?v=1&id=2&story_fbid=3&rpxt=4&a=5&s=6#f"
    once = clean_page_url(url, platform)
    assert clean_page_url(once, platform) == once


# -- the site a link's host names (Task 10) ----------------------------------------------------------------------


@pytest.mark.parametrize("url, platform", [
    ("https://www.tiktok.com/@a/video/1", "tiktok"), ("https://vt.tiktok.com/ZS1/", "tiktok"),
    ("https://youtu.be/abc", "youtube"), ("https://m.youtube.com/watch?v=a", "youtube"),
    ("https://www.facebook.com/watch/?v=1", "facebook"), ("https://fb.watch/x/", "facebook"),
    ("https://www.instagram.com/reel/a/", "instagram"), ("https://x.com/a/status/1", "x"),
    ("https://twitter.com/a/status/1", "x"), ("HTTPS://WWW.YOUTUBE.COM/watch?v=a", "youtube"),
    ("https://example.com/v", "other"), ("https://notyoutube.com/v", "other"), ("https://youtube.com.evil.example/", "other"),
    ("https://user:pw@www.tiktok.com/a", "tiktok"), ("", "other"), ("not a link", "other"), ("https://[::1", "other"),
])
def test_platform_for_host(url, platform):
    assert platform_for_host(url) == platform


def test_platform_for_host_only_returns_platforms_the_rules_know():
    from study_transcriber import rules

    for url in ("https://x.com/a", "https://example.com", "", "https://fb.watch/a"):
        assert platform_for_host(url) in rules.PLATFORMS
