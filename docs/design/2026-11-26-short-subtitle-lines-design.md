# Study transcriber: short subtitle lines (design amendment)

Amends `2026-11-20-anyone-can-use-it-design.md`, section 3 ("Subtitles kept per filing"), and the engine helper's
contract in `2026-11-02-engine-without-buzz-design.md`. Where they differ, this document wins. Anything it does not
mention stays as approved. Status: reviewed by a fresh Opus 5.5 at high (Codex at its usage limit), 0 high, 11 medium,
3 low, all fixed; re-checked by Codex (GPT-6.2 Astra, high): 10 fixed, 4 partly, 13 new (1 high, 10 medium, 2 low), all
fixed in a second round; second re-check by Codex: 9 fixed, 4 partly, 1 not fixed, 9 new (1 high, 7 medium, 1 low),
fixed in a third round except two parked by the stop rule (a timer on the final build; another same-user program
swapping the store's temporary file before its move); final narrow check by Codex: "ready after fixes" (6 medium,
1 high as raised), its fixes applied here except three parked by the stop rule (a same-user program writing to the
store's temporary file, an empty time-only block, two words run together). Approved by Ariel 2026-11-26 ("Approve,
build 24b"), with long captions kept saveable under their own label.

## Why

Task 24's live check (2026-11-26) saved a subtitle file byte for byte as designed, but the file is the engine's own
caption file. The batched engine writes one caption per stretch of speech of about 30 seconds (29 captions for an
11-minute video), so a player shows half a minute of text at once. The 2026-11-20 design promised subtitles from that
file without anyone opening one. Ariel picked "commit Task 24, then 24b" on 2026-11-26.

## Evidence (2026-11-26)

| Checked | Result |
|---|---|
| faster-whisper, PyPI and GitHub | 1.2.1 is the latest release (MIT; repository pushed 2026-11-25) and is the version the engine setup installs |
| Installed `faster_whisper/transcribe.py` | `BatchedInferencePipeline` honours `word_timestamps=True` (lines 161-162 call `add_word_timestamps` per batch), which sets each caption's start and end to its first and last word (lines 1681 and 1692) |
| Timing, graphics card (RTX 3060 Laptop, 688 s YouTube video, the helper's exact call, warm model) | off 9.1 s and 9.0 s, on 9.9 s: **+0.9 s (+10%)** |
| Timing, processor (int8, same video) | off 100.2 s and 97.5 s, on 110.8 s: **+12.0 s (+12%)** |
| Caption text, off against on | 29 of 29 identical, on both devices; each caption's words join back to its text exactly |
| Caption times, off against on (graphics card) | starts moved in 13 of 29 captions, at most +0.15 s; ends moved in all 29, at most -0.52 s (pulled in to the last word); no whole-second stamp `[m:ss]` changed |
| The words | 2,119 words; median length 0.26 s; no overlaps; some words of zero length; median gap between words 0 s; 10 pauses over 0.5 s |
| stable-ts 2.19.1 (MIT) | Regrouping into short lines is its strength, but it needs PyTorch, torchaudio and openai-whisper: gigabytes more for every person. Not used |
| Netflix English (USA) Timed Text Style Guide and Subtitle Timing Guidelines | 42 characters per line; two lines at most, one when it fits; adult reading speed up to 20 characters a second; at least 20 frames (0.83 s at 24 fps) on screen; at least 2 frames between subtitles, else half a second or more; stay about half a second after speech ends where possible; break after punctuation and before conjunctions, bottom-heavy when there is a choice, never one or two words alone on the top line. No maximum duration is stated |
| Netflix Japanese and Simplified Chinese guides | 13 full-width characters per line (Japanese, horizontal); 16 (Simplified Chinese) |

## What changes

### 1. The helper writes a second file

The helper's call turns `word_timestamps` on; nothing else in the call changes. The captions it streams to
`captions.srt.part`, and the progress lines, stay as they are, except that each caption's start and end are now its
first and last word's (the installed code assigns them directly, with no limit). So a note's paragraph stamps can
change. On the measured video the spoken text was identical, ends moved by at most 0.52 s and starts by at most 0.15 s,
and no whole-second stamp changed; other videos may differ.

Word timings are part of the engine's own call: an engine failure while aligning words fails the run as any engine
failure does today (the measured runs had none). Everything after the engine has handed over a caption is optional:

- **Collecting.** For each caption the helper writes, it copies the caption's words into memory (a 4-hour video is about
  45,000 words). Collecting is guarded per caption: on any failure the collected words are discarded, short lines are
  off for this run, and the long captions carry on.
- **Building.** After the last caption, before `captions.srt.part` is renamed, the helper builds the short lines from
  all captions at once (section 2), checks them (section 2, step 7), writes `subtitles.srt.part`, closes it and renames
  it to `subtitles.srt`. Then `captions.srt.part` is renamed to `captions.srt` and the helper exits 0 as today.
- **Failures.** Any failure in collecting, building, checking, writing or renaming the short lines closes and removes
  `subtitles.srt.part`, the close and the removal each guarded on its own and best-effort (a file left behind is
  ignored; the tool never reads a `.part` file), and carries on; the run never fails because of them, and the tool keeps
  the long captions instead (section 3).
- **Time.** Building is plain Python over the collected words, linear in their number, and every pass of its loop
  either adds a word to a subtitle or closes a non-empty one, so it always ends; a test builds 50,000 made-up words well
  inside a second. No separate timer guards it (parked: the build itself cannot stall; a write, close or rename
  blocked by the disk could stall it, as it can stall today's `captions.srt` writes, and would fail one run that can be
  retried).

The tool refuses to run the helper in a folder that is not empty (`transcribe`'s existing check). The helper itself, for
a direct run, refuses with its usage exit code when `captions.srt`, `subtitles.srt` or either `.part` file is already in
its output folder (the folder may hold the tool's own `engine.err`, so it does not demand an empty folder). As today, the tool reads the run's files
only after the helper exits 0 and `captions.srt` reads; a run stopped between the two renames exits non-zero, so its
`subtitles.srt` is never filed, and the failed run's folder is kept as today.

The builder is one top-level function, `short_lines(captions, language, audio_end)`, over captions of
`(start, end, text, words)` with words of `(start, end, text)`, the language the engine detected and the audio's length
(`info.duration`). It and its helpers use only the standard library, like the rest of the helper's top level (the
engine's packages are imported inside the functions that need them), so the tool's tests call it directly. Words never leave the helper; only
an `.srt` does.

### 2. How the short lines are built

`L` is the line limit: 13 characters when the detected language is Japanese (`ja`), 16 for Chinese (`zh`, `yue`), 42
otherwise. A line's length is `len` of its text after `clean_text`; a subtitle's `characters` (for the reading speed)
is `len(clean_text("".join(its word texts)))`, counted before it is split into lines.

**Marks.** A word ends a sentence when its text, after any closing quotes or brackets (`" ' ” ’ ) ] 」 』`), ends in
`. ? ! …` or the full-width `。？！`. It ends a clause when it ends that way in `, ; :` or the full-width `、，；：`.
"Punctuation" in step 6 means either set.

1. **Words in.** Only captions the helper writes (non-empty after `clean_text`, as today) are used. Within a caption:
   - each word is clamped to the caption's start and end;
   - a word whose text is only white space gives its text to the next word that has text (to the previous one when no
     later word has text) and is then dropped, timing and all;
   - a word of zero length gets start and end equal to the previous word's end; the caption's first word gets the next
     word's start instead, and a caption's only word keeps its own clamped time. Runs of zero-length words are handled
     one after another in that order;
   - a subtitle's timing is taken over all its words: it starts at the earliest start and its `last_word_end` is the
     latest end among them, so a word that ends late is never cut off.

   If a caption has no word with text, or its words' texts joined do not give its text (as
   `clean_text("".join(texts)) == clean_text(caption.text)`), the whole `subtitles.srt` is dropped (section 1's failure
   path), never a mix of short and long lines.
2. **What fits.** A run of two or more words fits when its text fits on one line of at most `L` characters, or some word
   boundary splits it into two lines of at most `L` each, and its spoken span (the latest end among its words minus the
   earliest start, as in step 1; the same span is used in steps 4 and 5) is at most 7 seconds
   (my call: Netflix states no maximum). A single word always fits, whatever its length or span: it
   is never cut inside, and it is written on one line.
3. **Where a subtitle ends.** Words are added in order; subtitles never take words from two captions.
   - **Must close.** A subtitle closes after the word just added when that word ends a sentence (see Marks) and the
     subtitle already holds at least `L` characters, or when the next word starts 1 second or more after this one ends.
   - **Must cut.** When the next word would not fit (step 2), the cut goes at the best boundary inside the subtitle: of
     the classes sentence end, clause end (see Marks), pause of 0.5 s or more, and any word
     boundary, the highest class that has a boundary leaving at least two words and at least `L / 3` characters before
     it, and within that class the latest such boundary. When no boundary qualifies, the subtitle closes as it is and the
     word that did not fit starts the next one. The words after a cut start the next subtitle.
4. **The caption's last subtitle.** When it would hold a single word and the subtitle before it holds three or more, the
   last word of the subtitle before moves into it if both still fit and that word did not end the subtitle through a
   "must close" rule (a sentence end that closed it, or a pause of 1 second or more before the single word).
5. **Zero-length subtitles.** A subtitle whose spoken span is zero (all its words at one instant) joins the subtitle
   before it in the same caption (the one after it when it is the caption's first) only when the joined subtitle still
   fits (step 2) and no "must close" rule separated them. Otherwise it stays on its own, and step 7 gives it time; if it
   cannot get a positive time there, the whole file is dropped.
6. **Two lines or one.** One line when the subtitle is a single word or its text is at most `L`. Otherwise, among the word
   boundaries that give two lines of at most `L`, in this order:
   1. leave out boundaries that put only one or two words on the top line, unless nothing else is left;
   2. prefer boundaries right after a punctuation mark where the shorter line is at least half the longer;
   3. then the smallest difference in length;
   4. then the longer line at the bottom;
   5. then the later boundary.

   Line text is the words joined as the engine wrote them, then `clean_text` (Japanese and Chinese words carry no
   spaces, so their lines come out without spaces).
7. **Timing and the check.** All timing is done in whole milliseconds, on the timeline that is written:
   - `start_ms` is the subtitle's earliest word start (step 1) and `last_ms` its latest word end, each turned into
     milliseconds with `srt_time`'s own rounding;
   - the audio's last millisecond is `min(floor(audio_end * 1000), the largest time HH:MM:SS,mmm can hold)`;
   - `upper_ms` is the next subtitle's `start_ms` minus 84 (2 frames at 24 fps, 83⅓ ms, rounded up) when there is a next
     subtitle, in this caption or the next, and the audio's last millisecond after the very last one;
   - `end_ms = max(last_ms, min(max(last_ms + 500, start_ms + 830, start_ms + ceil(characters * 50)), start_ms + 7500, upper_ms))`.

   So it stays up to half a second after the speech and longer for the minimum time and the reading speed (20
   characters a second is 50 ms a character) when the silence allows; it leaves 84 ms before the next one when the gap
   allows, and when the gap is shorter it ends at its own last word and leaves whatever gap there is (none in
   continuous speech); after the very last one it may run to the audio's last millisecond. The minimum time and reading
   speed are targets, never guaranteed. A subtitle with `end_ms <= start_ms` gets `start_ms + 1` when that still ends at
   or before the next subtitle's `start_ms` (the audio's last millisecond for the very last one). The check then runs
   on these milliseconds, before anything is written: for every caption the joined words of its subtitles give the
   caption's text (as in step 1); every subtitle's end is after its start; each ends at or before the next one starts;
   and the last ends at or before the audio's last millisecond. Any failure is a builder failure (section 1).

Subtitles are numbered from 1. One formatter turns whole milliseconds into `HH:MM:SS,mmm`; the long captions keep their
seconds-based `srt_block(number, start, end, text)` and `srt_time(seconds)`, now built on that formatter, so their
output does not change, and the short lines use a second writer that takes milliseconds and one or two lines.

### 3. Keeping them

The worker never opens `subtitles.srt` itself. `keep_captions` gains an optional check of the bytes it is about to
file. Its existing source protections run first (a plain file, no link or junction on the way). When a check is given:

- the temporary file is created new, for reading and writing (`"x+b"`; exclusive creation only, Windows still lets
  another handle write to it);
- at most `notetext.MAX_BYTES` plus one byte (the Read panel's own limit) is copied into it, so an oversized source
  takes bounded space and is refused at the first byte over;
- it is flushed and synced, rewound, and read back through the same open handle (never reopened by name), and the check
  runs on those bytes;
- only then is it closed and moved to `<filing id>.srt` with the no-overwrite move, as today.

A failed check or any error closes and removes the temporary file, each step guarded on its own and on a best-effort
basis (a temporary file that cannot be removed stays under its `.tmp-` name, which nothing reads and uninstall's
`<digits>.srt` rule never matches), and returns "failed"; a refused file never gets the final name. Another program on
the person's own account writing to or swapping the temporary file between its creation and the move is parked, as
Task 22's and Task 24's same-user swaps are: the check guards against a damaged or incomplete file from the helper, not
against such a program. Without a check, `keep_captions` behaves as today.

The worker's check for short lines: no more than `MAX_BYTES`; strict UTF-8; `parse_srt` accepts it; and its cues hold
the same speech as the long captions the run already read (`transcribe`'s cues): all the cues' texts joined, with every
run of white space removed, are equal for the two files. So a short file missing a cue or a cue's words is refused.
Parked: a block with a time and no text (it shows nothing, and `parse_srt` skips it) and two words run together (the
comparison ignores spaces); the file is the helper's own, written moments before in the run's own folder.

When the run's `subtitles.srt` exists, the worker keeps it through `keep_captions` with that check and records `short`
when that returns "kept". When it is missing or that returns "failed", the worker keeps `captions.srt` as today and
records what that returns (`kept` or `failed`). The row's `captions` field values become:

- `short`: the short lines were kept;
- `kept`: the long captions were kept (every successfully kept caption file from Task 24 to 24b, and a later run whose
  short lines were missing, damaged or failed to keep);
- `failed` and `none`: unchanged. A row filed before Task 24 still reads None.

No line-store version change: the column is already free text.

### 4. Save subtitles

`subtitles_state` and the Read panel's `_caption` accept `short` and `kept` alike (enabled when the row's own
`<filing id>.srt` exists); the words differ:

| Row says | Dialog title | Note under the button and tooltip |
|---|---|---|
| `short` | "Save subtitles" | "Short lines timed to the speech, for a video player." |
| `kept` | "Save long captions (about 30 seconds each)" | "Long captions, about 30 seconds each, timed by the engine." |

The title replaces Task 24's fixed "Save the engine's original captions" (nothing detects a changed note, and the
captions are what was said either way). An enabled button's tooltip is the note's words, never cleared. `failed`, a
missing file, None and `none` keep Task 24's states and words. Keeping long captions saveable is my pick: the timing is
right and they still serve for searching; disabling them would hide a useful file.

### 5. Two Task 24 fixes in the same task

- After Cancel, or a No to the Replace question, the footer goes back to the note's word-count line instead of keeping
  "Saved <name>." from an earlier save.
- A board notification (a filed or failed link) clicked while Read is open closes Read first, as Needs you already
  does, so the notice is not hidden behind it.

## Tests

- Builder, on hand-written captions, each with its expected subtitles:
  - limits: one line, two lines, a run under `2L` with no valid split, the 7 s span, the same words under `L` 42, 16
    and 13 (`language` `en`, `zh`, `ja`);
  - closing and cutting: sentence end past `L`, a 1 s pause, each cut class in order with the two-word and `L / 3`
    minimum and the latest boundary in a class, no qualifying boundary (closes as it is), a one-word subtitle followed
    by a word longer than `L`;
  - single words: longer than `L` (one line), spoken for more than 7 s, and the caption's last single word with and
    without a sentence end or a 1 s pause before it;
  - lines: punctuation, balance, bottom-heavy tie, a one- or two-word top line only when nothing else fits, two
    qualifying punctuation marks;
  - timing: the 0.5 s linger, the 0.83 s floor and 20 characters a second when the silence allows and not when it does
    not (`characters` of a wrapped English subtitle counted before the split), the 84 ms gap on the written timeline
    (a next start of 722 ms gives an end of at most 638 ms), a gap under 84 ms, continuous speech, the next caption's
    first subtitle as the limit, the end of the audio with and without trailing silence (speech ending at 1.2 s in
    1.2346 s of audio ends at 1,234 ms), a middle subtitle that collapses to no time (repaired with room for 1 ms,
    refused without), a last subtitle with exactly 1 ms of audio left (an ordinary success) and with none (refused);
    the 1 ms repair also tested directly with given bounds;
  - marks: a sentence end and a clause end inside closing quotes or brackets, full-width marks;
  - words: zero-length (alone, first, last, several in a row), white space (leading, trailing, a caption of white space
    only), out of the caption's range, an interior word ending after the last word; a zero-length subtitle joining its
    neighbour, staying alone when joining would not fit (two full 13-character Japanese lines then an instantaneous
    character) and when a sentence end closed the subtitle before it;
  - failures (no `subtitles.srt`): a caption with no words, words that do not join to its text, a caption all at one
    instant with no room for a positive time;
  - a Japanese caption: lines without spaces, joined-text check passes.
- Builder, on a fixture with the measured video's timings, pauses and punctuation but every word replaced by a made-up
  word of the same length (the real words stay in the private notes): every subtitle within the line and span limits
  (single words excepted), the joined text of every caption equal to its text, times in order; and 50,000 made-up words
  built in well under a second.
- Writers: `1.234` seconds through the long `srt_block` and `1234` milliseconds through the short writer both give
  `00:00:01,234`; the long captions' bytes are unchanged for the existing helper tests; a two-line short subtitle keeps
  its line break.
- Helper: both files written, `subtitles.srt` renamed before `captions.srt`, exit 0; a failure in collecting words for
  one caption between two good ones, and a building, check, write, close or rename failure, each give `captions.srt`,
  exit 0 and no `subtitles.srt` (a `.part` that could not be closed or removed is allowed, and the tool ignores it); a
  direct run refused when any of the four output names is already there, and not refused for `engine.err`; the call
  passes `word_timestamps=True` and nothing else new.
- Worker: `short` from `subtitles.srt`; a missing `subtitles.srt`, one that fails the check (over `MAX_BYTES`, not
  UTF-8, not parsed, the last cue missing, a cue's words missing), and one that is a link or behind a junction each
  fall back to `captions.srt` as `kept` or `failed`; a run stopped between the two renames files nothing.
- End to end: a valid short file one byte over `MAX_BYTES` beside a saveable long file is filed as `kept`, and Read's
  Save long captions exports exactly the long file.
- Caption store: with a check, the bytes checked are read back through the handle that wrote them, never by name, and
  are the bytes filed when nothing else touches the file; an oversized source
  stops at `MAX_BYTES` plus one byte of temporary space; a failed check, and close or removal failures, never give the
  final name (a temporary file that cannot be removed may stay); without a check, behaviour is unchanged.
- Read: button, title, note and tooltip for `short` and for `kept`; the footer's word-count line after Cancel and after
  No; a board notification with Read open shows the board.
- Live check: a newly filed video's saved `.srt` opened beside the video in a player, short lines in time with the
  speech; an older row's long captions saved under the new title.

## Out of scope

- Remaking the subtitles of transcripts filed before 24b (that needs transcribing again).
- A setting to turn word timings off (the measured cost is small).
- Other subtitle formats (`.vtt`, `.ass`), editing subtitles, and line rules for languages beyond Japanese and Chinese.
- Korean and Thai line lengths (not checked at a source; they use the 42-character rule).
- Netflix's rules on which words may not be split across two lines (article and noun, first and last name): they need a
  grammar per language.
