# Transcript Shelf: the download page

Date: 2026-12-05. Ariel picked direction D, "Phone to laptop", from eight directions drawn in two design rounds (A to D
drawn by hand, E to H with the UI UX Pro Max skill and Ariel's saved inspiration), after asking for one change: "It
feels like they can't add it directly on the desktop." D was reworked so the phone and the laptop are two equal starts
(Ariel: "Go with A", then "Proceed"). This is plan 3 Task 5's design; Task 7 builds the pages from it and Task 6 writes
the guides to match it.

## Why this direction

The page is the route a saved video takes, drawn as one amber transit line. A stranger sees in two seconds that they can
start from their phone or their laptop, that the work happens on the laptop, and that the video ends up as a note in
their own folder. The privacy promise sits on the line itself, so "it never passes through anyone else's server" is
shown, not only said. The line also carries the download and guide pages, which keeps the three pages one piece.

## The drawn files

All in `docs/design/2026-12-05-download-page/`, beside this document; open `index.html` in a browser (no server
needed). The screenshots are of the renamed app on five made-up clips (no real transcripts); the fonts are the app's
own (`src/transcript_shelf/fonts/`, IBM Plex, SIL OFL). Each page follows the system's light or dark setting, and
`?theme=light` or `?theme=dark` forces one for review of the drawings only: the built site has no script, so it follows the system setting alone.

| File | Page |
|---|---|
| `index.html` | the landing page |
| `download/index.html` | the download page |
| `guide/index.html` | the first-run guide |
| `404.html` | not found |
| `style.css` | the one stylesheet |
| `shots/` | the app screenshots the pages use (the mark is drawn inline) |

The drawings are the reference for Task 7, which rebuilds them as the real `site/` with the real release values. They
are not the site: their links to the installer, the release notes and the source point at `#`, and their version, size,
date and fingerprint are made-up samples.

## The message

The page quotes the message card in `docs/PRD.md`: what it is (a free Windows app that turns the videos you save on your
phone into text notes in a folder on your laptop), the top three in order (filed for you; transcribed on your own laptop,
never sent to the app's maker or any service, unless you choose to back up your notes to your own GitHub; free and open source, nothing to sign up for to paste links or drop files),
the tone (plain, calm, honest) and what it never claims (perfect transcripts, Microsoft's approval, working offline,
private videos or getting around a site's rules, Mac or iPhone).

## The landing page

1. **Opening:** the headline "From your phone or your laptop, into text notes." with one line under it, the button to the
   download page (never the installer itself: the download page's warnings come first) and "Follow the route", and the
   line "Early preview: unsigned. Windows will warn you." linking to the download page's warnings. Below, the picture:
   two starts of equal size that meet at the laptop. "Start on your laptop, no extra setup": the app's paste box with a
   dropped file. "Start on your phone, optional setup": an Android phone's Share menu with "Send to Transcript Shelf",
   whose line passes the "Your own inbox" stop. Both lines join at a laptop showing the real board screenshot: "Both meet
   on your laptop: transcribed, then filed in your folder."
2. **Three things to know:** the message card's three, in order.
3. **The route, stop by stop:** (1) start on either: share from an Android phone, or paste a link or drop a video file;
   (2) waits in your own inbox, phone only and optional, drawn as a loop that leaves the line and rejoins it;
   (3) downloaded and transcribed on your laptop; (4) filed in your folder, with the reading screen.
4. **The privacy checkpoint:** the maker's server drawn off to the side with a dashed stub that never reaches the line,
   above the table of every place the app contacts (below), grouped by when.
5. **The film slot:** a 16:9 cover with a play button, labelled for a short film of the whole route. It stays empty until
   the launch kit's video (Ariel's pick A, 2026-12-05: the video comes after the page and before the one go-live).

   **Amended 2026-12-13:** the film is made, and it sits beside the headline, not at the end of the route. The slot near the end of
   the route is gone ("Coming soon" with it). Above 1000 px the opening is two columns: the words (the headline a little smaller,
   to give the film room) and the film, a 16:9 player with the browser's own controls that fetches nothing until it is played, a
   caption ("Two Fridays. 66 seconds, music, no speech.") and a closed list, "What happens in the film", as its text version (the film
   has no speech to caption). At 1000 px and under it is one column: the words, the film, then the map, with a "Watch the film"
   button beside the others that leads to it. The page's rules let video in from the site itself only (`media-src 'self'`), and the
   three public pages carry share tags that name one picture, the film's closing card, so a link shared in a chat shows it. The
   film and its music are not under the MIT licence (`site/film/LICENCE.txt`). The drawing in the folder beside this document
   (`2026-12-05-download-page/`) still shows the old slot, and is not redrawn.
6. **End of the line:** free and open source, the download button, the personal-study line, and the footer: release
   notes, older versions, source code, `SECURITY.md`, the licence (MIT), and "Made by Ariel Maningas" with a GitHub link.

On a phone the line runs down the left edge and the two starts stack, the laptop first (it needs no setup), then the
phone.

## The download page

In this order, as stops on the same line:

1. **What Windows will show, and why**, before any button. Most PCs: SmartScreen's blue box ("Windows protected your
   PC"), passed with "More info", then "Run anyway". Smart App Control on, or a work PC that blocks unsigned apps: it will
   not run, with no way past it; wait for the signed release. A link to the setup guide's "What Windows shows" gives
   the per-file ways to let this one installer through (Run anyway, Unblock in its Properties, Allow on device in
   Protection history), never switching SmartScreen off (Ariel, 2026-12-05, Task 6). Why: this early preview is unsigned; signing is being
   applied for (Task 16; the page says only what is true on the day it goes live).
2. **Download:** the button with the version, the size and the date, and what it needs: Windows 11, 64-bit (x64), tested
   (Windows 10 expected to work, untested); about 4 GB free while setting up; internet for setup and downloads; an NVIDIA
   graphics card optional (faster); Git optional (only for the study library); no administrator rights (it installs for
   you only).
3. **Check the fingerprint:** the SHA-256, the line `Get-FileHash .\TranscriptShelf-Setup-<version>.exe -Algorithm SHA256`
   in a code block that one click selects whole (the built page has no script, so no Copy button), and "If it doesn't match, stop: don't run it."
4. **Then run the installer.**
5. **What happens to your transcripts:** install touches nothing of yours (you pick a folder at first setup); an upgrade
   keeps the settings, the line of waiting videos, the phone key, the engine and the transcripts; an uninstall removes the
   program, its working folder's own files and the phone key, and never deletes your transcripts folder. Drawn as two
   tracks: the app's track ends at the uninstall, your folder's track carries on.
6. **More about this release:** release notes, older versions, source code, `SECURITY.md`, the licence.

## The guide

Six stops, each naming what the person will see: download it and check the fingerprint; run the installer past the
warning; first setup (Programs, Speech engine, Transcripts folder, then the optional Try one link, Phone inbox and
Shortcut, with the setup screenshot); paste a first link or drop a file and read it ("the main way in", with the board
and reading screenshots); the phone (optional: Send to Transcript Shelf through your own GitHub inbox, linking to the
full phone guide); uninstalling, and what stays. Task 6 writes the full guides behind it.

## Not found

"This stop isn't on the line.": a broken line ending at "You are here", with links home and to the download page. The
real site uses root-relative links here, so the page works at any address.

## Every place the app contacts

The privacy words name every one, as the code does (checked on `plan-3-release` at 3e8d406):

| Place | When | Code |
|---|---|---|
| The video's own site (YouTube, TikTok, Instagram, Facebook, X, others yt-dlp reads) | each link added, to download that video, or to read that X post | `src/transcript_shelf/download.py:46-52`, `385-393` |
| X's embed service (`publish.x.com`) | an X post, with or without a video, to read its words | `src/transcript_shelf/xpost.py:65-67`, `worker.py:504`, `546` |
| X itself (`api.x.com`) | the app's own call: only for a link that leads to an X Article, to read its text, with no account. yt-dlp asks the same address about any X link | `src/transcript_shelf/net.py:227-250`, `worker.py:580` |
| GitHub: yt-dlp's own update | once each time the app starts | `src/transcript_shelf/worker.py:882`, `download.py:121-130` |
| GitHub: yt-dlp and its checksums | first setup's Programs step | `src/transcript_shelf/setup_steps.py:66-67`, `224` |
| GitHub: the engine's standalone Python | first setup of the speech engine | `src/transcript_shelf/engine_setup.py:78-81` |
| The Python package index (pip's default: `pypi.org`, `files.pythonhosted.org`) | first setup of the speech engine, hash-pinned | `src/transcript_shelf/engine_setup.py:787-789` |
| Hugging Face, at a pinned revision | first setup: the speech model, about 0.5 GB | `src/transcript_shelf/engine_setup.py:58-59`, `91-98` |
| NVIDIA | first setup, only with an NVIDIA graphics card | `src/transcript_shelf/engine_setup.py:82-85`, `100` |
| GitHub: Transcript Shelf's newest release | only when "Check for a new version" is pressed, with no key | `src/transcript_shelf/net.py:42`, `294-297`; `settings_screen.py:766-767` |
| GitHub, with the person's own key: their phone inbox | only if they set up the phone | `src/transcript_shelf/net.py:33`, `inbox.py` |
| GitHub: the person's own backup repository, where the notes themselves are pushed | only with a study library and a backup | `src/transcript_shelf/commit.py:52-55` |

Amended 2026-12-23: the two rows about X said less than the app does.

Amended 2026-12-23: X Articles are read from `api.x.com`.

GitHub's release files and Hugging Face's files come from the download servers they hand off to (`net.py:78-79`). The app's own calls (`net.py`) use HTTPS and a fixed User-Agent holding nothing personal; yt-dlp presents itself as a browser to the video sites (`download.py:48`), and pip and git use their own. There is no analytics, no account and no server of the maker's. FFmpeg and Deno are installed by the person with a
`winget` command the app shows (`setup_screen.py:1593-1594`); the app does not run it. If a change adds a place the app
contacts, this table and the page change with it.

## Look

- The app's own look: graphite and amber, the dark and light theme tokens of `src/transcript_shelf/theme.py`, IBM Plex
  Sans for words and IBM Plex Mono for stop labels and code, self-hosted from the app's font files.
- The amber line is the one picture; there is no other decoration. The main button is amber with dark text.
- Light and dark follow the system; both are checked for contrast (AA for text, 3:1 for the line and drawn parts).
- Works from 390 px wide (phone) up; no sideways scroll; tap targets at least 44 px.

## Rules for the build (Task 7)

- **No request to any other host:** no web fonts, analytics, outside images or scripts from elsewhere; the fonts and
  pictures are served with the page. No script on any page.
- **Real values only:** the version, size, date, fingerprint and links come from the published release at build time,
  never typed by hand (Task 7 decides how).
- **Accessible:** headings in order, alt text on every screenshot, the drawn phone and paste box marked as pictures with
  a label, visible focus, reduced motion respected (the drawing is still).
- **Screenshots** are retaken from the tested build of the release on the one made-up demo set (launch kit step 1), not
  reused from these drawings if the screens changed.
- **The design checker's style flags** on these drawings were fixed in the drawing before approval (tight padding, side
  bars on boxes, small labels above headings, short punchy sentence endings); the build keeps them fixed.

## Out of scope

The portfolio site and its case study, the video itself (its own step after the page), translations, real transcripts in
any picture, and any change to the app (Task 9 points the app at the page).
