# Delete from the app, open in Obsidian, and the words a stranger needs

**Date:** 2026-12-08. **Status:** approved by Ariel 2026-12-08. **Drawings:** [2026-12-08-delete-and-obsidian/](2026-12-08-delete-and-obsidian/index.html).

**Amends:**
- [2026-11-09-task-steps-design.md](2026-11-09-task-steps-design.md): task 23 "delete a transcript I don't want",
  and section 4's rows for "Deleted (23)", "Fixed by hand (20)" and "Deleted by hand".
- [2026-11-20-anyone-can-use-it-design.md](2026-11-20-anyone-can-use-it-design.md): folder mode now has a delete, which
  makes no git call.

Everything else in those designs stands.

## Why

Version 0.2.0 was installed from the public page and set up the way a stranger would. These things came up:

- **Deleting a note only works through a Claude session.** A note deleted in Obsidian leaves a notice saying "ask Claude
  to finish deleting it". A stranger has no Claude to ask.
- **There is no way to read a note in Obsidian straight from the app.**
- **Read gives the wrong reason for a missing note.** It says the note "doesn't match the transcript rules", in a box
  squeezed to one word wide.
- **Emoji in titles show as an empty box.**
- **The phone page assumes you already know the next step.** It asks for an inbox nobody has said to make, and for a
  key with no way to make it. Once the key is saved, its box still asks for one. It counts a last step that only
  happens later.
- **The folder step says "Preparing the folder…"** while it is really waiting for a download to finish.

In 2026-11-09, task 23 turned down "the tool commits the deletion itself" for one reason: a mistaken delete, or an
Obsidian sync glitch, would be saved and pushed without anyone noticing. This design keeps that concern and answers it
differently:

- The app commits a deletion or an edit only when the person clicks a button.
- That button sits in a notice that names the notes it will act on.
- The app never commits these changes by itself.

## Decisions

Each decision gives options and a pick. Ariel approves or changes the picks.

### D1. Where Delete lives

- **A (pick):** in the Read panel, as the last action under THE FILE, after a divider. The button reads "Delete…", in a
  quiet danger style.
- **B:** on each Filed today row. That row is for a quick look and has two buttons already, so a third one next to
  "Read" invites mistakes.
- **C:** both places.

### D2. Where "Open in Obsidian" lives

- **A (pick):** it becomes the first action under THE FILE, as the accent button. The row's "Open note" (and the reply line's, the same button) also opens in
  Obsidian when Obsidian knows the folder, either as a vault of its own or inside a larger vault. In every other case
  (Obsidian not installed, its vault list unreadable, or this folder not in it) the row's Open note opens the file in
  Windows' own app for `.md` files, exactly as in 0.2.0.
- **B:** add an "Open in Obsidian" button to each row as well.

  Only the explicit "Open in Obsidian" button gives the reply that exists today when Obsidian doesn't know the folder:
  "Obsidian doesn't know this folder yet…", with Copy folder.

### D3. The confirm

The confirm is a small dialog over the Read panel. It names the note's title and site, and Cancel is the default.
Closing the dialog also cancels. The words depend on the mode and the note:

"From a link" means the note's `video_id` is the site's own id; a note whose id starts `file-` came from a dropped file,
even when it shows a link (a dropped file whose link details failed). A `file-` note gets no deleted-list entry: the
list is never consulted for it (`worker.py:393`).

- **Study library, a note from a link:** "It leaves your folder and is added to the deleted list, so the same video
  isn't filed again. It stays in the library's history: while the video is still online, paste its link again and
  choose Bring back my note to get it back, with your edits. Or use Bring it back on the line that says it was
  deleted."
- **Study library, a note from a dropped video file:** "It leaves your folder. It came from a video file, not a link, so
  it can be brought back only from the line that says it was deleted, until your next add, drop or delete."
- **Plain folder:** "It goes to the Recycle Bin. You can restore it from there."
- **Edited by hand since it was filed** (library only): the edit is saved to the history first (one `--only` commit of
  that note, under the lock), then the note is deleted, so Bring back returns the edited version. The words add "Your
  edits are saved first, so they come back with it."
- **A note with no readable id** (D7): "The video won't be refused if it's shared again."

### D4. Bringing a note back (library)

The note comes back exactly as it was when deleted, with the person's marks, tags and edits. Nothing is downloaded or
transcribed again. There are two ways back:

- **Right after a delete:** the reply line says "Deleted: <title>." with **Bring it back**. This works for every note,
  including one made from a dropped file. The reply is kept, like today's deleted-link refusal, against later plain
  replies (a "Filed:" from the running line, a backup line) until the person's own next action replaces it: adding a
  link, dropping a file, another delete or Bring it back. The push asked for after a delete is silent: it posts no
  reply.
- **Later, for a note from a link:** pasting or sharing the link again replies "You deleted this on <date>: <title>"
  with **Bring back my note** (accent) beside **File it anyway**. File it anyway transcribes the video again. The note
  is found by searching the history for the latest commit that deleted a path whose committed front matter has that
  platform and id (this also finds notes deleted by 0.2.0's Claude procedure and notes renamed before they were
  deleted). When none is found: "No saved copy of this note was found in the library's history. File it anyway
  transcribes it again." A video since removed from the site never reaches this reply (the link fails first), which is
  why the confirm says "while the video is still online".

No screen lists the deleted notes. In folder mode, Windows' Recycle Bin is the way back.

### D5. A note not yet saved to the library's history

A note filed a moment ago may still be waiting for the next batch commit.

- **A (pick):** the delete saves it to the history first, then deletes it, so it can come back like any other note. The
  outbox entries for that note and for `deleted.json` go too, so the next batch reports nothing missing.
- **B:** refuse with "It's still being saved. Try again in a moment."

### D6. Notes changed outside the app (library)

Today these notices say "ask Claude". Instead, each notice names the notes it acts on, at most five, and its buttons
act only on those five. When there are more, the notice adds "3 more after these", and those come in the next notice
once these are settled. A note that changes after the notice appeared waits for the next notice.

| What happened | Notice | Buttons |
|---|---|---|
| Deleted in Obsidian or Explorer | "Deleted in your folder": N notes were deleted outside the app: titles. They're still in the library's history. | **Bring them back**: restored as last saved. **Finish deleting** (accent): one commit, with the deleted-list entries. |
| Edited | "Changed in your folder": You edited <title> (or: You edited N notes: titles). Your edits aren't in the library's history yet. | **Open note** (only for one note), **Save my edit** (accent; "Save my edits" for several) |
| Renamed | "Renamed in your folder": <title> was renamed to <name>. It's kept as it is. | **Save the new name** |
| Added by hand | "Added to your folder": <name> was added by hand. It's kept as it is, and isn't part of the backup until you save it. | **Save it** |
| The deleted list can't be read | WARN "Deleted list can't be read": deleted.json in your library can't be read, so deleted videos aren't being refused. Fix or delete that file, or bring back its last saved copy. | **Show in folder**, **Bring back the last saved copy** (restores `deleted.json` from `HEAD` under the lock, after `_state_problem`; refuses unless `deleted.json` is a regular file or absent, never over a link or junction; "No saved copy of the deleted list was found in the library's history." when `HEAD` has none) |

**What counts as what:**
- **Same video (a rename):** a note deleted from the folder, plus a new, uncommitted note in the same platform folder
  whose front matter platform and `video_id` equal those of the deleted note's last saved copy (read through the
  checker). The file name is never used for this: Obsidian renames to whatever the person types.
- **Added by hand:** a new `.md` that is not a rename and not a note the app filed. A note the app filed is known by its
  path among the line's filed rows, even after its outbox row is gone.

A rename never puts the video on the deleted list. A deletion that is finished takes each note's title, site and id
from its last saved copy, read through the checker; a `file-` note gets no entry.

### D7. Notes the checker refuses

The Read panel keeps today's WARN box for these notes, now laid out so it can be read. THE FILE still offers Delete.

- In folder mode, nothing else is needed.
- In a library, the deleted-list entry takes its platform, id and title from the note's last saved copy in the history,
  read through the checker (the file name is never parsed for an id: both the title part and the id can hold dashes).
  When that copy can't be read either, the note is deleted without an entry and the confirm says "The video won't be
  refused if it's shared again."

### D8. A note that is gone

The Read panel shows a box tagged GONE with "This note isn't in the folder any more." and "It may have been deleted or
moved." THE FILE offers only Show in folder.

### D9. Emoji in titles

"Segoe UI Emoji" and Windows 11's "Sans Serif Collection" go last in the app's font lists, after the existing fallbacks,
so emoji and rare symbols in titles are drawn. Eliding a long title never cuts an emoji in half.

Found while building (2026-12-08): the empty box in 0.2.0 was not an emoji. Qt on Windows already falls back to Segoe UI
Emoji for those. The X post's title began with U+AA5C, a Cham sign used as decoration, which only Sans Serif Collection
has among the fonts Windows installs. Windows 10 doesn't ship that font, so there such a symbol still shows as a box, as in
0.2.0 (Windows 10 is untested, as the page says).

### D10. The phone page

- **THIS LAPTOP**, while no laptop key is saved, opens with "First make a private, empty repository on GitHub for your
  inbox, then a key that can read it." and a **How to make these** link. The link opens the guide's "Making the inbox"
  section, which leads into "Making the laptop key".
- **A saved key** shows its box empty, with the placeholder "•••••••••••• Saved. Paste a new key only to replace it."
  The dots are only a placeholder, never text in the field, so Check and save can never send them.
- **The page counts five steps:** "N of 5 done". At 5 of 5, with the inbox name and the laptop key saved, a done line
  reads "Phone setup is done. Share a post any time; it arrives here." At 5 of 5 without them, it reads "The steps are
  ticked, but the inbox name and laptop key below aren't saved yet, so shares can't arrive."
- **Step 6, "See it arrive here",** carries an OPTIONAL tag and still ticks itself when a share arrives.
- **Step 2** reads "Install HTTP Request Shortcuts", with the line "On Google Play it's called HTTP Request Shortcuts;
  once installed it shows as HTTP Shortcuts. Free and open source."

### D11. The folder step while it waits

While the yt-dlp download is still ahead of the folder job, the step says "Waiting for the yt-dlp download to finish,
then preparing the folder…". Once the folder job starts, it says "Preparing the folder…" as today.

A disabled "Use this folder" must look disabled. Today the app's style sheet has a disabled look only in the library
dialog: none for its amber buttons elsewhere, nor for outlined buttons outside the Read rail, so a disabled button looks
enabled. The build gives both the library dialog's disabled look (found while drawing, 2026-12-08).

In every notice with two buttons, the main action is the second one, drawn in the accent colour as the app does:
Finish deleting, Save my edit.

### D12. The guide

`docs/PHONE.md` gets these changes:

- Numbered steps for making the inbox and the laptop key, and "the repository you just made" wherever "the inbox"
  could be unclear.
- The app's lock: ⋮ → Settings → Lock App. It means nobody can change the shortcut or read its key without your
  password, and it locks again after 10 minutes in the background.
- The share switch: edit the shortcut → Trigger & Execution Settings → "Show as app shortcut on launcher". This switch
  is what puts Send to Transcript Shelf in the Share menu.
- Google Play's name for the app at its first mention.
- `docs/SETUP.md` says deleting happens in the app.

## Rules

- **Paths:** every delete, restore and save acts on the final path that passed `repo.note_path`'s containment check,
  checked again at the click. The path must be a regular file, not a link or a folder, and is never built from a title.
- **One git lock:** every git write in a library goes through one lock, so it never runs alongside the worker's batch,
  push or `take_off`. That covers deleting, bringing back, finishing deletes, saving edits and the worker's own writes.
- **Before any commit:** each commit checks `_state_problem` first. On a branch other than `main`, or during a merge, it
  refuses in plain words.
- **All or nothing:** if a step fails, only the paths that step touched are put back in the folder and the index. Other
  staged work keeps its staged bytes.
- **Deleting in a plain folder:**
  - It uses the Recycle Bin and never deletes permanently.
  - When the Recycle Bin can't take the note (it is off for that drive, or too small), nothing is deleted and the reply
    says so.
  - It makes no git call.
- **Captions:** deleting a note doesn't delete its captions. This is unchanged.
- **Text from outside:** titles and file names shown in a confirm, notice or reply are plain text.
- **Never on the window's thread:** delete, bring back, finish deleting and save run as background jobs, because the
  git lock can be held by a push for a minute or more. While one runs, the confirm closes and the reply line says
  "Deleting…" (or "Bringing it back…", "Saving…"); the Read panel's buttons are off until it ends.

## When it goes wrong (reply words)

| Case | Reply |
|---|---|
| The Recycle Bin can't take the note | "Not deleted: the Recycle Bin on this drive is off or too small, and Transcript Shelf never deletes a note for good. Delete it yourself in File Explorer if you're sure." |
| The library is on another branch or mid-merge | "Not deleted: the library is in the middle of a merge, or not on its main branch. Finish that first, then try again." (and "Not brought back:", "Not saved:" for the others) |
| A commit failed and was put back | "Not deleted: the library's history couldn't be saved, so the note was put back as it was. Try again in a moment." |
| `deleted.json` unreadable at delete time | "Not deleted: the deleted list (deleted.json) can't be read. Fix that first (see the notice above)." |
| The note changed between the confirm and the click (moved, renamed, now outside the folder) | "Not deleted: the note changed while the question was open. Open it again from the board." |
| Bring it back / Bring back my note / Finish deleting fails (a file already at that path, or no saved copy) | "Not brought back: a note is already at that place in your folder." / "No saved copy of this note was found in the library's history. File it anyway transcribes it again." / "Not finished: <reason in the same words as above>." |

Each of these is drawn (drawings 20 to 22), with the "Deleting…" state (in the Read panel's footer line, since the
board's reply line is hidden while Read is open). Two build notes from the drawings: the reply line wraps to a second
line rather than cutting a long reply with an ellipsis (up to four lines; the Read panel's footer line does the same),
and a one-button notice row draws its button in the accent colour when that button is the main action (Save my edits),
where a row's button otherwise follows the notice level.

Settled when the screens were put beside the drawings (2026-12-09), where a drawing and the app's own rules differed:
the Cancel button shows its focus ring only when the keyboard was used last, as every button does; the Read panel's
buttons are dimmed while the question is open and while the delete runs; a ticked step's Done button stays green, as
before; a button with nothing to act on looks disabled (Check now and Copy with no inbox name or key); after a bring
back that failed, its button stays on the reply so it can be tried again; and an open setup step shows its words under
its name, not beside it.

## Out of scope

- A list of deleted notes.
- Deleting several notes at once.
- Deleting captions.
- Editing, moving or renaming notes inside the app.
- Removing a video from GitHub's history.
- Registering the folder as an Obsidian vault for the person.

## Review

One review by a fresh Opus 5.5 at high, 2026-12-08: 13 findings (2 high, 9 medium, 2 low), all fixed in one round
(edits saved before a delete; the Deleted reply kept and the push after a delete silent; link and dropped-file notes
told apart by id; Bring back my note found by front matter in the history, with words for none; no id read from file
names; renames matched by front matter; buttons act on the five notes named; the row's Open note falls back to
Windows' app; the deleted-list notice says what to do; reply words for every failure, run off the window's thread;
the phone page's done line only when shares can arrive; filed notes never called "added by hand"; smaller words).
The re-check of those fixes left three, which Ariel approved with the design ("Approve with fixes", 2026-12-08):
the dropped-file confirm says "until your next add, drop or delete"; renames are matched by front matter in the plan
too; "Bring back the last saved copy" refuses a link and says when there is none.

**Approved by Ariel, 2026-12-08**, with every pick as recommended.
