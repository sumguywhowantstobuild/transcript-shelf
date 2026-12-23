# Study transcriber: usable by anyone (design amendment)

**Status:** Accepted, 2026-11-20. Partly superseded by [the subtitle lines
design](2026-11-26-short-subtitle-lines-design.md), [the first open design](2026-12-01-first-open-setup-design.md) and
[the delete and Obsidian design](2026-12-08-delete-and-obsidian-design.md).

Amends [the first design](2026-10-29-study-transcriber-design.md), [the transcripts repo
design](2026-11-01-transcripts-repo-design.md), [the engine design](2026-11-02-engine-without-buzz-design.md) and [the
task steps design](2026-11-09-task-steps-design.md). Where they differ, this document wins. Anything it does not
mention stands.

## Why

We will make the app usable by anyone who downloads it, because it is a portfolio piece with its own landing page and
a download link. It can stay shaped for its maintainer, and it gives transcripts both as quick text and as a library.
Today a stranger who downloads it runs into three walls, in this order:

1. The engine refuses to start without an NVIDIA graphics card. The engine amendment chose "no processor fallback".
2. The tool needs Git, because the transcripts folder must be the top of a git repository (`repo_problem`).
3. The only output is a note shaped for Obsidian. The window does not show the text, has no copy button and cannot
   save plain text or subtitles.

## Evidence (2026-11-20)

| Source | What it shows |
|---|---|
| Buzz (MIT, 22.9k stars, v1.4.5) | Keeps results in its own SQLite database and exports TXT, SRT and VTT on request. Ships without CUDA; NVIDIA users add it themselves. Without it, Buzz runs on the processor or on whisper.cpp with Vulkan |
| Vibe (MIT, 8.2k, v3.3.5, 2026-11-13) | Saves files next to the audio by default (txt, srt, vtt, html, pdf, json, docx, csv, md), has an editable text area with a copy button and a list of recent transcripts. GPU choice is in its settings |
| aTrain (AGPL-3.0, v1.4.1) | Writes one folder per job under `Documents\aTrain\transcriptions\`, and that folder is the archive |
| Subtitle Edit (MIT, 15.1k, v5.4.0) | Batch mode writes `.srt` next to each video |
| noScribe (GPL-3.0, v0.8) | One file per job (HTML by default, also TXT and VTT) and a separate editor |
| faster-whisper README (`small`, i7-12700K, 13 min of audio) | int8 takes 1m42s plain and 51 s batched. CUDA is needed only for the graphics card |
| CTranslate2 docs (MIT, docs for v4.9.0; the engine pins 4.8.4) | One Windows wheel. It picks AVX, AVX2 or AVX512 at run time and uses MKL on Intel and oneDNN on AMD; the docs say int8 runs on x86-64 processors from SSE4.1. The pinned 4.8.4 wheel ran int8 on this laptop (below) |
| Measured on the maintainer's laptop (i7-11800H; the installed engine; a 718 s recording of Windows' own voice) | Processor, int8, batched: 62.6 s (11.5× real time). Processor, int8, plain: 141.8 s. Graphics card, batched: 7.8 s (92×). The engine's `ctranslate2.get_supported_compute_types("cpu")` lists int8, int16, float32 and int8_float32 |
| whisper.cpp (MIT, 55.3k, v1.9.5) | The only mature route to AMD and Intel graphics cards on Windows is its Vulkan backend. It has no official Windows Vulkan build, so the project would build and maintain a second engine |

The recording was clean synthetic speech. Real videos with music and several voices, and older laptops, should take
two to four times longer. That still puts a 4-hour video at roughly 20 to 80 minutes, not the "hours that look like
a freeze" the engine amendment feared.

## What changes

### 1. Two ways to keep transcripts

**The two modes:**

- **A folder** (the default for a new install). The transcripts go into a plain folder, as the same note files and in
  the same platform subfolders as today. Git is not needed.
- **A study library** (needs Git). Everything the tool does today: a git repository with batch commits, the optional
  private GitHub backup, the deleted list and hand-change notices, and the scaffold (the Obsidian table, the how-to
  for Claude sessions, the local untrusted-text rule).

The note format does not change in either mode: the same Markdown with front matter, the same checker and the same
duplicate check. A note opens in any text editor, so the "plain notes" idea needs no second format. Tags typed on the
paste line and the `review: new` field are written in both modes, so a folder can later become a library with nothing
lost.

**Settings.** Two new names join `NAMES`, each a typed field in `Settings`:

- `KEEP_AS`: `folder` or `library`.
- `ENGINE_DEVICE`: `gpu` or `cpu` (section 4).

Any other value is a settings problem naming its line, as unknown names are today. A missing or empty line means
`library` and `gpu`, because every install made before this amendment is a library on the graphics card. First setup
always writes both lines and `TRANSCRIPTS_PATH`. So the code's built-in default folder
(`%USERPROFILE%\projects\transcripts`) still applies only to a settings file that names none, which is the legacy
case. Tests cover a fresh file, a partial file (setup closed halfway, then reopened), an explicitly chosen path kept
through Settings' save, and invalid values reported both at start and in Settings.

**What each mode does:**

| | Folder | Library |
|---|---|---|
| Notes written and checked, duplicates refused | yes | yes |
| Text in the window, copy, save as text or subtitles (sections 2 and 3) | yes | yes |
| Marker file `.study-transcriber-repo` | yes, written by setup | yes (as today) |
| Git needed (Programs step, start checks) | no | yes |
| Git calls of any kind: outbox, batch commits, backup, privacy check, hand-change scan, deleted list | **none**: the worker, the backup controls and their notices are off, and no outbox row is made | yes, as today |
| Phone inbox and its receipts | yes | yes |
| Scaffold | `README.md` only | all of it |

**In folder mode, the worker makes no git call at all.** Outbox rows are not created. `flush_outbox` and every
`_Backup` path (`settle` at start, after filing and on request) are skipped, and so are `_scan_hand_changes` and the
deleted-list lookups. The backup address, "Back up now" and the backup notices are hidden. The backup's privacy check
does not run, because there is nothing to push. A test runs folder mode with a populated outbox, a configured
`TRANSCRIPTS_REMOTE` and a git fake that must receive zero calls.

**Deleting a note in folder mode** means its link can be filed again by a new paste or a new phone share. Phone
receipts do not change: an inbox issue already received is never added again, it is only closed. The setup screen and
SETUP.md say this.

**`repo_problem` in folder mode** checks three things and runs no git:

- the folder exists and holds the marker;
- a file can be created there: the probe is created exclusively (`open(..., "xb")` under a random name) and only the
  file this call created is removed. This replaces today's fixed-name probe in both modes;
- a hard link can be made there, because `write_new` publishes a note with `os.link`, which FAT32 and exFAT drives
  refuse. The probe links its own file and removes both. A folder on such a drive is refused in plain words: "Notes
  can't be saved on this drive (it doesn't support the way the tool saves files safely). Pick a folder on your main
  drive."

The folder may sit inside another git repository or a synced folder, such as OneDrive Documents. The folder picker
says that other software can then copy the notes. In library mode, `repo_problem` additionally checks what it checks
today.

**Folders and files in a picked folder.** Setup suggests creating a new folder, `%USERPROFILE%\Transcripts` (changed
2026-11-27 from `Documents\Transcripts` after trying the installer: Windows' ransomware protection, Controlled folder
access, guards Documents, Pictures, Music and Videos against programs it does not know when it is on, and blocked the
installed app there; the user folder itself is not guarded. A write refused while that protection is on is named as
such, with the steps to allow Transcriber in Windows Security or to move the folder. Windows reports that block as
file-not-found, so a missing file in a place that exists counts as refused. The steps pick Transcriber from Windows
Security's Recently blocked apps, since the installed path is long and in a hidden folder; under them, Open Windows
Security goes to its Ransomware protection page and Copy program location copies the installed program's path for
Browse all apps). Picking an existing folder is allowed. The order is fixed: first the picked folder itself is checked
(it exists or is created, it is not a link or junction, and it is not inside the working folder's `captions\` or the
configured engine folder, wherever `ENGINE_PATH` points); then the file and hard-link probes run; then the marker and
`README.md` are created exclusively; and only then does `repo_problem` run, so an empty folder passes. An existing
file with either name is never changed. An existing marker counts only when it is a regular file, not a link, at the
folder's top; an existing `README.md` is left as it is.

**Paths stay inside the folder.** The worker, Read, Open file, Show in folder and the caption copy all reach a note
only through one check, `note_path(root, rel)`, the same check Open note uses today plus a containment test. That
check:

- requires the relative shape `<platform>/<name>.md`, with a known platform;
- refuses a path where any part is a link or junction;
- requires the real path to stay inside the folder's real path.

`find_existing` gets the same link and junction skip as `find_by_url`. A filed row records the folder it was filed in.
When that folder is no longer the current transcripts folder, the row's Read and Open are disabled with the tooltip
"Filed in another transcripts folder". Rows filed before this change have no folder. The upgrade stamps them once with
the current `TRANSCRIPTS_PATH`, because until this change the tool has only ever filed into the folder it was set to.
So an older install's rows keep working, and a later folder change disables them correctly.

The caption store gets the same treatment for its own files: no part of a caption's path, the run's `captions.srt` or
the temporary file may be a link or junction, and each must stay inside its own folder (`captions\` or the run
folder).

### 2. The text in the window

Filed rows and the reply line gain **Read** next to Open note. In folder mode, Read is the reply line's main button.
Read shows the transcript in place of the board, the way Settings does, while the line keeps running behind it. The
panel has:

- the title, the source link (as text, never clickable) and the platform, then the body blocks, all set as plain text
  through `ui.plain`, scrollable and selectable, with no Markdown rendering;
- **Copy all**: the same plain text on the clipboard;
- **Save as text…** and **Save subtitles…** (below);
- **Open file** and **Show in folder**, both through `note_path` and `proc.open_outside`;
- **Back** to the board.

**One reader for every note the tool writes.** `note_text(path) -> NoteText(title, url, platform, blocks)` reads a
note checked by the checker. The front matter goes through the checker's safe loader. The body is split into the
writer's blocks:

- the heading;
- the `Source: <url>` line, absent for a dropped file whose link was dead;
- a written X post's `Posted:` line and its text blocks;
- an X video's lead blocks;
- timed paragraphs, both `[m:ss]` and YouTube's linked `[\[m:ss\]](url)` (the writer's exact form in
  `_paragraph_line`), shown as `[m:ss]`.
- an X Article's headings (`##`, `###`), list lines (`- `, `1. `), quotes (`> `) and code between two fences (blank
  lines inside it included), each given as its words with its kind. A list item is shown and copied behind `•` or its
  number, a quote behind `>`; the items of one list are on following lines. In the panel a heading is in the semibold
  weight, code in the mono face and a quote muted, and every word is still inserted as plain text (added 2026-12-23).

Only the escapes `escape_body` adds are undone, once, so literal backslashes and entity-looking speech come out as
spoken. A block the writer would not produce (a hand edit that still passes the checker) is shown as its raw line. A
note that fails the checker shows "This note doesn't match the transcript rules, so it can't be shown here" with Open
file. Writer-to-reader tests cover each shape: a video, a YouTube video, a written X post, an X video with lead text, a
dropped file with no link, a hand-edited block and a title holding markup.

**Saving a file.** Both save buttons use Windows' save dialog:

- The suggested name is the note's own file stem, never the title.
- The extension is forced to `.txt` or `.srt` before the dialog's own overwrite question.
- Names Windows reserves (`CON`, `NUL` and the like) and alternate data streams (`name:stream`) are refused.
- Cancel writes nothing.
- The file is written to a temporary file in the chosen folder and then published:
  - When the dialog asked about an existing file and the person confirmed, `os.replace` moves the temporary file over
    it.
  - Otherwise it is published with a move that refuses an existing name (`os.rename`, which fails on Windows when the
    name is taken). If a file appeared there since the dialog closed, the tool asks once more, "<name> now exists.
    Replace it?", and only a yes uses `os.replace`.
  - A failed write leaves an existing file as it was, and the temporary file is removed.
- The note and the kept caption file can never be the destination.

Text files are UTF-8. The panel follows the approved look (board layout, both themes, down to the narrow layout), and
its screen is mocked up on the existing canvases before it is built.

### 3. Subtitles kept per filing

Paragraphs can last up to 90 seconds, too long for subtitles, so subtitles come from the engine's own caption file.

**Where they live.** The tool's own folder `<working folder>\captions\`, created with the same ownership marker the
engine setup uses. A caption file is named `<filing id>.srt`, where the filing id is the line row's own id. A row is
never reused, so each filing has its own caption file that nothing else writes. Two notes whose ids share a safe id,
or the same video filed again after its note was deleted, never touch each other's captions.

**When they are written.** After the note is published, the run's `captions.srt` is copied there:

- It goes to a temporary file first, then to `<filing id>.srt` with a move that refuses an existing name.
- The worker records the result on the row (`captions: kept | failed | none`), together with the note's path and
  folder, before `remove_run`.
- A failed copy never fails the link.
- A written X post has none. A dropped file gets them the same way.

**Save subtitles…** belongs to a filed row. It is enabled only when that row says `kept` and its own `<filing id>.srt`
exists. Otherwise it is disabled, with a tooltip that gives the reason:

- "No subtitles were kept for this transcript", when the copy failed;
- "Subtitles are kept for transcripts made from version 0.2 on", for older notes.

When the note has changed since filing, the dialog's title says "the engine's original captions". The captions are a
second local copy of what was said. Deleting a note does not delete its captions, and SETUP.md says where they are.

**Uninstall** deletes from `captions\` only when the folder carries the ownership marker, and then only the marker and
files named `<digits>.srt`. It never follows junctions. Anything else inside is kept and named in the report, as it
does for the engine, and the folder is removed only when it is empty. Setup refuses a transcripts folder inside the
working folder's `captions\` or inside the configured engine folder.

### 4. The engine on the processor

`ENGINE_DEVICE` (section 1) chooses between `gpu` and `cpu`.

- **The manifest.** `SETUP_VERSION` becomes 2, and a version-2 `engine.json` must carry `"device"`. A version-1
  manifest, which has no device field and holds the cuBLAS files, is the legacy manifest and reads as `gpu`, with its
  file checks unchanged. A version-2 manifest without `"device"`, or any other shape, is malformed and reported as
  such. `engine_problem(engine, device)` takes the configured device, checks the files that device needs (cuBLAS only
  for `gpu`) and reports a mismatch in plain words. Recovery of a leftover `engine.new\` or `engine.old\` checks each
  one against its own recorded device, never the setting.
- **First setup's engine step** shows the graphics card's name and offers **graphics card** or **processor**. The
  suggested choice is the graphics card when NVIDIA's driver library `nvcuda.dll` is in the system folder, otherwise
  the processor, with the note: `Transcribing on the processor is slower: a 10-minute video takes about 1 to 4 minutes
  on a recent laptop.` If the graphics card self-check fails, the step offers **Use the processor instead** right
  there, so setup can always finish. Settings has the same choice ("Speech engine: graphics card / processor").
- **Setting up for `cpu`** skips the cuBLAS download and unpacking (549 MB). The progress total counts the bytes it
  fetches. The space check is computed separately, as the peak space for the chosen device: downloads, the unpacked
  Python and packages, and the staging copy kept until the swap. The by-hand setup (`LockReservation`, the window
  closed) takes the device from `ENGINE_DEVICE`, or from its own `--device` argument when given. The self-check is the existing real encode of one 30-second block, run on the processor,
  and it is the processor's only acceptance test: there is no separate instruction-set gate, because the pinned
  CTranslate2 picks its code path at run time.
- **The device reaches the helper** as an environment variable, `STUDY_TRANSCRIBER_DEVICE=cpu|gpu`, set by the tool on
  every helper run (self-check and transcription). The argument list, the dash-leading word list rule and the
  standalone `python\python.exe -I` invocation stay unchanged. An unset or unknown value exits 2. `gpu` loads exactly
  as today (`device="cuda"`, `compute_type="default"`). `cpu` uses `device="cpu"`, `compute_type="int8"`,
  `cpu_threads` half the processor count, and the same batched pipeline. Offline settings and telemetry handling are
  unchanged. Exit 30 keeps its meaning, "the engine could not be used", and the message names the device.
- **Changing the device is safe to fail.** A switch from Settings, setup or Use the processor instead runs inside the
  open window, under the window's own reservation: the worker is paused, and the switch is refused while a link runs.
  `LockReservation`, which refuses while the window is open, stays for the by-hand setup only. The switch follows
  these steps, holding the reservation throughout:
  1. Set up and self-check the new engine in `engine.new\`, while the working engine stays in place.
  2. Swap, keeping the old engine as `engine.old\`.
  3. Write `ENGINE_DEVICE`.
  4. Tell the worker the new device, then release the reservation.
  5. Remove `engine.old\`.

  If step 1 fails, nothing has changed. If step 3 fails, the swap is undone from `engine.old\` and the setting is
  untouched. If the tool crashes between steps 2 and 3, the next start finds the manifest's device differing from the
  setting, with `engine.old\` present, and offers to keep the new device or go back. The new device applies to links
  started after the switch.
- **Still no silent fallback.** When a link fails with exit 30 on `gpu`, its failure row offers **Use the processor
  instead**. That runs the switch above and then retries that one link once, reusing its kept audio. It does not
  claim the card is broken, because exit 30 also covers an engine failure before the first caption. The reason stays
  the one the engine amendment gave: a 4-hour video that quietly gets much slower looks like a freeze.
- **The no-progress limit** stays at 10 minutes from the start of the step, pending measurement. The interval that
  matters is the time from the start of the step to the first accepted caption: decoding, loading and speech detection
  come before the first batch of 8 × 30 s. The live check measures it on a real recording over one hour, together with
  the longest gap between captions, while the laptop does other work. If either comes within half of the limit, the
  processor gets its own limit, sized from the measurement, before release. The heartbeat and sleep rules are
  unchanged.
- **Progress.** The approved progress line keeps `at … of …`, and adds the device for the whole step:
  `transcribe on the processor · at 3:12 of 41:05`.

### 5. First-time setup, adjusted

The first screen of setup asks: **How do you want to keep transcripts?** — A folder (suggested) or A study library.
While setup is unfinished, the answer is stored right away, and every step that depends on it re-checks itself when
the answer changes. Once setup is done, reopening it from Settings shows the active mode as text, not as a choice. The
only way to change it then is **Make it a study library…**, below.

- **Programs**: Git is required only for a library. In folder mode it shows as "optional: needed for a study library".
- **Speech engine**: as in section 4.
- **Transcripts folder**: for a folder, in the order section 1 fixes (the folder, the probes, the marker and
  `README.md`, then `repo_problem`). For a library, as today.
- **Finish** needs Programs, Engine and Folder. Try one link is recommended, not needed.

**Turning a folder into a library later.** Settings shows **Make it a study library…** when `KEEP_AS=folder` and Git
is found. It is first setup's library folder step, run on the existing folder, with these rules:

- **Preflight, then refuse anything ambiguous.** The folder must not hold `.git` (a folder or a file), must not be
  inside another git work tree (`git rev-parse` finds none), and must not be a link or junction. Otherwise it explains
  why and changes nothing. The one exception is the tool's own unfinished conversion. Before `git init`, the tool
  writes a conversion record (the folder's real path and a random id) to its working folder. It also writes the same
  id into `.git\study-transcriber-conversion` right after the init. A `.git` whose id matches the record is resumed,
  and any other `.git` is refused.
- **Show before doing.** It lists what it will commit: the notes (`<platform>/*.md` files that pass `note_path` and
  the transcript checker, so an unrelated Markdown file in a platform folder is left out), the marker and the scaffold
  files. Nothing else is staged. Other files in the folder stay untracked and are named.
- **The folder README.** If `README.md` is byte for byte the folder README the tool shipped, it is replaced by the
  library README and committed. If it was changed, it is kept, named and left out of the commit, and the library README
  is not written.
- **Under the reservation.** The worker is paused, and command filing is refused (exit 3), for the duration.
- **Steps that can be repeated.** `git init -b main`, git identity (as setup), scaffold files created exclusively (an
  existing `how-to.md` or `deleted.json` is kept and named, and an existing `deleted.json` must parse or the switch
  stops before any change), the local `CLAUDE.md` excluded through `.git/info/exclude`, the commit
  `transcripts: start` of exactly the listed paths, then a check that the branch is `main` and the marker is
  committed. Each step first checks whether it is already done, so running it again after a crash finishes the job.
- **Publish last.** Before `KEEP_AS=library` is written, the commit is checked again. Then the conversion record is
  removed and the worker starts in library mode. A failure before the commit removes only the `.git` folder and the
  scaffold files this run created. A failure after the commit leaves the record, so the next try resumes. Notes are
  never touched.
- **Backup stays off** until the person sets an address, which is then checked like any backup address.

Turning a library back into a folder is not offered: the history stays, and the person can stop using Git by hand.

### 6. The command

`transcriber add` works in both modes. `transcriber run` uses the configured device, keeps captions, skips every git
step in folder mode, and on exit 30 returns 1 with the same message. It never switches the device or retries by
itself. `transcriber check <rel>` finds its root by the marker file, in either mode, walking up from the current folder
or taking `--root`, and `<rel>` must pass `note_path`. The lock and the unfinished-setup exit 3 are unchanged. Tests
run `add`, `run` and `check` with Git absent from `PATH`.

## What stays the same

The window's layout, the line, links, downloads, the note format, the checker, the phone route (it works in either
mode), the installer's shape, and any install made before this change. Such an install has no `KEEP_AS` or
`ENGINE_DEVICE` line and a legacy engine manifest, so it reads as a library on the graphics card. First setup is still
skipped for it.

## Checked by hand

- First setup, three times on 2026-11-27, each in a separate test folder on the maintainer's laptop: as a folder on
  the processor with Git absent from `PATH`; as a library on the graphics card; and with the graphics card hidden, so
  its self-check failed and setup finished on the processor.

An automated test checks that deleting a note in folder mode lets a new share file it again, while the original inbox
issue is only closed.

## Not doing

- AMD and Intel graphics cards. whisper.cpp with Vulkan would mean a second engine to build and keep up.
- Labels for who is speaking.
- Choosing a model size.
- Formats beyond `.txt` and `.srt`, such as VTT, Word or PDF.
- Editing the text in the window.
- Mac and Linux.
- Turning a library back into a folder.

## Known limits

- A junction placed later inside a folder the person picked is not guarded against at the level of each open file. It
  is unlikely, and it only reaches the person's own files.
- There is no separate check of the processor's instruction set. The real encode in the self-check is the test.
- The processor's own no-progress limit waits for a measurement, rather than a guessed number.
- Pending outbox rows and cached privacy answers are not tied to the folder when `TRANSCRIPTS_PATH` changes in
  Settings. It takes a library user changing folders with a batch still pending, and the outbox's own hash check
  refuses a mismatched file.
