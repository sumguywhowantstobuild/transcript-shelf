# Study transcriber: task steps (design)

Each task from the [PRD](../PRD.md)'s "Tasks people come to do", step by step, with what goes wrong and what the person
sees. Written before the screens, the prototype and the look (Cadence 1.7.0 method, phase 3). Order: the new and
unbuilt tasks first, riskiest first; the built tasks are then checked against what the tool does.

Sources for the phone route: HTTP Shortcuts site (http-shortcuts.rmy.ch: variables, FAQ, privacy policy, permissions),
GitHub REST docs (issues, rate limits, fine-grained token permissions), all read 2026-11-09. Not confirmed in GitHub's
docs, so not relied on: an email before a token expires, an expiry header, regenerating a token in place. To confirm
at the prototype: whether "Issues: read and write" alone lets the laptop key close an issue (the permissions table
marks closing as needing more than one permission).

## Batch 1: the phone (tasks 2, 4, 16, 32)

Status: draft for Ariel's review, 2026-11-09.

### Task 2: set up the phone (once)

Before: the laptop setup (task 1) has made the private, empty inbox repo.

1. On the phone's browser, signed in to GitHub, Ariel makes the **phone key**: a fine-grained token for the inbox repo
   only, permission Issues read and write, expiry 366 days. GitHub shows it once.
2. Ariel installs HTTP Shortcuts from Google Play (or F-Droid, whose build has no crash reports).
3. Ariel imports the ready-made "Send to transcriber" shortcut from the setup guide, then fills in two values: the
   inbox name, and the key (pasted into a variable marked "treat value as secret" and "exclude stored value from
   exports"). Ariel turns on the app lock.
4. Ariel writes the key's expiry date into the tool's settings on the laptop (one date for both keys, see task 32).
5. Ariel tries it: shares one post. "Send to transcriber" shows in the Share menu; a short "Saved to inbox" message
   follows.
6. On the laptop, the tool shows "1 picked up from your phone" at its next check.

What goes wrong:
- **"Send to transcriber" missing from the Share menu:** the share setting on the variable is off; the guide names the
  tick. On first use Android may hide it under "More"; after that, Direct Share keeps it near the top.
- **"Key not accepted" on the first share:** wrong key, wrong repo or missing permission; the message names which, from
  GitHub's answer (401: key refused; 404: inbox not found or the key can't see it).
- **The key stays on the clipboard:** the guide says to copy something else afterwards; Android 13 and later hides and
  clears copied secrets by itself.
- **A stranger without a GitHub account:** the guide says up front that the phone route needs one; pasting at the
  laptop works without it.

### Task 4: share a post (every day)

1. In TikTok, Facebook, Instagram or X, Ariel taps Share, then "Send to transcriber".
2. The shortcut finds the first link in the shared text (TikTok adds words around its link), and sends it to the inbox
   as one item: the link as the title, the whole shared text as the body.
3. A short "Saved to inbox" message shows; Ariel carries on scrolling. Nothing else happens on the phone.
4. The item waits in the inbox for days or weeks if needed. Ariel can see what is waiting in the GitHub app.
5. When Ariel opens the tool (or it is already open), the item joins the line (task 16 has the laptop side).

What goes wrong, each shown as a **dialog that must be dismissed**, not a short message, so a failed share is never
missed while scrolling:
- **No signal:** "Not sent: no connection. Share it again when you're online." The app has no offline queue.
- **GitHub doesn't answer:** "Not sent: GitHub didn't answer. Share it again in a minute."
- **Key refused (expired or cancelled):** "Not sent: the phone key was refused. Make a new key (setup guide, renewing
  keys)." See task 32.
- **No link in what was shared** (a photo, or text without a link): "Not sent: there's no link in this share." Checked on
  the phone, before sending.
- **The same post shared twice:** both are sent; the tool's duplicate check files it once (task 14).
- **A post from a private account or a friends-only Facebook post:** sent fine; it fails at download on the laptop
  (task 17).
- **Shared by mistake:** task 22.
- **Tags:** none on the phone, to keep it to one tap (my call); Claude proposes tags later (task 29), and pasting at
  the laptop still takes tags.

### Task 16: the laptop collects from the inbox, and when it can't

1. When the tool opens, it asks the inbox for open items with the **laptop key** (kept in Windows Credential Manager,
   never in a file or on screen). It asks again every 5 minutes while open, and whenever the line empties.
2. Each item's link is added to the line, and the line records the item's number in the same step.
3. Only then is the item closed in the inbox. If the tool stops in between, the next check finds the number already
   recorded and just closes it, so nothing is added twice and nothing is lost.
4. The window's "since last time" block says how many were picked up from the phone.

What goes wrong, each a line in the window; the rest of the tool keeps working on pasted links and the line:
- **No internet:** "Phone inbox: can't reach GitHub. Trying again in 5 minutes." Shares stay safe in the inbox.
- **Laptop key refused (expired or cancelled, 401):** "Phone inbox: the laptop key was refused. Make a new one (setup
  guide, renewing keys)."
- **The key can't reach the inbox (403 or 404):** "Phone inbox: the key can't reach <inbox>. Check the inbox name in
  settings and the key's permission."
- **GitHub busy or down (5xx, rate limit):** "Phone inbox: GitHub isn't answering. Trying again in 5 minutes." The
  5,000 requests an hour limit is far above one check every 5 minutes.
- **An item that isn't a link** (made by hand in the inbox): left open, listed once as "Phone inbox: item #N has no
  link; close it on GitHub".
- **No laptop key set up** (pasting only): the phone line doesn't show; nothing is checked.

### Task 32: renew the keys each year

1. Both keys are made on the same day with the same 366-day expiry, and that date is in the tool's settings (task 2,
   step 4). The tool doesn't depend on GitHub sending an email.
2. From 14 days before the date, the "since last time" block says: "Your phone and laptop keys expire on <date>, in N
   days. Renew both (setup guide, renewing keys)."
3. Ariel makes a new phone key with the same settings on the phone's browser, pastes it into the shortcut, and deletes
   the old key on GitHub.
4. Ariel makes a new laptop key; the tool asks for it at a hidden prompt (nothing shown, nothing on a command line)
   and stores it in Credential Manager, then checks it against the inbox once and says "Laptop key works".
5. Ariel updates the expiry date in settings, and shares one post to check the phone side.

What goes wrong:
- **The warning is missed and the keys expire:** every share fails with the "phone key was refused" dialog, so no share
  is silently lost; the window shows "laptop key was refused". Renewing fixes both; shares made after expiry have to be
  shared again.
- **Only one key renewed:** the other still fails with its own message; the settings date then no longer matches, so the
  guide says to renew both together.
- **The phone is lost:** Ariel deletes the phone key on GitHub; until then the most anyone can do is add items to an
  empty inbox. The laptop key is not affected.

Approved by Ariel 2026-11-09.

## Batch 2: knowing it's working, stuck runs, written X posts (tasks 7, 13, 9)

Status: approved by Ariel 2026-11-09.

Found while writing this batch: the download step has **no time limit today** (`download.py` runs yt-dlp with no
timeout), so a download that stalls would hold the line for good, the same failure as the frozen Buzz in another step.
Task 13 covers it.

### Task 7: know it's working

Each step shows only what it knows, never a guess (the engine amendment drops the "almost done" estimate).

1. **Download:** `download, 0:12, 3.4 MB so far` (from yt-dlp's own progress lines). For a short TikTok this lasts a
   few seconds.
2. **Transcribe:** `transcribe, 0:08, getting ready` until the first caption, then `transcribe, 0:43, at 9:23 of 14:46`,
   moving with each real caption.
3. **Filing:** `filing, 0:01` (note checked, written, added to the outbox; seconds).
4. **Done:** a line under the status block, `Filed: <title> (tiktok)`. The backup goes out when the line empties
   (`Backup: 3 notes pushed`, or `backup pending` with the reason).

What goes wrong:
- **A step that shows nothing new for a while:** the time keeps counting, so the screen never looks frozen when it
  isn't; a step with no new progress past its limit is stopped (task 13).
- **No length known for a video** (some live replays): `at 9:23` without "of".

### Task 13: a run gets stuck

1. **Transcribing:** no new caption for 10 minutes, counted from the start of the step, and the run is stopped (engine
   amendment). The link shows under Failed: `transcribe: No new text for 10 minutes, so the run was stopped. The audio
   is kept.`
2. **Downloading** (new): no new data for 5 minutes and yt-dlp is stopped the same way, its children with it. The link
   shows under Failed: `download: No new data for 5 minutes, so the download was stopped.` (my call: 5 minutes, since
   a slow network still sends data and yt-dlp retries on its own within that time).
3. The next link in the line starts at once. A stopped link is not retried by itself, so a run that froze once never
   holds the line again without Ariel seeing it.
4. Ariel types `retry` when ready; a stopped transcription reuses the kept audio.

What goes wrong:
- **The stuck run can't be stopped** (a process caught in the graphics driver): `The stuck run could not be stopped.
  Close this window and open it again; if links still fail, restart the laptop.` The tool itself never hangs on it.
- **The laptop sleeps mid-run:** sleep doesn't count toward the limit (engine amendment), so waking doesn't kill a
  healthy run.
- **Every link after it fails on the graphics card:** each shows under Failed; `retry` after reopening brings them back.
- **The same link sticks again on retry:** it fails again with the same message; that is the point to look at it with
  Claude, not a third automatic try.

### Task 9: save a written X post

1. Ariel shares an X post (or pastes its link). It joins the line like any other.
2. The tool asks for the post's details as usual. When yt-dlp reports no video in the post, the tool asks X's public
   embed service (`publish.x.com/oembed`, no login, no key; tested 2026-11-09) for the post's words and author.
3. The note is filed under `x` with the post's words in place of a transcript: title (the first words), author, link,
   date, tags, review mark `new`. No download, no engine; it takes a second or two (a long post, a few more).
4. **A post with a video** is transcribed as usual, and its words go above the transcript (my call: they are free to
   get and often say what the video is about).
5. **An X Article** (added 2026-12-23): a post whose link leads to an article, or the article's own address with the
   author's name in it. The note is filed under `x` with the article's whole text: title, author, date, headings, lists,
   quotes, code and tables, and each picture's caption. Pictures, videos, quoted posts, dividers, bold, italic and the
   addresses behind links are left out. X is asked the way its own page asks for a visitor who isn't signed in.

What goes wrong:
- **A deleted post, a protected account or a post X won't embed:** fails at step `details`: `This X post can't be read
  (deleted, protected, or X refused).` `retry` tries again; it stays failed if the post is gone.
- **X changes or closes its embed service:** every written post fails with the same message; the video route is
  unaffected. Recheck the service then; a fix is a code change.
- **A long post** (changed 2026-12-23, checked with real long posts): the embed cuts it short, so yt-dlp is asked once more
  for X's own answer, which holds the whole text (a few seconds, a minute at most). If that can't be had, the note keeps
  the preview and a line after it says the words may be cut short.
- **Threads:** only the shared post, not the whole thread (Ariel's pick, 2026-11-06: words and author).
- **A written or photo-only post from Facebook or Instagram:** not covered (Ariel named X only). It fails at step
  `download`: `No video in this post; only X's written posts are saved as text.`
- **An article X does not give** (or a post that only links to someone's article): fails at step `details`: `This link
  leads to an X Article the app couldn't read. Open the link to read it on X.` No note is made, and `retry` tries again.
  An article over 300,000 characters fails the same way; it is never cut.
- **An address that starts with `x.com/i/article`** carries the article's own number, which X can't be asked by: `This
  link leads to an X Article, but the app can't read this kind of link. Share the post the article came with instead.`
- **A part of an article of a kind the app doesn't know:** the article is saved, and a last line says a part is missing.

## Batch 3: the gaps (tasks 17, 22, 23)

### Task 17: a video the tool can't download

Decided by Ariel 2026-11-09: option A, drop the file into the window. Rejected: letting yt-dlp use the browser's
logins (puts account logins within the tool's reach, platforms can lock accounts, the design ruled cookies out);
a clear reason only (those videos would be lost).

1. The link fails at `download` with a reason that says which kind, from yt-dlp's message: `removed or private`,
   `needs a login`, or `the site changed; try again tomorrow` (yt-dlp updates itself each time the tool opens), and
   otherwise the general failure.
2. Ariel gets the video as a file: saved from the app where it allows, a screen recording, or any recording that never
   had a link (a course, a meeting).
3. Ariel drags the file into the window, which types its location, optionally followed by the original link and tags,
   and presses Enter. The item joins the line like any other.
4. When its turn comes, the tool copies the file into a fresh run folder (the original is never moved or changed),
   transcribes it, and files it. With a link, the note goes under that link's site, records the link, and the duplicate
   check runs on it; without one, it goes under `other`, titled from the file name.
5. If the link was listed under Failed, it leaves the list once the file is filed.

What goes wrong:
- **Not a video or audio file, or unreadable** (including a cloud file not yet downloaded): fails at `transcribe`:
  `That file can't be read as video or audio.`
- **The file was moved or deleted before its turn:** `File not found: it was moved or deleted after it was added.`
- **A folder dropped instead of a file:** refused at once: `Drop one video or audio file, not a folder.`
- **The same video dropped twice without a link:** filed twice (no id to compare); with the link, the duplicate check
  stops it.
- To check at the prototype: that dragging a file into the window types its location as one line, quoted when it has
  spaces.

### Task 22: remove a link added by mistake, before it runs

Decided by Ariel 2026-11-09: option A, numbers and `remove`. Rejected: `undo` for the last one only (no help once
more have gone in after the mistake, likely after a burst of shares).

1. The window numbers the waiting links: 1, 2, 3 in the order they will run.
2. Ariel types `remove 3`. The window answers `Removed: <link>` and renumbers the rest.
3. From the phone, before the laptop collects it: Ariel closes the item in the inbox in the GitHub app; the tool only
   collects open items, so it never arrives.

What goes wrong:
- **A number that isn't waiting** (already running, done, or never there): `Nothing waiting at number 7.` The running
  link can't be removed; it finishes, and its transcript is deleted with task 23.
- **The list moved since Ariel looked** (a phone share arrived): numbers only change by adding at the end or removing,
  and the answer names the link removed, so a wrong one shows at once; Ariel pastes it again to put it back.
- **A failed link:** `clear` stays the way to drop failed ones.

### Task 23: delete a transcript I don't want

Decided by Ariel 2026-11-09: option A, ask Claude. Rejected: deleting by hand with the tool committing the deletion
itself (the tool would commit changes it didn't make, so a mistaken delete or an Obsidian sync glitch would be saved
and pushed unnoticed).

1. In a session Ariel says "delete the transcript about X". Claude names the note it found (title, site, date) and
   waits for a yes.
2. On the yes, Claude deletes the note, adds the video to a small **deleted list** in the transcripts repo (site, video
   id, date), and commits exactly those two changes, as with marks and tags. The tool's next push carries the commit.
3. A later share or paste of the same video is refused: `You deleted this on <date>. Paste it with "again" to file it
   anyway.` (`<link> again`, with tags after it if wanted.)

What goes wrong:
- **Claude finds several matches:** it lists them and asks which; nothing is deleted on a vague match.
- **A note deleted by hand in Obsidian:** at start the tool says `1 transcript deleted by hand: ask Claude to finish
  deleting it` until a session commits the deletion; the tool never commits it itself.
- **The note is still waiting for the tool's batch:** Claude says "still being saved, try again after the batch", as for
  marks and tags.
- **Deleted by mistake:** the text is still in the repo's history; Claude restores it on request and takes it off the
  deleted list.
- **Gone from GitHub's history too:** not done (rewriting history isn't worth it for transcripts of public videos); a
  one-off job together if ever needed.

## Batch 4: the built tasks, checked against the code (2026-11-09)

Read from `app.py`, `console.py`, `line.py`, `worker.py` and `download.py` on `build/m3-filing` (b27575e).

Matching the steps: task 3 (settings file), 6 (paste with tags), 14 (`already in the line`, `Already filed as
<path>`), 15 (`backup pending: N commits`, the reason told once), 19 (a missing program or repo is named, pasted links
are refused with `Fix the start-up problem first`), 20 (only notes whose content still matches their hash are
committed), 21 (the line is reopened and an in-progress link retried once), 26 (YouTube times link to the video).

Gaps found, each going to the screens or the plan:
1. **Only 4 links show under Waiting and under Failed**, the rest as `... and N more`. With `remove 3` (task 22), every
   waiting number must be reachable, and every failure's reason readable. To the screens.
2. **`retry` and `clear` act on every failed link at once.** To match `remove 3`: `retry 2` and `clear 2` for one,
   the bare word for all (my call: one way of pointing at a link everywhere). To the plan.
3. **"Already open" and a bad settings file print a message and exit**, so from a shortcut the window closes before the
   message can be read. The message must stay until a key is pressed. To the plan (Task 12 makes the shortcut).
4. **A filed link says `Filed <path>`**, not its title and site. To the screens.
5. **No "since last time" block**, and `Done:` counts only this run (task 5). To the mockups.
6. **The download has no time limit** (found in batch 2, task 13). To the plan, with the Buzz task.

## Kind of window

Decided by Ariel 2026-11-09: **C, a desktop window with buttons** (its own window from the Start menu or a shortcut,
no terminal), from three mockups of the same moment. Rejected: A, the plain text window with numbers (everything typed);
B, a text window with panels on Textual (still a terminal). Reason: used every day and installed by strangers once
open source (Ariel's rule, "Best design, not smallest change"). The engine, filing, backup, line and settings stay;
the window part is rebuilt.

Toolkit, decided by Ariel 2026-11-09: **Qt through PySide6** (LGPL-3.0, 6.12.0, about 78 MB for PySide6-Essentials on
Windows, read from PyPI 2026-11-09): file drop, tray icon and Windows notifications built in, native look, high-DPI and
screen-reader support. Rejected: Tkinter (plainer; file drop needs tkinterdnd2, MIT, 66 stars, and notifications another
add-on); Flet (Apache-2.0, 1.1.2; desktop client fetched separately at first run, size unconfirmed; drop from Windows
unconfirmed, its request closed 2025-03-06; fast-changing). Consequence for the plan: the tool is no longer standard
library only; PySide6 is pinned by version and hash like the engine, and CI installs it.

## Layout

Approved by Ariel 2026-11-09, as rough screens of six states: first open; an everyday run ("since you last opened it"
as four counts, then Now, Waiting, Failed, Filed today with "Open in Obsidian"); notices stacked at the top, each with
its fix; a start-up problem that keeps the window open and keeps added links for later, with a second launch bringing
the window to the front; replies under the add bar (added, already filed with "Open note", already waiting, deleted
before with "File it anyway", not a link); closing while busy asks first and offers to keep working in the tray, with
a Windows notification when all is done. Every row carries its own buttons (Remove; Retry, Drop file, Clear) and its
number. Not drawn yet: a settings screen and the first-time phone setup screen.

### Look and arrangement

Decided by Ariel 2026-11-10, after six design rounds: **the I+B look in the M · Board arrangement** (round 6). This
replaces the C+H board picked on 2026-11-09. Rejected in round 6: N, a table with a marker bar; O, a table with a side
panel; P, a log.

**Look** (I · Instrument from round 3, mixed with B · Signal from round 1):
- Dark graphite by default, with a light theme; one amber accent (`#F2B65A` text on dark, `#8A4B00` text on light, so
  text passes 4.5:1; `#F2A93B` / `#E8A23A` as a fill). Red only for errors, blue only for information.
- Light theme, picked by Ariel 2026-11-10 (palette A, "crisp white and cool grey"), in place of I's warm off-white,
  which read as paper: window `#FFFFFF`, bars `#F3F4F6`, panels `#F6F7F9`, hairlines `#E3E6EA`, lines `#CDD2D8`, text
  `#16181D`, muted text `#59606A`, selection tint `#FCEFD9`, danger `#B42318`, ok `#1F7046`, info `#1F5FA8`. It is the
  cool twin of the dark graphite, so both themes read as one app. Rejected: B, cool slate; C, stark white and black.
- IBM Plex Sans for text and IBM Plex Mono for labels, counts and times (SIL OFL 1.1, so both can ship inside the app;
  the Plex name is reserved, so a changed copy must be renamed).
- Thin lines, small corners, compact rows; outlined buttons; section labels in capital mono with their count beside
  them.
- Notices carry an `ERROR`, `WARN` or `INFO` tag, the problem in one sentence and the button that fixes it.
- Progress is a bar of blocks, with a brighter leading block as the marker of where the video is.

**Arrangement** (M · Board):
- Heading, one row (layout B, picked by Ariel 2026-11-10 during the prototype try, over A a band under the heading, C
  below the warnings, D the box first with counts under it, and E at the top of Waiting): the add box ("Link or video
  file", Add) on the left, filling the space; then the counts since the window was last opened, in short words (from
  phone, filed, need you, waiting, the backup state), with "Since you last opened it" and the time as their tooltip and
  the backup's full sentence as its tooltip; then settings. When the window is too narrow for a comfortable box beside
  the counts, the counts drop to their own line under it, led by "SINCE" and the time, with the backup's full sentence.
- The reply to the last add on a thin line right under the heading, with its button (Open note, File it anyway) when it
  has one; hidden until there is a reply.
- Notices under the reply line, stacked, each with its fix; they never move the add box.
- Now, under the notices: the step, the site and title, the block bar, and "at 9:23 of 14:46" with the percentage; when
  idle, "Idle. New shares from your phone start on their own."
- Three lists side by side: Waiting (number, title, site or tags, Remove), Needs you (number, title, site, reason,
  Retry, Drop file…, Open link, Clear; they wrap to a second line in a narrow column) and Filed today (title, site,
  how long ago, with "Open in Obsidian").
- Window made narrow: the add box and settings on the top row, then a counts line led by need you, the reply line,
  notices stacked, a short Now line, then the three lists as tabs with their counts.

### Screens for tasks 1 to 8

Approved by Ariel 2026-11-10, drawn as working mockups in the board look, light and dark, from the steps above.
- **Everyday (5, 6, 7):** the heading shows what happened since the window was last opened (from the phone, filed, need
  you, waiting) and the backup state, which reads "Backup goes out when the line empties" while notes wait. Now shows the
  steps as chips (Download, Transcribe, File; Get post, File for a written X post) and each step's own progress only:
  MB so far, "getting ready", "at 9:23 of 14:46" with the block bar, "at 9:23 · length not known", "checking and writing
  the note", with the step's time counting. Filed rows show title, site and tags (closes gap 4). Replies under the add
  bar: added as number N with its tags, already filed with "Open note", already running, already waiting as number N,
  not a link; a filed link replies "Filed: <title> (<site>)" with "Open note", and the line emptying replies "Backup: N
  notes pushed".
- **First setup (1):** six steps, done in any order, kept if the window is closed: Programs (FFmpeg and FFprobe,
  yt-dlp, Git; Deno optional, for YouTube), Speech engine (graphics card shown, 1.5 GB download with block bar, every file
  checked, then a test clip), Transcripts folder with an optional GitHub backup and a test push, Phone inbox (optional:
  inbox name and laptop key, checked, kept in Credential Manager), Shortcut (Start menu, desktop), Try one link (recommended, not
  needed). Finish needs Programs, Engine and Folder. Each step's failure shows in its panel; the rest carries on.
- **Settings (3):** opens in place of the board from the gear; the line keeps running. Folder, backup address with a
  test, inbox, laptop key ("Replace key…", never shown), one expiry date for both keys with the days left, words that
  come out wrong (add and remove; new transcripts only), programs found. Save and Cancel; leaving with unsaved changes
  asks first. It writes the same settings file, so hand edits keep working; a bad line shows as a notice naming the
  line, and the window stays open (closes gap 3). Left out on purpose: the speech model (fixed) and program locations
  (found on their own, changed only in the file).
- **Phone (2, 4):** the laptop lists the six setup steps, with the inbox name to copy and the expiry date, and ticks the
  last step itself when the first share arrives ("Check now" checks at once). On the phone: "Send to transcriber" in the
  Share menu, then "Saved to inbox". Failures are boxes that must be dismissed: no connection, GitHub didn't answer, key
  refused, no link, and (added here, task 2's "key not accepted" case) "the inbox wasn't found, or the key can't see
  it". Only the words are ours; HTTP Shortcuts draws the boxes.
- **Told while away (8):** one Windows notification when the line empties (what was filed, what needs you), and one at
  once when something newly needs you (a failure, a stuck run, the phone inbox); nothing per filed link and nothing while
  the window is in front. Clicking it opens the window at the part that needs you; Windows' notifications carry no
  buttons here. Do not disturb holds them, and the board keeps everything. Tray icon: plain when idle, amber dot while
  working, red dot when something needs you; its menu shows the status line, "Open Transcriber" and "Quit". Closing while busy asks: keep working in the tray, quit now (carries on next time), or cancel.

Found while drawing, to the plan: the note checker lives in Ariel's notes hub, so a stranger's setup has none. The plan
must decide whether the checker ships with the tool or is skipped when absent.

### Screens for tasks 9 to 20

Approved by Ariel 2026-11-10, drawn the same way.
- **Written X post (9):** the note in Obsidian: title from the first words, then author, link, date, site, tags and
  review mark, and the post's words. A post with a video puts its words above the transcript. A long one is saved
  whole (since 2026-12-23); if only X's preview could be read, a line after its words says they may be cut short. A
  post that can't be read makes no note and fails as written in task 9. On the board it runs as Get post, File.
  An X Article (since 2026-12-23) runs the same way: the article's title, then author, link and date, and its whole
  text with its headings, lists, quotes and code.
- **From a command (10):** `transcriber add <link> [tags]` puts a link in the line and returns at once, open window or
  not; `--file <list>` adds one link per line. `transcriber run <links>` does the work and waits, for an automation that
  needs the result, and refuses while the window is open so two never work at once. Answers match the window's replies.
  Exit numbers: 0 all added or filed (already filed counts), 1 a link failed (run only; it waits under Needs you), 2
  some input was not a link (the rest still added), 3 can't start now (window open for run, setup unfinished, or
  something missing at start). Links added this way show on the board as "from a command".
- **Backlog (11):** no screen; a guide: ask each app for "Download your data" as JSON, Claude turns the saved and liked
  lists into one link per line, `add --file` queues them (already filed ones skipped), the rest shared by hand.
- **Failures (12, 13, 17):** each Needs you row shows its step as a tag (`DOWNLOAD`, `TRANSCRIBE`, `DETAILS`), the reason,
  and Retry, Clear, for download failures Drop file…, and for a row that has a link Open link, which opens it in the
  browser (an `http://` one as `https://`) and leaves the row as it is, or says "That link could not be opened.";
  Retry all and Clear all sit in the list's header (closes gap 2). A stuck run moves to Needs you and the next link
  starts; its Retry reuses the kept audio. "The stuck run could not be stopped" is an error notice. Drop file…
  opens a picker and types the file and the original link into the add bar; the failed row says the file is in the line
  and leaves once it is filed. A recording with no link goes under other; a folder is refused.
- **Already in (14):** already filed (with "Open note"), already waiting as number N, already under Needs you as number
  N (press its Retry).
- **Backup (15) and phone inbox (16):** notices at the top of the board, as worded in tasks 15 and 16, each with its fix
  button. New: "Backup paused" while the transcripts repo is in the middle of a merge (the commit step already refuses
  then; now it says so).
- **Opened again (18):** the same window comes to the front, its reply line saying "Already open: brought to the front."
  If the first copy doesn't answer, an error box says so (wait, or end it in Task Manager; the line is kept) and stays
  until OK (closes gap 3 for this case).
- **Missing at start (19):** an error notice naming what is missing (yt-dlp, FFmpeg, the speech engine missing or out
  of date, the transcripts folder), with "How to fix" and "Check again"; links added or shared meanwhile are kept and
  start once it is fixed. A missing Deno is a warning only.
- **Fixed by hand (20):** an info notice, "Left for you", naming the note changed after it was filed, saying the tool
  left it out of the backup and to ask Claude to save it; it stays until a session saves it, like "deleted by hand".

### Screens for tasks 21 to 32

Approved by Ariel 2026-11-10, drawn the same way; tasks 27 to 30 (and 23's deleting) as sample conversations, since
they happen in a Claude session.
- **Carrying on (21):** after a crash, restart or power cut, "since you last opened it" says how it closed, the link that
  was running starts again once (a "started again after a stop" tag on Now; a second stop sends it to Needs you), every
  waiting link is there, unsaved notes go out with the next batch, and phone shares made meanwhile are collected.
- **Remove (22):** each waiting row's Remove; the reply names the link and says to paste it again to put it back. From
  the phone, before collection: close the item in the GitHub app (guide).
- **Deleted (23), on the board:** a deleted video pasted or shared again replies "You deleted this on <date>: <title>"
  with "File it anyway"; filing it takes it off the deleted list. "Deleted by hand" is an info notice that stays until a
  session finishes the deletion. The deleting itself is Claude's, as in task 23.
- **Obsidian (25, 26):** a Bases table shipped with the transcripts repo: views New, Seen, Studied and All (by review
  mark), a platform filter, a tag filter set by clicking a tag, sorting by length or transcribed date, the title opening
  the note. The graph view with Tags on clusters by shared tags. In a note, YouTube times link to that moment; on other
  sites they are plain text and the note says why. Bases is a core plugin since Obsidian 1.9 (checked 2026-11-10);
  Dataview was not chosen (a community add-on whose current line has long been marked beta).
- **Renew keys (32):** the board's reminder opens Settings at a four-step panel: new phone key (guide, marked done),
  new laptop key (pasted, checked against the inbox once, saved in place of the old), new expiry date, one test share
  checked with "Check now". Finish names any step left and warns that an old key stops on its date. This replaces task
  32's hidden prompt with a masked field in the window.
- **Updates (31):** Settings lists how each part stays current: Transcriber (a "check for a new version" that looks at
  the project's releases page), yt-dlp (updates itself at each start), the speech engine (fixed and checked by
  fingerprint; a new Transcriber says when it needs a newer one and the setup fetches it), FFmpeg, Git and Deno (their
  own installers; checked at each start).
- **New laptop (31), a guide:** empty the line on the old one; install and run setup; bring the transcripts back from
  the GitHub copy and pick that folder; make a new laptop key (keys are never copied) and delete the old one's; the
  phone needs nothing.
- **Stop using it (24), a guide:** what stays (the transcripts folder and its GitHub copy, plain text); empty the line;
  uninstall Transcriber, which removes its working folder, the speech engine and the laptop key; uninstall Buzz and any
  program installed only for this; uninstall HTTP Shortcuts; delete both keys and the inbox repository on GitHub.
- **Asking Claude (27 to 30, and 23):** "anything new?" lists new notes one line each from their details, goes through
  the ones picked and marks them studied, the rest seen, as one commit; a question is answered from matching passages,
  each point naming its video and time; tagging proposes tags from opening passages, names new tags as new, and writes
  only what is confirmed; "what connects" explains each link in a line; judging follows the agreed format, read-only
  until a yes, which writes one pending lesson; deleting names the match and waits for a yes, then deletes the note and
  adds it to the deleted list in one commit.

Found while drawing, to the plan: how Transcriber is installed and uninstalled is not decided; tasks 24 and 31 lean on
it (an uninstall that removes the working folder, engine and laptop key; a version the window can show and check).

## Prototype try (2026-11-10)

A throwaway PySide6 6.12.0 window in the board look (IBM Plex bundled, both themes, light in palette A), running
pretend links only: download about 3 s, getting ready 2.5 s, transcribing 18 times faster than the video, filing 1 s;
a stuck limit of 30 s standing in for 10 minutes; tray icon, Windows notifications, file drop, the close question.
Kept outside the repo and deleted afterwards. Tried by Ariel:
- **Now panel:** the steps, their wording and pace felt right; no change.
- **Stuck run:** the counting clock showed it was still alive, and the stop to Needs you was clear; no change.
- **File drop:** the dropped file's location appeared in the add box as one line, in quotes (the check task 17 asked
  for). Confirmed.
- **Notifications:** "A link needs you" and "All done" came at the right moments, only while the window was in the
  background, and the wording was clear; no change.
- **The close question:** closing mid-work asked clearly; "keep going in the tray" hid the window with a "Still working"
  notification, and the tray icon brought it back; no change.
- **Light theme:** the warm off-white read as paper; replaced by palette A (see Look and arrangement).
- **Add box:** it sat along the bottom; Ariel asked for it at the top, saw five placements and picked B, the add box
  inside the heading row (see Look and arrangement). Moved in the prototype and in every drawn screen. Tried by Ariel:
  the row felt right, and the counts dropping to their own line on a narrow window was fine.

## Phone route try (2026-11-17)

Tasks 2 and 4 tried for real before planning them, on Ariel's Android phone, with a throwaway private inbox repo and a
fine-grained key limited to its issues (7 days), both deleted afterwards. The share button was HTTP Request Shortcuts
(the Play listing's name for HTTP Shortcuts by Waboodoo, MIT, 4.10.0), imported from a ready-made file through the
app's import link, with the key typed into a secret variable kept out of exports. This test button sent the whole
shared text unchanged, to see exactly what each app shares; the real button still finds the first link (task 4).

- **Setup:** the import link opened the app and imported the button and both variables in one tap. Direct Share has no
  box of its own in this version: "Show as app shortcut on launcher" turns it on, and it was ticked by the import. The
  setup guide names that box.
- **Sharing:** the button was in the Share menu of TikTok, Instagram, Facebook and X; each share showed "Saved to
  inbox" and arrived as one issue. No change.
- **What each app shares:** the link alone, one line, no words around it (TikTok included, against the guess in task
  4; finding the first link stays, since other apps or versions may add words):
  - TikTok: a short link, `https://vt.tiktok.com/<code>/`, which redirects to the video page.
  - Instagram: `https://www.instagram.com/reel/<id>/?rpxt=<code>`.
  - Facebook: a short link, `https://www.facebook.com/share/v/<code>/`.
  - X: `https://x.com/<user>/status/<id>/video/1?a=<code>&s=09`.
- **Each link works in the tool's downloader:** yt-dlp 2026.10.26 read all four without logging in (Instagram
  included); the Facebook short link resolved to the watch page. TikTok answered "503 Service Unavailable" on the
  first read and worked on both retries, the second time this has been seen (see the parked TikTok retry).
- **Duplicates:** the same post shared twice is still filed once, since the duplicate check compares the platform
  and the video's own id, not the link (checked in the code).
- **Reading the inbox:** a first look through the issue list showed one item of four; reading the issues straight
  from GitHub's REST API a minute later showed all four. The laptop side (task 16) reads them the direct way, and
  never treats a short list as final within the same minute.

For the plan:
- **Tracking codes in saved links:** Instagram's `rpxt` and X's `a` and `s` codes stay in the link the note stores
  (yt-dlp keeps them in the page address). They can tie a link back to the person who shared it. Drop them before
  filing; a small change with a test per platform.
- **TikTok's passing "503":** a second sighting. Retry the read once after a short wait before calling the link
  failed.

## Install, uninstall and the note checker (decided 2026-11-17)

Both left open while drawing (tasks 1, 24 and 31), decided by Ariel 2026-11-17 ("proceed as recommended").

**The note checker ships with the tool** (option A). The transcript rules move out of the notes hub into the tool,
which becomes their one home: the tool checks every note before writing it, and a session that edits a note checks it
with the tool's own command. The hub's transcript section is replaced by a pointer. Rejected: B, the hub's checker when
present and a copy otherwise (two copies of the rules that can drift apart); C, no check without a hub (strangers' notes
would go unchecked). Front matter is read with PyYAML's safe loader, now a runtime dependency pinned with hashes like
PySide6.

**Installed as a packaged app with a per-user Windows installer** (option A). PyInstaller bundles the tool into one
folder (onedir, so the Qt libraries stay replaceable as the LGPL asks), with two programs in it: `TranscriberApp.exe`,
the window, and `transcriber.exe`, the command for `add`, `run` and `check` (task 10); Windows file names ignore case,
so the two need different names, and the Start menu entry is simply "Transcriber". An Inno Setup installer puts it in the
user's own programs folder (no administrator rights), adds the Start menu entry and an optional desktop shortcut, and
lists it under Windows' installed apps. Uninstalling removes the program, its working folder, the speech engine and the
laptop key in Credential Manager, and never touches the transcripts folder or its GitHub copy. One version number lives
in the code and is written into the program and the installer; Settings compares it with the project's latest release.
Rejected: B, Qt's own packager (slow builds, behind on versions); C, an MSIX package (cannot remove the key on
uninstall, moves the working folders); D, a developer install from GitHub (strangers need developer tools, no installed
app entry). Checked at source 2026-11-17: PyInstaller 6.22.3 (GPL-2.0 with an exception for bundled apps, supports
Python 3.14), Inno Setup 7.1.1 (its own free licence).

**The speech engine stays a download, never bundled.** The installer carries no engine: PyAV's Windows build bundles GPL
codecs, so shipping it inside the installer would bring GPL duties, and the setup step downloads it as the engine
amendment says. An installed app has no Python of its own for the engine, so the setup first fetches a standalone
CPython 3.14 build (python-build-standalone's `install_only` archive, the builds uv uses), checked against a SHA-256
pinned in the setup, into `engine\python\`, and installs the pinned engine packages straight into that Python, with
no separate `venv\` (a venv records its base Python's full path, which would break when the setup renames
`engine.new\` to `engine\`; the standalone build is made to be moved). The helper runs as
`engine\python\python.exe -I`; nothing else in the amendment changes. Rejected: python.org's embeddable package, whose own documentation says installing
packages with pip is not supported there (checked 2026-11-17); installing uv to fetch Python, since uv does not
document checking the Python it downloads, and the setup already pins every file it fetches.

**Signing, before going public, not now.** An unsigned installer makes Windows show "Windows protected your PC" on
first run (More info, Run anyway); fine for Ariel's own use. On the release checklist: apply to SignPath Foundation
(free for open-source projects, at their discretion), otherwise a code-signing certificate (about $150 to $300 a year).
Microsoft's own signing service takes only people in the USA or Canada. Publishing to winget goes on the same checklist.
