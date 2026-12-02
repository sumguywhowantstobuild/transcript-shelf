# Study transcriber: the first open and a calmer setup screen (design amendment)

Date: 2026-12-01. Ariel picked direction 2, "One list, one open", from the three in
`designs/2026-12-01-first-open/index.html`. This amends section 5 of `2026-11-20-anyone-can-use-it-design.md` (first-time
setup) and Task 16's screen. The step logic (`setup_steps`) does not change.

## Why

The installer now has a finished look (look C, 2026-11-27). The first thing it opens is the setup screen, which is still
the plain working version from Task 16:

- a question page ("How do you want to keep transcripts?") before anything else;
- six steps as a grid of buttons, with capital-letter state words (DONE, NEEDS YOU, WORKING, TO DO, LATER);
- a detail panel beside them;
- an intro paragraph and a "FIRST SETUP" label above.

All of it is on screen at once. Ariel liked the calmer stand-in in the installer prototype and asked for a moving first
open and a calmer setup screen as their own task.

## What stays the same

- **Every step's logic and checks:** `setup_steps` (the programs check, the engine setup and its reservation, the folder
  step for a folder or a library, git identity, the shortcut, the test link, the marks on the line).
- **The threads:** only the Qt main thread touches a widget; the engine runs on its own thread; every other outside call
  is a job on the one background thread, read on the screen's timer.
- **The needed steps:** Programs, Speech engine and Transcripts folder are needed. Try one link is optional but recommended. The
  phone inbox and the shortcut are optional.
- **The Finish rule:** Finish works once the needed steps are done. Pressed earlier, the footer says what is left (today's
  flash).
- **A step that breaks later shows again:** Programs, Engine and Folder are kept by their checks, the rest by marks.
- **Settings:** reopening setup from Settings, the mode shown as text once setup is done, and Make it a study library….
- **Outside text through `ui.plain`:** a graphics card's name, a path, a failure's words, a title.
- **The window's colours and fonts:** `theme.py` tokens, IBM Plex Sans and Mono, light and dark.

## The screen

### Header

- The waveform mark (34 px) and **Set up Transcriber**, in the window's sans font at 24 px.
- On the right: **N of 3 needed steps done** above a thin progress track (6 px, `track` and `fill` tokens).
- When reopened from Settings, the heading is **Setup**, and today's ‹ Board button stays on the left.
- Removed:
  - the "FIRST SETUP" label;
  - the intro paragraph, whose two facts move to the steps they belong to: "You need about 2 GB free" to the Speech
    engine, and "needs a GitHub account" to the Phone inbox;
  - the mode text and its Change button, since the mode choice moves into the Transcripts folder step.

### One list, two groups

A single column, at most 640 px wide and centred in the window, with rows divided by hairlines (`hair`).

**Scrolling:**

- The header and the footer stay fixed, and the list between them scrolls up and down (never sideways).
- When a row opens, whether by a click or by itself, the list scrolls so its head and as much of its content as fits
  are in view (`ensureWidgetVisible`), so the next step never opens out of sight.

1. **The needed steps**, in this order: Speech engine, Transcripts folder, Programs.
   - The engine goes first so its 2 GB download runs while the person does the rest.
   - The folder goes before Programs because the folder step holds the choice that decides whether Git is needed.
2. A small mono label, **WHEN YOU WANT THEM**, then Try one link, Phone inbox and Shortcut.

Each row has a head: a button the full width of the row holding the step's tick, its name and a one-line summary on the
right. A row is closed or open:

- **Closed:** only the head shows.
- **Open:** the head's summary hides, and the step's content shows below, indented to line up with the name (34 px; 0 in
  a narrow window).

**Only one row is open at a time.** Clicking a closed head opens it and closes the open one. Clicking the open head
closes it, which leaves none open.

**Before the first look.** The steps' state is unknown until the first background look of the checks lands (today's
`_checked` is None). Until then:

- every row shows "Checking…" with an empty ring;
- the count reads "Checking…";
- no row opens, folds or pops.

"Checking…" ends when any look comes back:

- A good look shows each step's state.
- A failed look, or a settings file that cannot be read, shows the to-do states with today's message (`_NOT_CHECKED`
  or `_NO_SETTINGS`) and opens Programs, whose Check again asks once more. The screen never stays on "Checking…".

A mode change also drops the look. While the new one is out, each row keeps what it last showed, and nothing opens,
folds, pops or moves the count. The footer's words follow the Finish rule itself, so they never say "Ready" while
Finish would still name what is left.

**A step finishes** when it was not done in the last good look, or its own job (the engine run, the folder job, the
test link) has just reported it done, and it is done now. An unknown state never counts as a change. Programs shows
"Checking" only before its first look; a later re-check (the window coming back to the front) keeps the last result on
screen until the new one lands.

**Which row opens by itself:**

- When the first good look lands: the first unfinished needed step, in list order. If all three are done: Try one
  link, unless it is done. Otherwise none.
- When the open step finishes: it folds, and the next unfinished step opens, needed steps first, then Try one link. A
  step that is working (the engine still downloading) is skipped.
  - This happens only if that step was still the open one. If the person opened another row meanwhile, nothing moves.
- When a step finishes while closed: its tick and summary change, and nothing opens or closes.
- The engine's **Carry on while it downloads** opens the next unfinished step that is not working, and leaves the
  download running. The engine row's summary shows its progress.

### The tick

A 20 px circle drawn in the row head:

| State | How it looks |
|---|---|
| To do | An empty ring (`muted`) |
| Working | A ring with a gap, turning (`accent` in dark, `accentText` in light) |
| Done or later | A filled circle (`ok`) with a check mark in the window colour |
| Needs you | A ring in `danger` |

The capital-letter state words go. The state is in the tick, the summary and the head's accessible name. Each ring is
at least 3:1 against the window in both themes; an open row hides its summary, so there the tick is the only state on
show.

### Row summaries

These are the words on the right of a closed head. Text in angle brackets comes from outside and is set through
`ui.plain`.

| Step | To do | Working | Done | Needs you |
|---|---|---|---|---|
| Speech engine | `<size>`, downloads once | Downloading · 43% / Unpacking / Installing / Checking with a test clip | `<card>` · ready / Processor · ready | Needs you: the first line of the problem |
| Transcripts folder | Pick where notes go | Setting up the folder | A folder · `<path tail>` / A study library · `<path tail>` | Needs you |
| Programs | `<name>` is missing / 2 are missing | Checking (before the first look only) | All found | — |
| Try one link | Optional · recommended | Working on it | Worked | Didn't work |
| Phone inbox | Optional · needs GitHub | — | Set up / Later (marked later) | — |
| Shortcut | Not made | — | Made by the installer / Made | — |

- `<size>` is today's `size_words(download_total(device))` for the chosen device, in the summary and in the step.
- The engine's working words follow the stage its run reports, one phrase per stage.
- The path tail is the folder's last two parts (`Documents\Transcripts`).
- Every summary is cut with an ellipsis to fit its space (Qt labels do not do this by themselves). The full words are
  the head's tooltip and are in the open step.

### Inside each step

Each step keeps today's controls and words, minus what moves or goes. These are the changes:

- **Speech engine:**
  - It opens with the card line ("Graphics card found: `<card>`" or "No NVIDIA graphics card found: the processor will
    be used.").
  - Then the progress line: words plus a track while downloading.
  - Then "Turns speech into text on this laptop; nothing is sent anywhere." with the free space it needs (today's
    `size_words` for the chosen device), and the download button.
  - While it downloads: **Carry on while it downloads**.
  - Today's device choice, processor note and problems stay.
- **Transcripts folder:**
  - The folder field and **Change…**.
  - Below them, the mode as two choices: **A folder** ("Plain note files, one folder per site. Nothing else to
    install.") and **A study library** ("The same notes with their own history, a table for Obsidian, and an optional
    private backup on GitHub. Needs Git."). Then **Use this folder**.
  - For a library: git identity (name and email, when git needs them) as today.
  - If Git is not found, a line names that need and shows Git's install command with its copy button. It is the same
    row Programs shows. The step cannot finish until Git is found, and it checks again when the window comes back to
    the front, as today.
  - The backup leaves setup. After a library is made, the step says "Folder ready. No backup yet: you can add one in
    Settings." (today's `_LIBRARY_READY`). Settings already holds the backup.
- **Programs:** today's rows (FFmpeg and FFprobe, yt-dlp, Git, Deno), each with its tick, its why, and its action:
  - yt-dlp: today's download.
  - The others: today's install command to copy, plus the paste words.
  - Git shows "optional: needed for a study library" when the mode is a folder.
- **Try one link:** today's field, button and result. Until the engine is ready, it says "Opens once the speech engine
  is ready."
- **Phone inbox:** "Share a post from your phone and it waits here next time. Needs a GitHub account." Then today's
  set-up button (`open_phone`) and **Not now** (today's later mark).
- **Shortcut:** "Made by the installer", or today's button when running without the installer.

### The mode choice, now inside the folder step

The rules of section 5 of the 2026-11-20 design hold, with the question page removed. Everything below applies only
while setup is not done. The screen reopened from Settings never saves the mode.

- **No mode mark yet** (nobody has chosen). When the screen first shows, it saves `KEEP_AS=folder` (the suggested
  choice) and tells `on_saved`, but writes no mark.
  - This fixes a gap: today a fresh settings file says `library`, so Programs would list Git as needed before anyone
    had chosen.
  - Installs that were marked done without the screen (Ariel's own library) never reach this rule, because it does not
    run on the reopened screen.
- **If that save fails:** the choice shows the mode the file holds, and today's save message shows under it. The
  folder step always uses the mode the file holds, so the screen and the file never disagree.
- **A choice the person makes** saves at once and writes the `mode` mark, as today's `_pick_mode` does. Every step that
  depends on it checks itself again. A person who picks a library, leaves to install Git and comes back finds the
  library still chosen.
- **Use this folder** writes the mark if it is not there yet, so a person who kept the suggested folder is marked too.
- **The lock:** the mode cannot change once Try one link has put a link in the line (today's `_mode_locked`, which
  protects a filing in flight). The two choices then show as text.
- **Once setup is done:** the folder step shows the mode as text and no choice, as today.
- **If the settings file cannot be read:** today's notice (`_NO_SETTINGS`), and nothing is saved.

### Footer

- On the left: "Finish works once the three needed steps are done", or "Ready. The rest can wait." once they are.
- On the right: **Finish setup**. It looks inactive until the needed steps are done, but it still takes a press, and an
  early press shows today's flash naming what is left.
- When reopened from Settings, the footer is as today.

### Narrow window

Below the window's `NARROW_BELOW`:

- the list fills the width with 16 px sides;
- the content indent drops to 0;
- the count moves under the heading;
- the folder field and its button wrap as today's pairs do.

There are no two columns any more.

### Keyboard and screen readers

- Each head is a push button. Its accessible name is the step's name and state ("Speech engine, done"), and its
  description says whether it is open.
- Tab goes through the heads in order, entering the open step's controls after its head. When a step's rows are rebuilt
  (Programs after a look), the tab order is set again.
- Enter or Space opens or closes a step. The head handles both keys itself, because a push button outside a dialog
  ignores Enter.
- Focus when a row opens or closes:
  - A row the person opens: focus stays on its head.
  - Focus that was inside a step that folds, or on a button that hides (Carry on while it downloads), goes to the newly
    opened head, or to the folded step's own head when nothing opens.
  - Otherwise focus stays where it is.
- Colours come from the theme tokens, whose text contrast was checked in Task 8.

## Motion

All motion uses Qt's animation classes on the main thread, eased out (`OutCubic` unless named). Nothing waits on an
animation: clicks and keys work throughout. An animation stops at its end the moment its widget is clicked, focused or
hidden, or its window is minimised.

**How it is built in Qt:**

- **The rise.** It animates each part's margins inside its wrapper, never the widget's position: the top margin from
  8 to 0 and the bottom margin from 0 to 8 together, so the wrapper's height never changes and nothing below jumps. The layout resets
  positions on every relayout, and relayouts happen during the first open: the first look, rows opening.
- **Rows open at once** (amended 2026-12-02): a row opening or folding never animates, so no opacity effect is ever
  nested inside a part's own.
- **Effects are removed at their end** (`setGraphicsEffect(None)`), not only the animation deleted. No effect stays on
  a part that holds a text field.

### The first open

When it plays:

- It plays when the setup screen is the first thing shown at app start while setup is not done. That covers the first
  open after the installer and each later start until Finish.
- `app.py` passes `first_open=True` only on the first screen it makes in a run while setup is not done. Its factory is
  shared with the read-only reopen.
- It plays once per run. Showing the same screen again (back from the phone page) does not replay it.
- It does not play when setup is reopened from Settings, on a resize, or on a theme change.

Each part fades from 0 to 1 and rises 8 px, over 450 ms:

| Part | Starts at |
|---|---|
| The heading row | 150 ms |
| The count | 200 ms |
| Each row | 250 ms, then 60 ms apart |
| The group label | 450 ms |
| The footer | 650 ms |

Everything is still by about 1.1 s.

### Inside the screen

- **Opening a row:** it opens at once, and the row that closes folds at once (amended 2026-12-02; it was a 320 ms reveal
  and a 200 ms fold).
- **A step finishing:** its tick fills and pops from 40% to full size over 300 ms (`OutBack`).
- **Working:** the tick's ring turns once every 0.8 s while the step works.
- **The count's track:** it slides to its new length over 200 ms.

### Reduced motion

When Windows' "Animation effects" is off (`SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION)` returns false), nothing
moves:

- every part shows at its end state;
- a working tick is a still ring with a gap;
- rows open and close at once, as they always do.

The setting is read each time the screen is shown, so turning it off applies at the next show. If the call fails,
motion stays on.

### Cost

- A rule in a hidden or minimised window: no animation runs there, and the working ring's timer stops.
- A finished animation is deleted.

## The look rule this amends

The Global Constraints' look uses capital mono section labels with counts. The setup screen's header becomes a 24 px
sans heading with its count beside it, and its one group label has no count. The rest of the window keeps the rule.

## Plan changes

Task 16c is added to milestone 7, before Task 21. It is high risk: it rebuilds the screen that starts the engine
download and creates the transcripts folder, and it changes when the mode is saved.

## Not doing

- Any change to `setup_steps`, the installer, the board or Settings beyond the folder step's Git line.
- Direction 1's welcome page and bar-by-bar waveform, or direction 3's prefilled plan.
- The backup inside setup.
- A window-position animation: Windows already animates a window opening.

## Review record

- **Round 1** (a fresh Opus 5.5 at high, Ariel's pick B, 2026-12-01; record in the hub
  `lanes/review-first-open-design/`): 0 high, 6 medium and 7 low; verdict "approve with fixes". The claims about
  today's code were checked against the source: `_pick_mode` marks at once, `_mode_locked`, and
  `size_words(download_total(device))`. All 13 are fixed above or in Task 16c:
  - M1: the mode is saved only while setup is not done.
  - M2: a choice the person makes is marked at once; a failed save shows the file's mode.
  - M3: the state before the first look, and what "finishes" means.
  - M4: scrolling.
  - M5: how the motion is built in Qt.
  - M6: the suite runs with motion off, and three tests are renamed to what they check.
  - L1: Enter, Space and focus.
  - L2: the lock is restated.
  - L3: the backup tests are replaced by Settings' (in the task).
  - L4: a working step is skipped.
  - L5: summaries cut to fit, the size by device, the engine's stages.
  - L6: ring contrast.
  - L7: the look rule this amends, and how `first_open` is set.
- **Re-check** (the same reviewer, 2026-12-01; `lanes/review-first-open-design/recheck.md`): 12 fixed and 1 partly
  fixed (L3), plus 5 new lows from the fixes; verdict "approve". All 5 are fixed:
  - N1: a failed look ends "Checking…", and the footer follows the Finish rule.
  - N2: the rise keeps the wrapper's height.
  - N3: the two no-motion tests turn motion on and first prove it plays.
  - N4: the test-push tests are retired with the test push.
  - N5: a doubled table header.

## Amendment (2026-12-02): what Ariel's walk found

- A missing program is the Programs step's To do state (an empty ring in `muted`, plain words), as the Row summaries
  table already says; the build showed it as Needs you, so a fresh account opened on a red row.
- Inside the open row it reads the same (Ariel's pick B): each missing program has the empty ring, "Missing" is in
  `text` and "Optional" in `muted`, so only Found (`ok`) has a colour of its own; red stays for a step that failed. The
  folder step's Git line is the same row.
- Try one link reads "Optional · recommended" (spoken "optional but recommended"), and its step text begins "Optional,
  but recommended:", so it is plain that Finish never waits for it (Ariel's ask, pick A).
- The window's title bar follows the theme: `theme.apply` sets Qt's colour scheme, in which Windows draws title bars;
  System hands it back to Windows. The tray reads the taskbar's own shade from Windows' system theme.
- Rows open and fold at once, whatever Windows' animation setting (was a 320 ms reveal with a 200 ms fold). Ariel's
  re-check felt opening rows laggy and uneven: the display runs at 165 Hz and Qt steps a widget animation on its own
  clock, not the screen's, so a row growing by hundreds of pixels moved in uneven steps; a shared 200 ms still felt
  uneven, and rows at once (Windows' animation effects off) felt better (Ariel's go on option A). The first open, the
  tick's pop, the working ring and the track stay: they move a few pixels.
