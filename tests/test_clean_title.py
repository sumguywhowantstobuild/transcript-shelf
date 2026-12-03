"""The title of a Facebook or Instagram post (Task 21f, live check finding L1).

Facebook gives the whole caption as the title, the view and reaction counts in front and the uploader behind; Instagram
gives ``Video by <account>`` for every reel. The first line of yt-dlp's ``description`` is the better title when it has
words in it. Other platforms keep the title yt-dlp gave.

The samples have the shapes of six real posts from the live check (2026-12-02): the extractor fields, the count formats,
the line breaks, the mentions and hashtags, the emoji and the cuts wanted. Their words, names and accounts are made up
(``MU-``), so no real post or person is named here; the real samples stay in the live-check record.
"""

import json

import pytest

from study_transcriber.download import clean_title, parse_metadata

CAPTION = ("MU-Made-up headline about pricing a service, with the sums shown.\n\n"
           "1. MU-First point, with an amount ($1,000 a year) and a second one ($2,000).\n2. The 5× rule: MU-second point, "
           "with a parenthesis (like this) and a dash – and so on.\n\n#mutag #muprice #muagency #mubrand")
CAPTION_FIRST_LINE = "MU-Made-up headline about pricing a service, with the sums shown."

# (extractor_key, title as yt-dlp gave it, description, uploader, channel, the title we want)
SAMPLES = [
    ("Facebook",
     "144K views · 1.5K reactions | " + CAPTION.replace("\n\n", " ").replace("\n", " ") + " | MU-Page One",
     CAPTION, "MU-Page One", None, CAPTION_FIRST_LINE),
    ("Facebook", "32K views · 590 reactions | MU-Five made-up projects you can build now | MU-Community Two",
     "MU-Five made-up projects you can build now", "MU-Community Two", None,
     "MU-Five made-up projects you can build now"),
    ("Facebook",
     "945K views · 2.2K reactions | MU-Which one would you pick? Comment “MUWORD” for all the links 🔗 ib: "
     "@mu.studio @mu_a @mu_b mu-site.example #mutag #muweb | MU-Person Three",
     "MU-Which one would you pick?\n\nComment “MUWORD” for all the links 🔗\n\nib: @mu.studio @mu_a @mu_b "
     "mu-site.example\n\n#mutag #muweb", "MU-Person Three", None,
     "MU-Which one would you pick?"),
    ("Facebook", "15K views · 642 reactions | MU-What is a made-up thing? | MU-Channel Four",
     "MU-What is a made-up thing?", "MU-Channel Four", None, "MU-What is a made-up thing?"),
    ("Instagram", "Video by mu.account.five",
     "MU-This is the opening line of a made-up caption 🧠✨\n\nMU-A second paragraph, in plain words.\n\nComment WORD and "
     "I’ll send the link!\n\nMU-sign-off 🫶🏻\nMU\n\n#mutag #mumind",
     "MU Person Five", "mu.account.five", "MU-This is the opening line of a made-up caption 🧠✨"),
    ("Instagram", "Video by mu.maker.six",
     "PART 8 OF 12 ✶ MU-made-up heading\n\nMU-A line with an emoji 🫠 and a claim.\n\n1. MU-A numbered line.",
     "MU Maker Six", "mu.maker.six", "PART 8 OF 12 ✶ MU-made-up heading"),
]


def line(key, title, description, uploader=None, channel=None, extra=None):
    data = {"id": "abc123", "extractor_key": key, "title": title, "description": description,
            "uploader": uploader, "channel": channel, "creator": None, **(extra or {})}
    return json.dumps(data, ensure_ascii=False)


@pytest.mark.parametrize("key, title, description, uploader, channel, wanted", SAMPLES)
def test_the_samples_get_a_clean_title(key, title, description, uploader, channel, wanted):
    info = parse_metadata(line(key, title, description, uploader, channel))
    assert info.title == wanted
    assert info.video_id == "abc123" and info.creator == (uploader or channel)  # nothing else changed


@pytest.mark.parametrize("index, wanted", [
    (0, CAPTION.replace("\n\n", " ").replace("\n", " ")),  # the whole caption, minus the counts and the uploader
    (1, "MU-Five made-up projects you can build now"),
    (2, "MU-Which one would you pick? Comment “MUWORD” for all the links 🔗 ib: @mu.studio @mu_a @mu_b mu-site.example "
        "#mutag #muweb"),
    (3, "MU-What is a made-up thing?"),
])
def test_a_facebook_post_without_a_description_loses_the_counts_and_the_uploader(index, wanted):
    key, title, _description, uploader, channel, _ = SAMPLES[index]
    assert parse_metadata(line(key, title, None, uploader, channel)).title == wanted


@pytest.mark.parametrize("description", [None, "", "   ", "\n\n", 5, ["a line"], {"a": 1}, True])
def test_no_usable_description_falls_back_to_the_cleaned_facebook_title(description):
    assert clean_title("facebook", "15K views · 642 reactions | What is it? | MU-Page", description,
                       "MU-Page") == "What is it?"


@pytest.mark.parametrize("description", [
    "#mutag #muprice #muagency\nReal words on the second line",  # hashtags only, then words: the first line decides
    "@mu.studio @mu_a\nReal words",
    "#tag @someone #other\r\nReal words",
    "\n\n   #only #tags  \n",
    "#a",
    "@",
    "# @ #",
])
def test_a_first_line_of_only_hashtags_and_mentions_is_not_used(description):
    assert clean_title("facebook", "15K views · 642 reactions | What is it? | MU-Page", description,
                       "MU-Page") == "What is it?"
    assert clean_title("instagram", "Video by someone", description, "Someone") == "Video by someone"


@pytest.mark.parametrize("description, wanted", [
    ("\n\n  Words after blank lines  \nsecond", "Words after blank lines"),
    ("\r\n\r\nWindows lines\r\nsecond", "Windows lines"),
    ("2024\nsecond", "2024"),  # a digit is enough
    ("Top 5 #tips for everyone", "Top 5 #tips for everyone"),  # words stay as they are, hashtags and all
    ("C# is a language\nsecond", "C# is a language"),
    ("   \t  \n#tags #more\nbut words later", None),  # the first non-empty line is hashtags only: not used
    ("<b>bold</b> <img src=x onerror=alert(1)>", "<b>bold</b> <img src=x onerror=alert(1)>"),  # text, never markup
    ("é à ü\nx", "é à ü"),
])
def test_the_first_non_empty_line_with_words_is_the_title(description, wanted):
    got = clean_title("facebook", "1K views | Old | U", description, "U")
    assert got == (wanted if wanted is not None else "Old")


def test_only_the_first_non_empty_line_is_looked_at():
    assert clean_title("instagram", "Video by x", "#only #tags\nReal words", "") == "Video by x"


@pytest.mark.parametrize("title, wanted", [
    ("144K views · 1.5K reactions | Words here", "Words here"),
    ("1.5K reactions | Words here", "Words here"),  # either count alone
    ("144K views | Words here", "Words here"),
    ("12 views · 3 reactions | Words here", "Words here"),
    ("3.2M views · 10B reactions | Words here", "Words here"),
    ("5 views | Words here", "Words here"),
    ("Words here | Page", "Words here"),  # trailing uploader only
    ("1K views · 2K reactions | Words | with a bar | Page", "Words | with a bar"),
    ("Words here", "Words here"),
    ("1K views | Words here | Someone else", "Words here | Someone else"),  # not the uploader: kept
    ("1K views · Words here", "1K views · Words here"),  # no bar after the counts: not the counts part
    ("1K  views | Words", "1K  views | Words"),
    ("1k views | Words", "1k views | Words"),  # the counts are written with capital K, M and B
    ("1K Views | Words", "1K Views | Words"),
    ("About 1K views | Words", "About 1K views | Words"),
    ("1K views · 2K reactions · 3K shares | Words", "1K views · 2K reactions · 3K shares | Words"),
    ("2K reactions · 1K views | Words", "2K reactions · 1K views | Words"),  # the order is views, then reactions
    ("144K views | 1.5K reactions | Words", "1.5K reactions | Words"),  # one counts part, taken once
])
def test_facebook_title_without_description(title, wanted):
    assert clean_title("facebook", title, None, "Page") == wanted


def test_the_uploader_is_taken_off_the_end_only_when_it_is_the_whole_last_part():
    assert clean_title("facebook", "Words | Page", None, "Page") == "Words"
    assert clean_title("facebook", "Words | Page Two", None, "Page") == "Words | Page Two"
    assert clean_title("facebook", "Words|Page", None, "Page") == "Words|Page"
    assert clean_title("facebook", "Words | Page", None, "") == "Words | Page"  # no uploader: nothing to compare
    assert clean_title("facebook", "Words | Page", None, "page") == "Words | Page"  # exact, not guessed
    assert clean_title("facebook", "Page | Words", None, "Page") == "Page | Words"  # only at the end
    assert clean_title("facebook", "Words | Page | Page", None, "Page") == "Words | Page"  # once


def test_only_the_uploader_field_is_compared_not_the_channel_the_creator_falls_back_to():
    """Review finding 10: ``VideoInfo.creator`` falls back to ``channel`` then ``creator``; the cut compares the uploader
    field itself, so a title that ends in the channel's name keeps it when the post has no uploader."""
    only_channel = parse_metadata(line("Facebook", "1K views | Words here | MU-Channel", None, None, "MU-Channel"))
    assert only_channel.title == "Words here | MU-Channel" and only_channel.creator == "MU-Channel"
    only_creator = parse_metadata(line("Facebook", "Words here | MU-Creator", None, None, None, {"creator": "MU-Creator"}))
    assert only_creator.title == "Words here | MU-Creator" and only_creator.creator == "MU-Creator"
    with_uploader = parse_metadata(line("Facebook", "1K views | Words here | MU-Page", None, "MU-Page", "MU-Channel"))
    assert with_uploader.title == "Words here" and with_uploader.creator == "MU-Page"


@pytest.mark.parametrize("title", ["5K views | ", "1K views · 2K reactions | ", " | Page"])
def test_a_title_that_would_be_empty_stays_as_yt_dlp_gave_it(title):
    assert clean_title("facebook", title, None, "Page") == title


@pytest.mark.parametrize("key", ["Youtube", "TikTok", "Twitter", "Vimeo", "", "Dailymotion"])
def test_other_platforms_keep_their_title_even_when_it_looks_like_counts(key):
    out = line(key, "144K views · 1.5K reactions | A talk | Some Channel",
               "A real first line\n\nmore", "Some Channel")
    info = parse_metadata(out)
    assert info.title == "144K views · 1.5K reactions | A talk | Some Channel"


def test_a_facebook_reel_extractor_is_still_facebook():
    info = parse_metadata(line("FacebookReel", "9K views | Reel words | Page", "Reel words", "Page"))
    assert info.platform == "facebook" and info.title == "Reel words"


def test_instagram_without_a_description_keeps_its_title_and_never_loses_counts_or_uploader():
    assert clean_title("instagram", "Video by mu.account.five", None, "MU Person Five") == "Video by mu.account.five"
    assert clean_title("instagram", "144K views · 1.5K reactions | Words | Page", None, "Page") == \
        "144K views · 1.5K reactions | Words | Page"


@pytest.mark.parametrize("platform", ["tiktok", "youtube", "x", "other", ""])
def test_the_pure_function_leaves_other_platforms_alone(platform):
    assert clean_title(platform, "144K views · 1.5K reactions | A | Page", "Words", "Page") == \
        "144K views · 1.5K reactions | A | Page"


def test_a_title_that_is_not_text_stays_empty_text():
    info = parse_metadata(line("Facebook", 5, "Words on the first line", "Page"))
    assert info.title == "Words on the first line"  # the description still gives a title
    assert parse_metadata(line("Facebook", None, None, "Page")).title == ""
    assert parse_metadata(line("Instagram", ["a"], 7, "Page")).title == ""


def test_the_title_is_kept_as_plain_text_and_is_not_changed_beyond_the_cut():
    markup = "<script>x</script> &amp; **bold** [link](http://e.example)"
    info = parse_metadata(line("Facebook", "1K views | old | Page", markup + "\nsecond", "Page"))
    assert info.title == markup
