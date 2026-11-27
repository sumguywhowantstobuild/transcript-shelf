# Changelog
<!-- all notable changes, newest first; format follows Keep a Changelog (keepachangelog.com) -->

## [Unreleased]

### Added
<!-- new features, one bullet each -->
- Settings, opened from the gear: the transcripts folder, the backup address with a test, the phone inbox name, the
  laptop key (kept only in Windows Credential Manager, checked once against the inbox), the key expiry date, the words
  that come out wrong, the programs found, the theme, and a check for a new version.
- The backup is pushed only to a GitHub repository shown to be private.
- Links shared from the phone are collected from the phone inbox exactly once and the inbox item is closed after; the
  window says when the inbox can't be reached or has an item with no link, counts what came from the phone, and
  reminds you 14 days before the phone and laptop keys expire.
- A ready-made "Send to transcriber" button for HTTP Shortcuts on Android (no key inside): share a post, and its link
  goes to the phone inbox, with a clear message when it can't be sent.
- Phone setup and key renewal pages in Settings: the inbox name and laptop key checked and saved together, the six
  setup steps kept as you tick them, and a four-step renewal that checks one new share at the end.
- Transcripts can be kept in a plain folder with no Git, and the speech engine can run on the processor when there is
  no NVIDIA graphics card (a choice you make, never a silent fallback).
- Read a filed transcript in the window, copy all of it, or save it as a text file or as subtitles.
- Saved subtitles come in short lines timed to the speech (up to two lines of about 42 characters, shorter for Japanese
  and Chinese), made from the engine's word timings; a single long word stays whole. If short lines are unavailable,
  you can save the engine's long captions, under their own label, when the filing has a kept copy.
- First-time setup: the first open asks how to keep transcripts (a folder or a study library), then walks through the
  programs (with their install commands, and yt-dlp fetched and checked), the speech engine download for the graphics
  card or the processor with a test clip, the transcripts folder, the phone inbox, a shortcut and one test link. Steps
  can be done in any order and stay done if you close it; an install that already works skips it.
- Settings can turn a folder into a study library, showing first what will be kept in its history and what stays out.
- First setup sees a program installed while it is open, when you press Check again or come back to its window, and
  says what it found; each install line says where to paste it. Trying one link is now recommended rather than needed,
  and a step put off for later counts as settled.
- A `transcriber` command for automations and sessions: `transcriber add <link> [tags]` (or `add --file <list>`) puts
  links in the line and returns at once, with the window open or closed, and a window that is open draws them now; rows
  added this way say "from a command". `transcriber run <link>` files links without the window and waits (it refuses
  while the window is open); `transcriber check <note>` checks a note from inside the transcripts folder. Exit codes: 0
  done, 1 a link failed, 2 something was not a link, 3 it cannot start now.

### Changed
<!-- changes to existing behavior -->

### Fixed
<!-- bugs fixed -->
- Turning a folder into a study library no longer leaves the command refused for good when the process ended after the
  library was made but before its record was removed: the record is recognised as finished and removed.

## [0.1.0] - <YYYY-MM-DD>
<!-- the first release: a short list of what it includes -->
