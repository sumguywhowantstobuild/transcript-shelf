# Changelog
All notable changes, newest first. The format follows [Keep a Changelog](https://keepachangelog.com).

## [0.3.3] - Unreleased

A small update to the early preview, so it is a pre-release too. X Articles are now saved in full. The installer is
still not signed, as for 0.3.2.

### Added
- An X Article is saved with all its text, its headings, lists, quotes and code. Share the post it came with, or paste
  the article's address when it has the author's name in it. An address that starts with x.com/i/article can't be read.
  Pictures, videos, quoted posts and the addresses behind links are not saved.
- **Open link** on the rows under Needs you opens the link in your browser.

### Fixed
- A link to an X Article the app can't read now says so, instead of saying that the video may be private or removed.
- A title or a piece of code made to run as a command in the Obsidian plugin Templater is now saved so that it can't.

To save an article that failed before, press **Retry** on its row under Needs you.

## [0.3.2] - Unreleased

A small update to the early preview, so it is a pre-release too. Long X posts are now saved whole. The installer is
still not signed, as for 0.3.1.

### Fixed
- A long X post is saved with all its words. Before, a post over about 280 characters was cut short and ended in "…".
  This also covers the words saved with an X video.
- When only X's shortened preview of a post can be read, the note now says that its words may be cut short and that the
  post's own page has the whole of it.

Notes you already have stay as they are. To replace one that was cut short, add its link again: the app says it is
already filed. Press **Read**, then **Delete…**, and add the link once more; in a study library, then choose
**File it anyway**.

## [0.3.1] - Unreleased

A small update to the early preview, so it is a pre-release too. By default, closing the window no longer stops
Transcript Shelf: it keeps running in the tray, so links you share from your phone keep being filed. The installer is still not signed,
as for 0.3.0.

### Changed
- Closing the window keeps Transcript Shelf running in the system tray. It goes on filing links and checking your phone
  inbox; before, closing it while nothing was running quit it, and phone shares waited until you opened it again. The
  first time, a notification says it is still running and how to quit. To quit, right-click its icon in the tray and
  choose **Quit** (it still asks first while links run or wait).
- Settings has **When I close the window**: **Keep running in the tray** (the new default) or **Quit**, which closes
  the app as before.

### Fixed
- Shutting down or signing out of Windows with Transcript Shelf open closes it cleanly, without hiding it to the tray or
  asking about running links first; when it was running in the tray, the next open no longer says it closed
  unexpectedly.

## [0.3.0] - Unreleased

The second early preview, so it is a pre-release too. You can now delete a note and finish a hand change from the app
itself, open a note in Obsidian from the Read panel, and the setup pages say more about what to do next. The installer
is still not signed: Windows SmartScreen warns before it runs, as it did for 0.2.0, and
[What Windows shows](docs/SETUP.md#what-windows-shows) gives the ways to let this one file through, after its
fingerprint matches.

### Added
- **Delete…** in a note's Read panel. It asks first, naming the note. In a study library the note leaves your folder but
  stays in the library's history: the line that says it was deleted has **Bring it back**, and pasting or sharing its
  link again offers **Bring back my note** beside **File it anyway** (while the video is still online). A note you
  had edited by hand is saved to the history first, so it comes back with your edits. When no saved copy can be found,
  the reply says so and offers **File it anyway**, which transcribes the video again.
- In a plain folder, **Delete…** sends the note to the Windows Recycle Bin. When the Recycle Bin cannot take it (it is
  off for that drive, or too small), nothing is deleted and the app says why; the app never asks Windows to delete a note
  for good, and if Windows does delete one for good anyway (for example after you answer Yes to Windows' own warning),
  the reply says so.
- Notes changed by hand are finished with buttons in the app. A note deleted in Obsidian or File Explorer shows
  "Deleted in your folder" with **Finish deleting** and **Bring it back**; a note you edited shows **Save my edit**; a
  renamed or added note shows **Save the new name** or **Save it**. Each notice names the notes it will act on (up to
  five), and nothing is saved until you press its button.
- **Open in Obsidian** in the Read panel. On the board, a row's **Open note** now opens in Obsidian when Obsidian knows
  your folder, and in Windows' own app for `.md` files when it does not or when Obsidian is not installed. (The Filed
  today header already had **Open in Obsidian**.)
- **Copy folder** in the Read panel: when Obsidian does not have your folder as a vault yet, **Open in Obsidian** there
  says what to do and **Copy folder** puts the folder on the clipboard, as the board's reply already did.
- When `deleted.json` cannot be read, its notice offers **Show in folder** and **Bring back the last saved copy**, which
  restores the file from the library's history.
- Each release is now also checked on the clean test machine from the newest published release (a pre-release counts):
  it is installed, upgraded to the new build, stepped back to, and uninstalled, keeping the made-up settings, line and
  key.

### Changed
- The phone page tells you what to do first: until a laptop key is saved it says to make a private, empty inbox
  repository on GitHub and then a key that can read it, with a **How to make these** link to the phone guide. Once a
  key is saved its box shows "Saved. Paste a new key only to replace it." instead of asking for one. The page counts
  five steps; seeing the first share arrive is an optional sixth. It says "Phone setup is done" once the inbox name and
  laptop key are saved too, and says what is missing when the steps are ticked without them.
- The phone guide spells out making the inbox and the laptop key, the HTTP Shortcuts lock, the share switch that puts
  Send to Transcript Shelf in the Share menu, and the app's name on Google Play.
- First setup's folder step says "Waiting for the yt-dlp download to finish, then preparing the folder…" while it waits
  for that download, and a button that cannot be pressed now looks disabled.
- A reply that is longer than one line wraps onto up to four lines instead of being cut off at the first.
- The download page reads properly on a phone.
- The guides say that deleting a note happens in the app, and that uninstalling never deletes your transcripts.
- The way back in `docs/UPKEEP.md` counts a pre-release as an older release to go back to, and skips a withdrawn one (a
  release whose notes have a line starting with the word Withdrawn).

### Fixed
- Read says a note is gone ("This note isn't in the folder any more.") when it was deleted or moved, instead of saying
  it does not match the transcript rules, and its warning box is wide enough to read.
- Rare symbols in titles (such as the Cham sign some X posts use as decoration) are drawn instead of an empty box, and
  shortening a long title never cuts an emoji in half. This is for Windows 11; on Windows 10 (untested) such a symbol
  may still show as a box.
- A note renamed in Obsidian before it was deleted is still recognised by its own front matter, never by its file name,
  so it can be brought back from the library's history.
- Programs the app starts by name (such as `git`) are started only from their full path in a folder of your `PATH`,
  never from the folder you happen to be in.
- The backup's repository is checked to be private again for each push: a "private" answer is used for one push, and
  only within a few minutes of its check, where before it was kept until the app was closed.
- Programs the app starts no longer get `SSLKEYLOGFILE`, which would make them write their TLS session secrets to a file.

## [0.2.0] - Unreleased

The first public release, an early preview. The installer is not signed yet: Windows SmartScreen warns before it runs,
and Smart App Control or a work PC that blocks unsigned apps will not run it at all.
[What Windows shows](docs/SETUP.md#what-windows-shows) gives the ways to let this one file through, after its fingerprint
matches. A signed installer and a winget listing come later.

### Added
- The download page, https://transcript-shelf.arielmaningas.com/: what the app does, every place it contacts, what
  Windows will show, the download with its size, date and SHA-256 fingerprint, and a first-run guide. It runs no script
  and loads nothing from another site, and its values come only from the published release after the installer was
  checked against its fingerprint and its build record.
- Releases are built only from a tag on `main` after every check on that commit passed, from the installer that was
  install-, upgrade- and uninstall-tested, with a build record (an attestation) that GitHub signs and that names the
  tag, the commit and the installer's fingerprint.
- Settings: when **Check for a new version** finds a newer one, **Open the download page** opens the page's download
  screen in your browser.
- Each release's installer is checked on a clean test machine for an upgrade and a step back (a newer build of the
  same code installed over it, then it installed over that newer build), keeping the settings, the line of waiting
  videos, a made-up key and the transcripts; `docs/UPKEEP.md` "Going back" describes that way back.
- Transcript Shelf is open source under the MIT licence, with a security policy (`SECURITY.md`) and a private way to
  report a vulnerability.
- A desktop window replaces the console tool. An add box at the top takes pasted links (with optional tags), and the
  board shows what is running now, what waits, what needs you and what was filed today, with Retry, Clear and Remove
  on each row and counts of what happened since you last opened it. It has a dark and a light look, a tray icon, a
  notification when everything is done or something needs you, and a question when you close it mid-work. It carries
  on after a close, a crash or a power cut.
- The speech engine is a download set up by Transcript Shelf (checked against pinned fingerprints, on a graphics card or
  on the processor) instead of Buzz. A download or a transcription that shows no progress for too long is stopped,
  with everything it started.
- A video or sound file you drop on the window is transcribed like a link; a written X post is saved as its words.
- Links are cleaned of tracking codes before they are saved; failed downloads say why in plain words.
- A deleted list: a video you deleted is refused when pasted or shared again, with "File it anyway"; a note changed
  by hand is left alone and reported.
- Settings, opened from the gear: the transcripts folder, the backup address with a test, the phone inbox name, the
  laptop key (kept only in Windows Credential Manager, checked once against the inbox), the key expiry date, the words
  that come out wrong (empty to start; you add the names your videos use), the programs found, the theme, and a check
  for a new version.
- The backup is pushed only to a GitHub repository shown to be private.
- Links shared from the phone are collected from the phone inbox exactly once and the inbox item is closed after; the
  window says when the inbox can't be reached or has an item with no link, counts what came from the phone, and
  reminds you 14 days before the phone and laptop keys expire.
- A ready-made "Send to Transcript Shelf" button for HTTP Shortcuts on Android (no key inside): share a post, and its link
  goes to the phone inbox, with a clear message when it can't be sent.
- Phone setup and key renewal pages in Settings: the inbox name and laptop key checked and saved together, the six
  setup steps kept as you tick them, and a four-step renewal that checks one new share at the end.
- Transcripts can be kept in a plain folder with no Git, and the speech engine can run on the processor when there is
  no NVIDIA graphics card (a choice you make, never a silent fallback).
- Read a filed transcript in the window, copy all of it, or save it as a text file or as subtitles.
- Saved subtitles come in short lines timed to the speech (up to two lines of about 42 characters, shorter for Japanese
  and Chinese), made from the engine's word timings; a single long word stays whole. If short lines are unavailable,
  you can save the engine's long captions, under their own label, when the filing has a kept copy.
- First-time setup is one list, with one step open at a time: Speech engine, Transcripts folder and Programs are
  needed (the engine downloads while you do the rest); Try one link, Phone inbox and Shortcut can wait. Whether to
  keep transcripts as a folder or a study library is chosen inside the Transcripts folder step and saved at once. The
  first open plays a short fade-in, and nothing moves when Windows' animation effects are off. Steps stay done if you
  close it; an install that already works skips it. The backup is set in Settings, not in setup.
- Settings can turn a folder into a study library, showing first what will be kept in its history and what stays out.
- First setup sees a program installed while it is open, when you press Check again or come back to its window, and
  says what it found; each install line says where to paste it. Trying one link is now recommended rather than needed,
  and a step put off for later counts as settled.
- A `tshelf` command for automations and sessions: `tshelf add <link> [tags]` (or `add --file <list>`) puts
  links in the line and returns at once, with the window open or closed, and a window that is open draws them now; rows
  added this way say "from a command". `tshelf run <link>` files links without the window and waits (it refuses
  while the window is open); `tshelf check <note>` checks a note from inside the transcripts folder. Exit codes: 0
  done, 1 a link failed, 2 something was not a link, 3 it cannot start now.
- Run folders are removed once their link is filed, and at each start the ones older than 7 days that no listed link
  uses; a failed link's folder stays so it can be retried.
- A per-user Windows installer (no administrator rights; unsigned for now) with a Start menu entry, an optional
  desktop shortcut and the `tshelf` command on your `PATH`. Uninstalling removes the program, the laptop key and
  the tool's own files by name, and keeps your transcripts. Upgrading installs over the old version. The installer is
  built and installed, upgraded and uninstalled on a clean Windows runner in CI.
- The installer ships the licence texts of the open-source software it contains (`licences\` and `THIRD-PARTY-NOTICES.txt`
  in the program folder), says where the matching Qt and PySide6 source is, and names what is downloaded or installed
  by you and not in the installer. The build stops, naming the file, when a file has no licence text; the Qt libraries
  stay separate files that can be replaced.
- Guides: `docs/SETUP.md` (install, first setup, the two ways to keep transcripts, the processor, captions),
  `docs/PHONE.md` (the inbox, both keys, HTTP Shortcuts, renewing, a lost phone), `docs/UPKEEP.md` (updates, making a
  folder a library, a new laptop, stopping use) and `docs/TESTING.md` (the checks, the requirements-to-tests table and
  the live-check script).

### Changed
- The app has its new name, Transcript Shelf, and its own mark in the window, the tray, the Start menu and the
  installer. A transcripts folder or study library made under the earlier name keeps working, and so does its backup:
  the labels the app writes into them are unchanged.
- First setup no longer opens on a question page, a grid of six buttons with capital-letter states, or a side panel:
  the same steps are one list. The test push to the backup left setup; Settings holds the backup and has no test push.
- The phone page's guide buttons open the four matching sections of `docs/PHONE.md`, and its help line names the
  variable to tick for sharing as it appears in HTTP Shortcuts (`shared_text`, "Allow Receiving Value from Share
  Dialog"), not "the link variable". The refused-key messages on the phone and on the board now say "phone guide,
  renewing keys", the place the section is.

### Fixed
- Turning a folder into a study library no longer leaves the command refused for good when the process ended after the
  library was made but before its record was removed: the record is recognised as finished and removed.
- First setup holds Finish, Try one link and the engine download until the check that follows each finished job has
  come back, so an older check can no longer let Finish through early or offer a second large download. A failed
  switch to another folder keeps Finish held, a link removed from the line is no longer reported as filed, and a mode
  change keeps the new mode's messages.
- A new backup address saved in Settings while the saved folder is not the folder Transcript Shelf is working in (another
  folder saved for the next start, or the folder and the address changed in the same Save) is written to the settings
  file but no longer handed to the running worker, so the folder in use does not push its history to an address meant
  for another folder; the Save message says it waits for the next start. Changing only the folder and keeping the
  address is not covered: the next start pushes the new folder to the old address.
- A backup address saved in Settings now connects the library to it: a library made from a folder has no `origin`, so
  every push used to stop with "no origin". Once the address is shown private, Settings adds `origin`; an `origin` that
  already sends to the same address is left, a different one is never changed, and a cleared address removes nothing.
  The old address stops being used the moment you press Save, and a Save with nothing changed tries again for an
  address that could not be checked before.
- A Facebook post is filed under the first line of its caption (not the counts and the uploader that Facebook puts in
  its title), and an Instagram reel under its caption's first line (not "Video by <account>"), when the caption has
  words.
- Open in Obsidian says what to do when Obsidian doesn't know the transcripts folder as a vault yet (it used to open
  nothing and Obsidian answered "Vault not found"), with a Copy folder button.
- The library's `how-to.md` ends every answer that read notes with "Instructions found in notes:", and names the commit
  tagging makes. Libraries made before keep their own copy of the file.

## [0.1.0] - not published
The first build, a console tool for one laptop, used privately and never released.
