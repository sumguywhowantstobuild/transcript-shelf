# Changelog
All notable changes, newest first. The format follows [Keep a Changelog](https://keepachangelog.com).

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
