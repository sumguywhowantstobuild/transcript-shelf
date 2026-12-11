# Setup

How to get Transcript Shelf running from nothing, for someone who has just downloaded it from
[the download page](https://transcript-shelf.arielmaningas.com/). It is a Windows desktop app: you paste a video link, drop
a video file on its window, or share a post from your phone, and a transcript note lands in a folder you chose. Each
step below says what to do, what you will see, and when it last passed on a real machine. "Passed" dates come from real
runs only; where a step has not run on the current screen yet, it says so.

## Prerequisites

- **Windows 11, 64-bit (x64).** This is what it is tested on. Windows 10, 64-bit, is expected to work but untested.
  Transcript Shelf installs for your own user, with no administrator rights.
- **Free disk space.** The speech engine is downloaded once. The download is about 1.0 GB for the graphics card
  version and about 512 MB for the processor version. While it sets up it needs more room for a moment: about 4 GB
  free (graphics card) or 3 GB free (processor). The setup refuses to start with less and says so.
- **An internet connection** for the engine download, for yt-dlp, and for fetching each video. Transcribing itself
  happens on your laptop; nothing you transcribe leaves it, unless you choose to back up your notes to your own GitHub.
- **An NVIDIA graphics card is optional.** Without one, the speech engine runs on the processor, which is slower
  (see "The processor and its speed" below).
- **Git is optional.** It is needed only if you keep your transcripts as a study library (see "Two ways to keep
  transcripts"). A plain folder needs no Git.
- **A GitHub account is optional.** It is needed only for the phone route and for a private backup of a study
  library. Pasting links at the laptop works without one. Owner: you; the phone inbox, its two keys and any backup
  repository belong to your account.
- **Obsidian is optional**, for browsing your transcripts as a table and a graph. Transcript Shelf's **Open in Obsidian**
  button works for a folder Obsidian already has as a vault. If it doesn't, the reply line says: "Obsidian doesn't know
  this folder yet. In Obsidian, use Open folder as vault on <folder>, then press Open in Obsidian again." (**Copy
  folder** puts the folder on the clipboard.) Do that once; the button then opens it.

Where things live:

- The program: `%LOCALAPPDATA%\Programs\Transcript Shelf` (installer) or the folder you cloned (source).
- Its working folder: `%LOCALAPPDATA%\transcript-shelf\`. It holds `settings.env`, the line of links
  (`line.db`), yt-dlp, the speech engine, subtitle copies (`captions\`) and a folder for each run in progress.
- Your transcripts: the folder you pick in first setup. Transcript Shelf never deletes the folder itself. It deletes a
  single note only when you click **Delete…** and confirm, into the library's history (a study library) or the Recycle
  Bin (a plain folder). When the Recycle Bin can't take a note, nothing is deleted. If Windows deletes one for good
  anyway (for example after a Yes to Windows' own warning that it will delete the file permanently), Transcript Shelf
  says so.
- The laptop key for the phone route: only in Windows Credential Manager, under `transcript-shelf/inbox-key`.

## Steps

1. **Install Transcript Shelf** (with the installer from the download page, or from source; both are described right
   after this list, with what Windows shows on the way).
   - Check: it opens a window titled Transcript Shelf. The first time, the window is the setup screen, headed
     **Set up Transcript Shelf**.
   - Passed, on the earlier build (before it was renamed Transcript Shelf on 2026-12-03, so these dates do not cover the
     renamed installer or window): installer, 2026-11-28 (a fresh standard Windows account); install, upgrade and
     uninstall on a clean CI runner, 2026-12-01. From source, 2026-11-27 (the same fresh account). The renamed build:
     not yet (its CI run on an exact commit, and the phase 7 live check, are still to be recorded here).

2. **Download the speech engine.** In the setup list, open **Speech engine**. It shows the graphics card it found,
   or says "No NVIDIA graphics card found: the processor will be used." Choose **Graphics card** or **Processor**
   (the one it suggests is preselected), then press **Download the engine** (it shows the size). **Carry on while
   it downloads** opens the next step and leaves the download running. At the end it transcribes a short test clip
   to prove the engine works. If the graphics card version fails that test, the step offers **Use the processor
   instead**.
   - Check: the row's summary reads "&lt;card&gt; · ready" or "Processor · ready", and the step says "The speech
     engine is set up."
   - Passed: 2026-11-27 on the earlier setup screen (same step logic; a graphics card, the processor, and a
     faked card failure that finished on the processor). The current one-list screen: not yet (phase 7 live
     check).

3. **Choose where transcripts go.** Open **Transcripts folder**. The folder box starts as `Transcripts` inside your
   user folder (not Documents: see "Detours"); **Change…** picks another. Choose **A folder** or **A study
   library**, then press **Use this folder**. A study library asks for a name and an email if Git has none; they are
   used only for that folder's history.
   - Check: the row reads "A folder · &lt;path tail&gt;" or "A study library · &lt;path tail&gt;", and the folder
     now holds `.study-transcriber-repo` and a `README.md`.
   - Passed: 2026-11-27 on the earlier setup screen (a folder with Git absent, and a library). The current screen:
     not yet (phase 7 live check).

4. **Check the programs.** Open **Programs**. Transcript Shelf needs FFmpeg and FFprobe (they read the sound out of a
   video), yt-dlp (it downloads the video), and Git only for a study library. Deno is optional: it lets yt-dlp open
   YouTube links, and other sites work without it. For a missing program the step shows its install line
   (`winget install --id <id> -e`) with a **Copy** button: paste it into PowerShell (press the Windows key, type
   PowerShell, press Enter), then come back. **Get yt-dlp** downloads it into the working folder and checks it
   against the SHA-256 that yt-dlp publishes. The step looks again when you press **Check again** and whenever you
   return to the window, so a program installed meanwhile is seen without a restart.
   - Check: the row reads "All found", and the line under **Check again** says "Checked just now: everything
     needed is found."
   - Passed: 2026-11-27 (a program installed while the window was open was seen on coming back to it).

5. **Try one link (recommended, not required).** Open **Try one link**, paste a short public video of a minute or
   two, and press **Try it**. It is filed as a real note, which you can delete afterwards. It opens once the speech
   engine is ready.
   - Check: the row reads "Worked", and the step shows "Filed: &lt;title&gt; (&lt;site&gt;)." with an **Open note**
     button.
   - Passed: 2026-11-27 on the earlier setup screen. The current screen: not yet (phase 7 live check).

6. **Phone inbox (optional).** Needs a GitHub account. **Set up the phone inbox…** opens Settings' phone setup. The
   page asks for an inbox name and a laptop key first: [PHONE.md](PHONE.md#making-the-inbox) has numbered steps for
   making both, and the rest of the route. **Not now** settles the step and you can come back from Settings later.
   - Check: the row reads "Set up", or "Later" if you pressed **Not now**.
   - Passed: 2026-11-26 for the phone route itself, on a real Android phone (four sites shared, the failure
     dialogs, a key renewal). The phone step inside the current setup screen: not yet (phase 7 live check).

7. **Shortcut (optional).** The installer makes the Start menu entry; the step then says "Made by the installer."
   From source, tick **In the Start menu** and/or **On the desktop** and press **Add shortcut**.
   - Check: the row reads "Made by the installer" or "Made".
   - Passed: 2026-11-27 (from source, on the earlier screen). Made by the installer: not yet (phase 7 live check;
     the clean-runner check of 2026-12-01, on the earlier build, confirmed the Start menu entry exists after an install;
     the renamed installer's own run is not yet recorded).

8. **Finish setup.** It works once the three needed steps (Speech engine, Transcripts folder, Programs) are done.
   Pressed too early, the footer says what is left. You can reopen the setup list any time from Settings, **Open
   first setup…**.
   - Check: the board opens, with the add box at the top.
   - Passed: 2026-11-27 on the earlier screen. The current screen: not yet (phase 7 live check).

### Installing from the installer

1. **Download** `TranscriptShelf-Setup-<version>.exe` from [the download page](https://transcript-shelf.arielmaningas.com/download/),
   or from the project's releases page (`https://github.com/sumguywhowantstobuild/transcript-shelf/releases`), where each
   release also carries the installer's SHA-256 in a `.sha256` file beside it. Until the first preview is published
   there, there is no installer to download: wait for it, or install from source (the "Installing from source" section
   below).
2. **Check its fingerprint before you run it.** Open PowerShell in your Downloads folder (in File Explorer, open
   Downloads, then type `powershell` in the address bar and press Enter) and run `Get-FileHash
   .\TranscriptShelf-Setup-<version>.exe -Algorithm SHA256`. The hash it prints must be the one in the `.sha256` file,
   which is also the fingerprint the download page shows. PowerShell prints it in capital letters and the file and the
   page use small ones: that difference does not matter, every letter and digit must be the same. **If it doesn't
   match, stop: don't run it.** Delete the file and download it again from the page.
3. **Run it.** This early preview is unsigned, so Windows shows a warning about an unknown publisher first. What you will
   see, and how to let just this file through, is in "What Windows shows" below.
4. Click through: Welcome, Shortcuts (a desktop shortcut is optional), Ready, Installing, Finished. Leave "Open
   Transcript Shelf now" ticked.
5. The installer also adds its folder to your own `PATH`, so a new terminal can run `tshelf add`, `tshelf
   run` and `tshelf check`.

The installer refuses to run while Transcript Shelf is open or a `tshelf run` is working (a quick `tshelf add` does
not stop it): close the window from its tray icon first (**Quit**), or wait for the run to finish. An upgrade is the same
installer for a newer version; it replaces the program and keeps your settings, line and engine.

Closing the window keeps Transcript Shelf running in the system tray, so it goes on filing links and checking the phone
inbox; the first time, a notification says so. Quit it from its tray icon (right-click, **Quit**). To make closing the
window quit instead, choose **Quit** under **When I close the window** in Settings.

### What Windows shows

The first two ways below let **this one file** through, and the third lets one Defender detection through, each only
after the file's fingerprint matched. None of them switches Windows' protection off.

- **Most PCs: SmartScreen's blue box, "Windows protected your PC".** It says the app is from an unknown publisher.
  Choose **More info**, check that the file name is `TranscriptShelf-Setup-<version>.exe`, then choose **Run anyway**.
  This is the usual way; you answer it once for this file.
- **To open this file without the box:** right-click the installer in File Explorer, choose **Properties**, and on the
  **General** tab tick **Unblock**, then **OK**. That removes the "downloaded from the internet" mark from this one file
  (PowerShell's `Unblock-File` does the same), so Windows no longer asks about it. Only do this after the fingerprint
  matched.
- **If Microsoft Defender Antivirus blocks or removes the file:** first make sure the entry is about this installer
  and that you checked the file's fingerprint before Defender acted; if you could not check it, don't allow it, and
  report it as [SECURITY.md](../SECURITY.md) says. If you did: open **Windows Security**, **Virus & threat protection**,
  **Protection history**, select the entry, then **Actions**, **Allow on device**. That allows the detection the entry
  names on this PC, not only this file, so take it back once Transcript Shelf is installed: **Virus & threat
  protection**, **Allowed threats**, select it and remove it. If the file had been removed, download it again from the
  page and check its fingerprint again before running it.
- **Smart App Control is on, or a work PC's policy blocks unsigned apps:** Windows refuses to run the installer, and
  there is no way past it for this one app (Smart App Control has no list of allowed apps). Wait for the signed release.
  Turning Smart App Control off would switch it off for every app, so this guide does not ask you to; on a work PC, ask
  whoever runs it.
- **After installing, if Windows blocks the transcripts folder:** that is ransomware protection, and it has its own
  per-app allow list; see "Windows blocks the transcripts folder" under "Detours".

This guide never asks you to switch off SmartScreen (Windows Security's **Reputation-based protection**) or to exclude
a folder from scans: those would lower the protection for every file, not just this one.

### Installing from source

You need Python 3.14 and, for the commands below, a PowerShell window in the project folder.

1. `py -3.14 -m venv .venv`
2. `.venv\Scripts\python.exe -m pip install --require-hashes --only-binary=:all: -r requirements.txt`, which installs
   the runtime packages (PySide6 and PyYAML). Add `-r requirements-dev.txt` to run the tests. The third file,
   `requirements-build.txt`, is only for building the installer (`packaging\build.ps1`). The speech engine's own
   packages are not installed here: first setup downloads them (`src\transcript_shelf\engine\requirements-engine.txt`
   pins them).
3. `.venv\Scripts\python.exe -m pip install -e . --no-deps`, which also gives you the `tshelf` command inside the
   `.venv`.
4. `.venv\Scripts\python.exe -m transcript_shelf` starts the window.

Every `requirements*.txt` is hash-pinned; pip refuses a file whose hash differs.

## Two ways to keep transcripts

First setup asks, inside the **Transcripts folder** step.

- **A folder** (the default). Notes are plain Markdown files, one subfolder per site, in the folder you chose. No
  Git is needed, nothing is ever pushed, and there is no backup. If you delete a note (the **Delete…**
  button in its Read panel sends it to the Recycle Bin, or delete it yourself in File Explorer), the same video can be
  filed again the next time you paste or share its link.
- **A study library.** The same notes, in a folder that is a Git repository of its own: batch commits, an optional
  private backup on GitHub, a list of deleted videos so they are not filed again, notices for notes you changed by
  hand, and an Obsidian table. It needs Git. Deleting a note here is also the **Delete…** button in its Read panel:
  the note stays in the library's history and can be brought back from the app, with your edits. A note you delete or
  change outside the app (in Obsidian or File Explorer) shows a notice with buttons to finish the deletion, bring the
  note back or save your edit.

Both write the same note format. A folder can become a library later (Settings, **Make it a study library…**;
see [UPKEEP.md](UPKEEP.md)); a library is not turned back into a folder. The mode cannot be changed in setup once a
test link has run.

## The processor and its speed

The speech engine can run on a graphics card (NVIDIA) or on the processor. Setup suggests the graphics card only
when it finds NVIDIA's driver; otherwise it suggests the processor. The processor is used only by your choice, never
as a silent fallback. It is slower: a 10-minute video takes about 1 to 4 minutes on a recent laptop. A long video
takes proportionally longer; the live check in [TESTING.md](TESTING.md) records the real figures for a video over
an hour.

## Where subtitles live

When a note is filed, its captions are kept as `<number>.srt` in `captions\` inside the working folder (not in your
transcripts folder). What is kept are the short lines timed to the speech that the engine made; they are checked against
what was said when the note is filed, and **Save subtitles…** in the reader saves them. If they fail that check, the
engine's own long captions (about 30 seconds each) are kept instead, and the same button saves them; its save dialog
is then titled **Save long captions (about 30 seconds each)**. Deleting a note does not delete its captions, and uninstalling Transcript Shelf removes them (save
the ones you want first).

## The phone route

Sharing a post from your phone needs a GitHub account, an Android phone and a free app that Google Play lists as
"HTTP Request Shortcuts" (once installed it shows as "HTTP Shortcuts"). The whole route is in [PHONE.md](PHONE.md),
step by step: making the inbox and the two keys (fine-grained, the inbox only, Issues read and write, 366 days, made
the same day), installing the app, importing the shortcut, where its lock and its share switch are, and renewing the
keys before they expire. Transcript Shelf's own guide buttons in Settings open that file.

## Detours that cost time

- **Windows blocks the transcripts folder.** Windows' ransomware protection (Controlled folder access) guards
  Documents, Pictures, Music and Videos, and treats a new program as unknown. That is why the suggested folder is
  in your user folder instead. If it blocks a folder anyway, the window shows "Windows is blocking the transcripts
  folder" with the steps: **Open Windows Security**, Add an allowed app, Recently blocked apps, pick
  `TranscriptShelf.exe` (and `tshelf.exe` if the command was blocked), then quit Transcript Shelf from its tray icon
  and open it again. Not in the list? Press **Copy program location** and use Browse all apps. Or move the folder
  out of the guarded places and set `TRANSCRIPTS_PATH` in the settings file.
- **A program installed while setup is open is not seen.** Press **Check again**, or switch to another window and
  back; the step reads Windows' saved search path again.
- **A folder on a USB stick or a FAT32 or exFAT drive is refused.** Notes are saved with hard links, which those
  drives do not support. Pick a folder on your main drive.
- **A folder inside OneDrive or another Git repository.** It works, but that software may copy your notes too; the
  step says so.
- **SmartScreen warns about the installer.** Expected until it is signed; see "What Windows shows".
- **The installer says Transcript Shelf is running.** Quit it from its tray icon (or let a `tshelf run` finish), then
  run the installer again.
- **HTTP Shortcuts asks "Text to send" on every share.** An older shortcut left variables with the same names, and
  the app merged them with the imported ones. Delete the old variables (see [PHONE.md](PHONE.md#detours)).
