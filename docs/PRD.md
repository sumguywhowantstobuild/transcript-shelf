# Product requirements

Small project. The numbered requirements, success measures and out-of-scope list live in the design documents:
[2026-10-29 design](design/2026-10-29-study-transcriber-design.md) (Requirements, Success measures, Goals and
non-goals), changed by the [2026-11-01 transcripts repo amendment](design/2026-11-01-transcripts-repo-design.md) and
the [2026-11-02 engine amendment](design/2026-11-02-engine-without-buzz-design.md). This page holds the problem, size
and the tasks people come to do (added 2026-11-09).

## Problem
Ariel finds useful posts while scrolling on the phone and taps Save in TikTok, Facebook, Instagram and X, then never
goes back to them. Getting what a video says into notes by hand takes about 2 to 3 minutes a video, at about 100 videos
a week (an estimate, timed at the live check).

## Who it's for
Ariel alone, on Ariel's own laptop and Android phone; Ariel decides. The code is to be open-sourced, so other people
may run their own copies, each with its own repos and keys.

## Expected size
One person; about 100 items a week, mostly 2 to 3 minute videos, some an hour or more; a burst of shares or pastes
after a browsing session; a one-off catch-up of about 100 saved items. No growth planned. (Ariel, 2026-11-09)

## Why build it
No free tool files transcripts by platform and tags where Claude sessions can read them; the closest paid service
(about $11 a month) takes the links but files nothing, keeps no word list and is not offline. Checked 2026-10-29 and
2026-11-09.

## Tasks people come to do
Approved by Ariel 2026-11-09. ✅ works today · 🔨 planned · ❓ a gap waiting for a decision.

**Setting up**
1. First setup on a laptop: programs, speech engine, transcripts repo, phone inbox and its laptop key, settings,
   shortcut, a test link; for Ariel, or a stranger from the open-source guide. 🔨 partly
2. Set up the phone: install the share app, add its key, put "Send to transcriber" in the Share menu, try one share. 🔨
3. Change a setting, or add a word that keeps coming out wrong. ✅ by editing a file

**Every day**
4. Share a post from the phone (TikTok, Facebook, Instagram or X) and see that it was saved; with no signal, be told
   and share again. 🔨
5. Open the tool and see what happened since last time: picked up from the phone, filed, failed, needs me, what is
   waiting, whether the backup is up to date. 🔨 partly
6. Paste links at the laptop, with tags if I like. ✅
7. Know it is working: which step, how far along, how long it has taken. 🔨
8. Be told when everything is done or something needs me, while doing something else. 🔨
9. Save a written X post: kept as its words and author, nothing to transcribe. 🔨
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

**Upkeep**
31. Keep the programs up to date, or move to a new laptop. 🔨 partly
32. Renew the phone key before it expires each year. 🔨

Each task's steps, including what goes wrong:
[2026-11-09 task steps](design/2026-11-09-task-steps-design.md).

## Open questions
- Tasks 17, 22 and 23 (❓): decided by Ariel while their steps are written.
- How Ariel sees what happened (task 5 and 8) and whether the tool stays a text window: decided at the mockups.
