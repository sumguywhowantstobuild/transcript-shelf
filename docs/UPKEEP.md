# Upkeep

Keeping Transcript Shelf current, changing how it keeps your transcripts, moving to a new laptop, and stopping use. First
setup is in [SETUP.md](SETUP.md); the phone route and its keys are in [PHONE.md](PHONE.md).

## Updates

What updates itself, and what does not (Settings, **Updates**, says the same):

| Part | How it stays current |
|---|---|
| Transcript Shelf | Not by itself. Settings, **Check for a new version**, looks at the project's releases page and says "A newer version is out: &lt;version&gt;." or "You have the newest version." When a newer one is out, **Open the download page** appears under the words and opens the page in your browser. You download the newer installer from [the download page](https://transcript-shelf.arielmaningas.com/download/), check its fingerprint as in [SETUP.md](SETUP.md#installing-from-the-installer), and install it over the old one. |
| yt-dlp | Updates itself at each start (it is run once per start with its own update option). |
| The speech engine | Fixed, and checked by SHA-256 fingerprints. A new Transcript Shelf says when it needs a newer engine, and the setup fetches it. It is never replaced silently. |
| FFmpeg, Git, Deno | Through their own installers (for example `winget upgrade --id Gyan.FFmpeg -e`). Transcript Shelf checks at each start that they are found. |

To install a newer Transcript Shelf: quit it from its tray icon (**Quit**), run the new installer (Windows shows the same
unsigned warning as the first time: see [What Windows shows](SETUP.md#what-windows-shows)), and open it again. The
installer refuses while Transcript Shelf is open or a `tshelf run` is working (a quick `tshelf add` does not stop
it), so wait for a run to finish first. It replaces the program and keeps your settings, line, engine and
transcripts. If a newer version needs a newer speech engine, the board says so and first setup's **Speech engine** step
fetches it.

Housekeeping you do not need to do: after a link is filed, its run folder in the working folder is removed; at each
start, run folders older than 7 days that no listed link uses are removed. A failed link's folder stays so it can be
retried.

## Going back

To go back to an older Transcript Shelf, run the older installer over the newer one, in place.

1. Quit Transcript Shelf from its tray icon (**Quit**) and let any `tshelf run` finish.
2. Copy the folder `%LOCALAPPDATA%\transcript-shelf` somewhere safe, as a safety step, so that your files are still
   there if the older version cannot read what the newer one saved. Make the copy now, after Quit: a copy made while
   the app is still writing its line of waiting videos can be broken.
3. From the project's releases page, pick the newest release older than the one you have (a pre-release counts) that
   is not withdrawn; a withdrawn release's notes carry a line starting with the word Withdrawn, so it is never that
   one. Check its SHA-256 against the release page, then run its installer. Do not uninstall first.
4. Open Transcript Shelf again.

If the older version does not open or cannot read your line, quit it, run the newer installer again (the one you had,
from its release page, with its SHA-256 checked), then put the copy back in place of `%LOCALAPPDATA%\transcript-shelf`
before you open Transcript Shelf. Only the first public release, 0.2.0, has no older release to go back to.

The older installer replaces the program and keeps your settings, line, key, engine and transcripts, as a newer one does
over an older one. Uninstalling first is not a way back: the uninstall removes the working folder and the laptop key (see
[Stopping use](#stopping-use)), so you would set up again from the start.

Each release is checked this way before it is offered, in two runs on a clean machine. In one, its installer goes over
the newer build of the same code (one patch up). In the other, the newest published release, the one step 3 would pick,
is installed, upgraded to the new build, and stepped back to. After each, the settings, the line, a made-up key and the
transcripts folder must all be exactly as they were. Those files are made up, so the check cannot show whether an older
release can read a real file a newer one saved.

## Making a folder a study library

If you chose **A folder** and later want the history, the optional backup and the Obsidian table:

1. Install Git if it is not found (Settings, **Programs**, shows where it looks).
2. In Settings, under **Transcripts**, press **Make it a study library…**. (It shows only for a folder, and only once
   Git is found. Save or undo a folder change first, and restart Transcript Shelf if you changed the folder, so the saved
   folder is the one in use.)
3. A list shows what will be kept in the history (the notes that pass the checker, the marker, the shipped files) and
   what stays out (other files, named). Press **Convert**, or **Cancel** to change nothing. If Git has no name and
   email, it asks for them; they are used for this folder only.
4. While it runs, the worker pauses and the `tshelf` command refuses to file (exit code 3). When it ends, the
   board shows the library's controls. A folder that is already a Git repository is not converted; it explains why and
   changes nothing. Your notes are never touched.

There is no backup yet; add one under **Backup** in Settings (below). A library is not turned back into a folder. If
you stop wanting Git, you can stop using it by hand; the notes stay plain files.

### The backup (study library only)

In Settings, **Backup**, enter the address of a **private** GitHub repository (`https://github.com/<owner>/<name>`) and
press **Test**. Transcript Shelf shows "Private repository. Backups go here." only after GitHub shows it is private; it
checks again for each push (an answer is used for one push, and only within a few minutes of the check), and a public
repository or one it cannot reach is never pushed to. A new address applies
at once when the saved folder is the one Transcript Shelf is working in, and Settings connects the library to it itself: once
GitHub shows the address private, a library with no `origin` (one made from a folder with **Make it a study library…**)
gets `origin` set to the address, and no terminal step is needed. Nothing is sent to the old address from the moment you
press Save, and the new one is used once it is connected. If GitHub could not be reached then, press **Save** again later
(nothing needs to be changed first): a saved address whose library has no `origin` is connected again at any Save. An
`origin` that already sends to the same address is left as it is. An `origin` that sends anywhere else is never changed: the backup keeps saying it needs you, and its help
says what to do. If you change the address while the saved folder is not the folder Transcript Shelf is working in (you
saved another folder and have not restarted, or you change both in one Save), the address is saved but the running app is
not told and nothing is connected, so the folder in use does not push its history to an address meant for another
library; it takes effect at the next start, and if the library has no `origin` by then, the backup says so and its help
gives the one command that adds it. A cleared address stops the backup at once and removes nothing: `origin` stays.
The reverse is not guarded: if you change only the folder and keep the address, the next start pushes the new folder to
that address, which is right when you moved the same library, so set the address for the new folder yourself when it
is a different one (both repositories must be private).

## Switching the speech engine's device

Settings, **Programs**, **Speech engine**: choose **Graphics card** or **Processor** and press **Switch**. A new
engine is set up and checked first and takes the place of the working one only when it passes, so a failed switch
changes nothing. It is refused while a link is running. If Transcript Shelf closes in the middle, the next start asks:
keep the new device, or go back (or decide later). A link that fails because the engine could not be used offers **Use
the processor instead**; it switches and then tries that one link again. Transcript Shelf never falls back to the processor
on its own.

## A new laptop

Keys are never copied between laptops. The phone needs nothing.

1. **On the old laptop:** let the line empty (or remove what is waiting). Your transcripts folder is the one thing to
   move.
2. **On the new laptop:** download Transcript Shelf from [the download page](https://transcript-shelf.arielmaningas.com/download/),
   check its fingerprint, install it and run first setup ([SETUP.md](SETUP.md)).
3. **Bring the transcripts back.**
   - A folder: copy the folder across (a USB drive or any sync you like), then pick it in **Transcripts folder**.
   - A study library with a backup: clone the private backup, `git clone <backup address> <folder>`, then pick that
     folder. It brings the whole history. (The small local file for assistant sessions is kept out of Git on purpose,
     so it is not in the backup; the folder's README says how to recreate it.)
4. **Phone route:** make a new laptop key with the **same expiry date as the phone key** (a custom date, so one date
   still covers both), paste it in Settings, **Set up the phone…** (see PHONE.md), then enter that date under Phone
   inbox, **Expiry date**: the new install has no date, so it shows no reminder until you do. Delete the old laptop's
   key on GitHub. The phone key and the shortcut stay as they are.
5. Set the backup address again under **Backup** if you use one, and press **Test**.

## Stopping use

What stays: your transcripts folder, and its GitHub copy if you made one. They are plain files; Obsidian or any editor
opens them. Uninstalling never deletes them.

1. Let the line empty, or note what is waiting. A link waiting in the line is not kept.
2. If you want to keep subtitle files, save them first (**Save subtitles…** in the reader). The tool's own copies
   are removed with its working folder.
3. **Uninstall Transcript Shelf**: Windows Settings, Installed apps, Transcript Shelf, **Uninstall**. It first runs its own
   clean-up, which removes: the laptop key in Credential Manager (`transcript-shelf/inbox-key`), its working folder's
   own files (settings, the line, yt-dlp, run folders, the speech engine it made, the subtitle copies), and its folder
   from your `PATH`; then the installer removes the program. It deletes by name only: anything else in the working
   folder stays, and a box names what was kept (the same list is in `%TEMP%\transcript-shelf-uninstall.txt`). Close
   Transcript Shelf and any `tshelf run` first; the uninstaller refuses while either is running.
4. **Programs installed only for this** (if you want them gone): FFmpeg (`winget uninstall --id Gyan.FFmpeg -e`), Git
   (`Git.Git`), Deno (`DenoLand.Deno`). Buzz, the speech app an early version used, if you installed it, is removed
   from Installed apps like any other; this version does not use it.
5. **On the phone:** uninstall HTTP Shortcuts.
6. **On GitHub:** delete both keys (Settings, Developer settings, Personal access tokens, Fine-grained tokens), then
   delete the inbox repository (the repository's Settings, Danger Zone, **Delete this repository**). Delete the
   transcripts backup repository too only if you no longer want that copy.
7. Optional: remove the folder from Obsidian's vault list.

After this, nothing of Transcript Shelf runs and nothing of yours is lost.

## Where things are

| What | Where |
|---|---|
| Settings file | `%LOCALAPPDATA%\transcript-shelf\settings.env` (the Settings screen edits it; a start problem's notice has **Open settings file**) |
| The line, with what is waiting, running, failed or filed | `%LOCALAPPDATA%\transcript-shelf\line.db` |
| The speech engine | `%LOCALAPPDATA%\transcript-shelf\engine\` (or `ENGINE_PATH`) |
| Subtitle copies | `%LOCALAPPDATA%\transcript-shelf\captions\` |
| The laptop key | Windows Credential Manager, `transcript-shelf/inbox-key` |
| Your transcripts | the folder you picked (`TRANSCRIPTS_PATH`) |
