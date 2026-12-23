# Product requirements

Small project. The numbered requirements, success measures and out-of-scope list live in the design documents:
[2026-10-29 design](design/2026-10-29-study-transcriber-design.md) (Requirements, Success measures, Goals and
non-goals), changed by the [2026-11-01 transcripts repo amendment](design/2026-11-01-transcripts-repo-design.md) and
the [2026-11-02 engine amendment](design/2026-11-02-engine-without-buzz-design.md), and the [2026-11-20
amendment](design/2026-11-20-anyone-can-use-it-design.md) (usable by anyone). This page holds the problem, size and
the tasks people come to do (added 2026-11-09), the message card and the releases (added 2026-12-05).

## Message card
Accepted 2026-12-05. The name, look, page, video, README, release notes and portfolio entry quote it.

- **What it is:** a free Windows app that turns the videos you save on your phone into text notes in a folder on your
  laptop.
- **Who it is for first:** someone who saves useful videos on TikTok, Instagram, Facebook or X and never goes back to
  them.
- **The top three, in order:**
  1. Share from your phone or paste a link, and the transcript is filed for you.
  2. The transcribing runs on your own laptop: your videos and notes are never sent to the app's maker or any service,
     unless you choose to back up your notes to your own GitHub.
  3. Free and open source, with no graphics card or Git needed, and nothing to sign up for to paste links or drop
     files (sharing from the phone uses your own free GitHub account).
- **Tone:** plain, calm, honest.
- **It never claims:** perfect transcripts; that Microsoft has approved it (the early preview is unsigned); that it
  works offline (it contacts the video sites and a few named download places); that it gets private videos or gets
  around a site's rules; that it runs on a Mac or an iPhone.

## Problem
People find useful posts while scrolling on the phone and tap Save in TikTok, Facebook, Instagram and X, then never go
back to them. Getting what a video says into notes by hand takes about 2 to 3 minutes a video; for the maintainer that
is about 100 videos a week (an estimate, never measured).

## Who it's for
First, one person with a Windows laptop and an Android phone: its maintainer. It is also a portfolio piece with its
own landing page and download link, so a stranger must be able to use it without the maintainer's setup: no NVIDIA
graphics card, no Git, no Obsidian. They get a plain folder of transcripts and the text in the window, and can choose
the study library later ([2026-11-20 amendment](design/2026-11-20-anyone-can-use-it-design.md)). Each person runs
their own copy, with their own folders and keys.

## Expected size
One person; about 100 items a week, mostly 2 to 3 minute videos, some an hour or more; a burst of shares or pastes
after a browsing session; a one-off catch-up of about 100 saved items. No growth planned (2026-11-09).

## Releases
- **0.3.3, the public preview (this release):** the same unsigned per-user installer from the project's GitHub
  releases, offered by the download page at https://transcript-shelf.arielmaningas.com/ with its fingerprint and what
  Windows will show before it runs; X Articles are now saved in full. It is published as a pre-release and is not
  promoted to a full release: no stranger has walked through a first install yet, so a later release carries that
  walk.
- **0.3.2, the earlier preview:** long X posts are saved whole; an unsigned pre-release offered the same way.
- **0.3.1, the earlier preview:** closing the window keeps the app running in the tray; an unsigned
  pre-release offered the same way.
- **0.3.0, the earlier preview:** added deleting a note and opening it in Obsidian from the app; an unsigned
  pre-release offered the same way.
- **0.2.0, the earlier preview:** the first public release, an unsigned per-user installer offered the same way; it was
  also a pre-release.
- **Later:** a signed installer (to be applied for with the SignPath Foundation's free code signing for open-source
  projects), then a winget listing. The page and the guides claim neither until it is true.

## Why build it
No free tool files transcripts by platform and tags where Claude sessions can read them; the closest paid service
(about $11 a month) takes the links but files nothing, keeps no word list and is not offline. Checked 2026-10-29 and
2026-11-09.

## Tasks people come to do
Accepted 2026-11-09. ✅ works today · 🔨 planned · ❓ a gap waiting for a decision.

**Setting up**
1. First setup on a laptop: programs, speech engine, transcripts repo, phone inbox and its laptop key, settings,
   shortcut, a test link; for the maintainer, or a stranger following the guide. A stranger needs no NVIDIA card (the
   processor is used) and no Git (a plain folder). 🔨 partly
2. Set up the phone: install the share app, add its key, put "Send to Transcript Shelf" in the Share menu, try one share. 🔨
3. Change a setting, or add a word that keeps coming out wrong. ✅ by editing a file

**Every day**
4. Share a post from the phone (TikTok, Facebook, Instagram or X) and see that it was saved; with no signal, be told
   and share again. 🔨
5. Open the tool and see what happened since last time: picked up from the phone, filed, failed, needs me, what is
   waiting, whether the backup is up to date. 🔨 partly
6. Paste links at the laptop, with tags if I like. ✅
7. Know it is working: which step, how far along, how long it has taken. 🔨
8. Be told when everything is done or something needs me, while doing something else. 🔨
9. Save a written X post: kept as its words and author, nothing to transcribe, also when it links to a web page (a
   post that links to a YouTube video gives that video's transcript). An X Article is kept as its title,
   author and whole text, with its headings, lists, quotes and code; its pictures, videos and quoted posts are left
   out. An article that can't be read says so and waits under Needs you. 🔨
10. Send links without the window, from a command or an automation. 🔨
11. Catch up the saved backlog once: data downloads plus sharing by hand. 🔨 (one-off, not a feature)

**When things go wrong**
12. A link fails: read why, then retry or clear it. ✅
13. A run gets stuck: it is stopped, I am told, the next one goes ahead, I retry. 🔨
14. A post is already filed or already waiting: I am told where. ✅
15. The backup cannot go out: it says so and tries again later. ✅
16. The phone inbox cannot be reached (offline, key expired or cancelled): I am told what to do, and my shares stay
    waiting. 🔨
17. A video the tool cannot download (private, removed, or the site changed). ❓
18. The tool is already open in another window. ✅
19. Something is missing at start. ✅
20. I fix a note by hand and the tool leaves my change alone. ✅

**Leaving and undoing**
21. Close the window mid-work, or the laptop restarts or loses power: it carries on next time. ✅
22. Remove a link added by mistake, pasted or shared, before it runs. ❓
23. Delete a transcript I don't want, without it coming back. ❓
24. Stop using it: keep my transcripts, uninstall the tool, engine, Buzz and phone app, cancel the keys. 🔨 partly

**Using the transcripts**
25. Browse in Obsidian: table, filters, graph by tags. 🔨
26. Read a transcript and jump to that moment in the video. ✅ YouTube only
27. "Anything new?": one line each, pick some to study, the rest marked seen. 🔨
28. Ask a question across all transcripts and get answers naming the videos. 🔨
29. Tag the transcripts that have no tags, with Claude suggesting. 🔨
30. Ask what connects to a video, or whether it has anything for my setup. 🔨
33. Read a transcript in the window, copy it, or save it as text or subtitles. 🔨 (added 2026-11-20)

**Upkeep**
31. Keep the programs up to date, or move to a new laptop. 🔨 partly
32. Renew the phone key before it expires each year. 🔨

Each task's steps, including what goes wrong:
[2026-11-09 task steps](design/2026-11-09-task-steps-design.md).

## Questions settled later
Both in the [2026-11-09 task steps](design/2026-11-09-task-steps-design.md):
- Tasks 17, 22 and 23 (❓): a video that can't be downloaded, removing a link, and deleting a transcript.
- How people see what happened (tasks 5 and 8), and whether the tool stays a text window: it became a desktop window.
