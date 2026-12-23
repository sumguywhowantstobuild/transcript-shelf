# Transcript Shelf
A small Windows desktop app that turns video links (TikTok, Facebook, Instagram, YouTube and X), pasted or shared from your phone, into transcript notes filed in a folder you choose, for people who learn from short videos and want to keep what they teach.

## Problem
Useful short videos are easy to watch and hard to keep. To keep one, you have to get its audio, turn it into text, and copy that text into your notes by hand, which takes minutes per video and gets skipped. The lessons then stay locked inside videos you can't search, sort or hand to an assistant to read.

## What it does
- Paste a link into the window (with tags if you like), or share a post from your Android phone, and the transcript
  note appears in your transcripts folder, one subfolder per site. A video or sound file you drop on the window works
  too, a written X post is saved as its words, long posts included, and an X Article as its whole text.
- Shows what is running, what waits, what needs you and what was filed, tells you when everything is done, and
  carries on after you close it, a crash or a power cut.
- Keeps transcripts as a plain folder (no Git needed) or as a study library with its history, an optional private
  GitHub backup and an Obsidian table.
- Works without an NVIDIA graphics card: the speech engine can run on the processor, by your choice.
- Read a transcript in the window, copy it, or save it as text or as subtitles.
- A `tshelf` command (`add`, `run`, `check`) for automations and assistants.

## How it's built
Python 3.14 with a PySide6 (Qt) window and PyYAML. yt-dlp downloads the audio and FFmpeg reads it. The speech engine is
faster-whisper (CTranslate2) running offline in a small helper program, downloaded by first setup and checked against
pinned SHA-256 fingerprints; nothing you transcribe leaves the laptop, unless you choose to back up your notes to your own
GitHub. Links wait in a line (SQLite) that survives a
restart. The phone route is a button in the Android app HTTP Request Shortcuts (its name on Google Play; once installed
it shows as HTTP Shortcuts) that adds the link to a private GitHub inbox repository, which the
laptop collects with its own key, kept in Windows Credential Manager. Every dependency is pinned with hashes and audited
in CI. A per-user Windows installer (PyInstaller and Inno Setup) is built and tested on a clean runner in CI.

## How to run it
Download the installer from [the download page](https://transcript-shelf.arielmaningas.com/), check its fingerprint, and
run it (Windows 11, 64-bit; no administrator rights). Or run it from source: Python 3.14, a `.venv`, `pip install
--require-hashes --only-binary=:all: -r requirements.txt`, `pip install -e . --no-deps`, then `.venv\Scripts\python.exe
-m transcript_shelf`. The first open walks through first setup. Details, what Windows shows for an unsigned app, the
phone route and the detours that cost time are in [docs/SETUP.md](docs/SETUP.md) and [docs/PHONE.md](docs/PHONE.md).

## How it's tested
Run every check in one call: `.venv\Scripts\python.exe scripts\check.py` (the tests, a secret scan of the git
history, and an audit of every pinned requirements file). A fourth check, `private`, runs only on the maintainer's
computer; anywhere else it shows NOT RUN, so the one-call run reports a failure even when the other three pass (see
[docs/TESTING.md](docs/TESTING.md)). The tests alone: `.venv\Scripts\python.exe -m pytest -q -n
auto`. They run the window offscreen with fakes for GitHub, Git and the engine; what they do not cover (the real
engine, a phone, Windows notifications, the installer on a real PC) is listed with the live-check script in
[docs/TESTING.md](docs/TESTING.md).

## Docs
- [Setup](docs/SETUP.md): installing, first setup, the two ways to keep transcripts
- [The phone route](docs/PHONE.md): the inbox, both keys, HTTP Shortcuts, renewing, a lost phone
- [Upkeep](docs/UPKEEP.md): updates, a study library, a new laptop, stopping use
- [Testing](docs/TESTING.md): the checks, the requirements-to-tests table, the live check
- [Product requirements](docs/PRD.md)
- [Design notes](docs/design/)
- [Changelog](CHANGELOG.md)

## License
Transcript Shelf is released under the MIT License: see [LICENSE](LICENSE). The film on the website, its pictures and its music are
not under that license: see [site/film/LICENCE.txt](site/film/LICENCE.txt). The installer also carries the licence texts of the
open-source software inside it (Qt and PySide6, Python, PyYAML and the rest), in `licences\` and `THIRD-PARTY-NOTICES.txt` in
the program folder; the notices also name what Transcript Shelf downloads or asks you to install (the speech engine, FFmpeg,
yt-dlp, Git, Deno), which the installer does not contain.

The installer is an unsigned preview: Windows warns about an unknown publisher, so check its SHA-256 before you run it
([SECURITY.md](SECURITY.md), the [setup guide's hash check](docs/SETUP.md#installing-from-the-installer), and
[what Windows shows](docs/SETUP.md#what-windows-shows)).

## Contributing
Reports and ideas are welcome as GitHub issues. Code changes are not yet: this is a preview, so pull requests are not
being taken for now. To report a vulnerability, use the private route in [SECURITY.md](SECURITY.md), not an issue.
