# The phone route

Share a post from your phone (TikTok, Facebook, Instagram or X), and its link waits in a private GitHub inbox until
Transcript Shelf, running on your laptop, collects it and files the transcript. Nothing else happens on the phone.

This route is optional. It needs a free GitHub account, an Android phone and a free app that Google Play lists as
**HTTP Request Shortcuts** (once installed it shows as **HTTP Shortcuts**, the name this guide uses from here on). It
takes about 10 minutes, once. Pasting a link or dropping a video file at the laptop works without any of this, and is
the main way in. How the route fits into first setup is in [SETUP.md](SETUP.md).

How it works, in short: your phone adds one item (a GitHub "issue") to a private repository, the inbox, using the
**phone key**. Transcript Shelf on the laptop reads the inbox's open items with the **laptop key**, adds each link to its
line, and only then closes the item. Two keys, so either can be cut off on its own.

Do the sections in order. Transcript Shelf's phone page (Settings, **Set up the phone…**) asks for the inbox name and
the laptop key before anything else, so those two come first here; the page's numbered steps then follow the rest.

## Making the inbox

The inbox is a private, empty repository on your own GitHub account. Make it first: both keys are made for it.

1. On GitHub, signed in, choose **+** at the top right, then **New repository**.
2. Owner: your own account. Repository name: for example `transcript-shelf-inbox`.
3. Choose **Private**. Transcript Shelf and the phone shortcut both refuse an inbox that is public, because the whole
   shared text goes into it.
4. Leave it empty: no README, no .gitignore and no licence.
5. Press **Create repository**.

Wherever Transcript Shelf or the shortcut asks for the inbox name, it is `<your-github-name>/transcript-shelf-inbox`:
your GitHub name, a slash, then the repository's name (not its web address).

## Making the laptop key

A key is what GitHub calls a fine-grained personal access token. Make this one on the laptop, in a browser signed in
to GitHub:

1. Your profile picture at the top right, **Settings**, then **Developer settings** in the left sidebar.
2. **Personal access tokens**, **Fine-grained tokens**, **Generate new token**.
3. Token name: for example "Transcript Shelf laptop".
4. Expiration: a custom date 366 days from today. Write the date down; you will enter it in Transcript Shelf.
5. Resource owner: your own account.
6. Repository access: **Only select repositories**, and pick the repository you just made
   (`<your-github-name>/transcript-shelf-inbox`), only.
7. Permissions: under Repository permissions, set **Issues** to **Read and write**. Leave everything else at No
   access. (GitHub adds read-only Metadata for any repository key by itself.)
8. Press **Generate token**. GitHub shows the key once: copy it.
9. In Transcript Shelf: Settings, **Set up the phone…**. Type the inbox name in **Inbox name**, paste the key in
   **Laptop key**, then press **Check and save**. Transcript Shelf checks the key once against the repository you just
   made (it must be private, and the key must be able to read its issues) and saves the name and the key only if
   GitHub says yes.
10. Copy something else (a few words) so the key leaves the clipboard.

Make the phone key the same day (the next section), so that one expiry date covers both keys.

## Making the phone key

Make a second key **on the same day**, this time in the phone's browser, so the key never has to be sent from one
device to another. Follow steps 1 to 8 of "Making the laptop key", with two differences:

- Token name: for example "Transcript Shelf phone".
- Expiration: the same date as the laptop key, so that one date covers both keys and you renew them together.

Everything else is the same: your own account, **Only select repositories** with the repository you just made
(`<your-github-name>/transcript-shelf-inbox`) and no other, and **Issues** set to **Read and write**. GitHub shows the
key once. Keep the page open until the key is pasted into the shortcut (see "Importing the shortcut").

## Where each key lives

- **The laptop key** lives only in Windows Credential Manager (a generic credential named
  `transcript-shelf/inbox-key`, kept on this laptop only). You paste it into Transcript Shelf once (step 9 of "Making
  the laptop key"). It is never written to a file, a log or a message, and it is never shown on screen: once it is
  saved, its box shows dots and "Saved. Paste a new key only to replace it." Uninstalling Transcript Shelf removes it.
- **The phone key** lives only in HTTP Shortcuts, as a secret variable that is kept out of exports, behind the app's
  lock (see "Importing the shortcut"). It is never in the shortcut file.

Then write the expiry date into Transcript Shelf: Settings, **Phone inbox**, **Expiry date**, or step 4 of the phone
setup page. One date covers both keys. From 14 days before it, the board reminds you to renew. Transcript Shelf does not
rely on GitHub sending an email.

Checked against GitHub's own documentation: the buttons for a new repository and the menu path for a key on 2026-12-08
(creating a new repository; managing personal access tokens), and on 2026-12-02 that a fine-grained key can be limited
to selected repositories and that GitHub shows the key once.

## Installing HTTP Shortcuts

Search Google Play or F-Droid for **HTTP Request Shortcuts**, by Waboodoo: both stores list the app under that name.
Once it is installed, its icon and its own screens say **HTTP Shortcuts**. It is free and open source, has no ads, and
runs on Android 8 or newer. The F-Droid build sends no crash reports. The shortcut file was made for version 4.10.0
(released 2026-11-13, the latest when this guide was written; the stores' names were read on 2026-12-08).

## Importing the shortcut

The names in bold are the app's own, as HTTP Shortcuts 4.10.0 shows them (read from the app's own text on 2026-12-08).
**⋮** is the three-dot menu at the top right of the app's main screen.

1. **Get the file.** The file is `send-to-transcript-shelf.json`, and it has to reach the phone. On the laptop, in
   Transcript Shelf, Settings, **Set up the phone…**, step 3, **Get the shortcut** opens this section of the guide in
   the laptop's browser. Open the same page on the phone (send yourself its address, for example by email). There, tap
   [the file in the project's repository](https://github.com/sumguywhowantstobuild/transcript-shelf/blob/main/src/transcript_shelf/phone/send-to-transcript-shelf.json)
   and save it with GitHub's **Download raw file** button (or open **Raw** and save the page as a file). It contains no
   key. (Running from source, the same file is `src\transcript_shelf\phone\send-to-transcript-shelf.json`; send it to
   the phone yourself, for example by email to yourself.)
2. **Import it.** In HTTP Shortcuts: **⋮**, **Import / Export**, **Import from File**, and pick the saved file (or open
   the saved file with HTTP Shortcuts). The app imports one shortcut named **Send to Transcript Shelf** and four
   variables: `shared_text`, `phone_key`, `inbox` and `link`.
3. **Fill in two values.** **⋮**, **Global Variables**. Open `inbox` and enter the inbox name,
   `<your-github-name>/transcript-shelf-inbox` (the repository you just made). Open `phone_key` and paste the phone
   key. The import has already set `phone_key` to "Treat value as secret" and "Exclude stored value from exports";
   check both boxes are still ticked if you edit it.
4. **Check the two share boxes.** The import ticks both, so this is a look, not a change. On the variable: **⋮**,
   **Global Variables**, `shared_text` (the one that receives what you share; `link` is filled in by the shortcut's
   script, not by you): "Allow Receiving Value from Share Dialog" must be ticked. On the shortcut: press and hold
   **Send to Transcript Shelf**, **Edit**, **Trigger & Execution Settings**: "Show as app shortcut on launcher" must be
   ticked. Despite its name, that switch is what puts **Send to Transcript Shelf** in Android's Share menu. The first
   time you share, Android may list it under More; after that it moves up.
5. **Turn on the app's lock.** **⋮**, **Settings**, **Lock App**, and choose a password. With the lock on, nobody can
   change the shortcut or read its key without that password, and the app locks itself again after 10 minutes in the
   background. While it is locked, an open padlock (**Unlock**) at the top of the main screen takes the place of
   **⋮**: tap it and enter the password before you change anything. The app's documentation says a secret variable
   is otherwise still reachable from a shortcut or an export, and recommends the lock to protect it fully.
6. **Copy something else** (a few words) so the key leaves the clipboard.

What the shortcut does when you share: it finds the first web link in what was shared (it ignores the words around
it), asks GitHub that the inbox is private right now, then adds one item with the link as its title and the whole
shared text as its body. "Saved to inbox" shows briefly. If anything is wrong, a dialog you must dismiss says why and
nothing is sent:

- "Not sent: there's no link in this share." (for shared text with no link in it)
- "Not sent: no connection. Share it again when you're online." (There is no offline queue.)
- "Not sent: GitHub didn't answer. Share it again in a minute."
- "Not sent: the phone key was refused. Make a new key (phone guide, renewing keys)."
- "Not sent: the inbox wasn't found, or the key can't see it. Check the inbox name and the key's permission."
- "Not sent: the inbox is public. Make it private on GitHub, then share again."

A photo (or any file) shared from a post is not shared as text: the shortcut takes text only, so HTTP Shortcuts itself
refuses it ("No suitable shortcuts found") and nothing is sent. Share the post's link instead.

## Sharing a post

1. In TikTok, Facebook, Instagram or X, tap **Share**, then **Send to Transcript Shelf**.
2. "Saved to inbox" shows. Carry on scrolling.
3. Transcript Shelf checks the inbox when it opens, every 5 minutes while it runs, and whenever the line empties.
   Closing its window keeps it running in the tray, so shares keep arriving (unless Settings, **When I close the
   window**, says **Quit**). The
   board then says how many were picked up from your phone. The same post shared twice is filed once.

If something goes wrong at the laptop, the board says so in plain words (for example "Phone inbox: the laptop key was
refused"), and your shares stay safe in the inbox. A shared item that is not a link is left open and listed once.

## Removing a share you did not mean to send

- **Before the laptop has collected it:** in the GitHub app, open the inbox, open the item and **Close** it. Transcript Shelf
  only collects open items, so it never arrives. A closed item stays in the inbox with its whole text and can still be
  read by either key; if it must be gone, delete the item (the repository's owner can).
- **After:** the link is in Transcript Shelf's line. Use **Remove** on its row while it waits, or type `remove 3` (its
  number) in the add box. Paste the link again to put it back. Removing it from the line does not remove it from the
  inbox: the item stays there, closed, with its whole text, readable by either key. If the text must be gone, delete
  the item on GitHub (the repository's owner can).

## Renewing keys

Both keys stop working on the expiry date. From 14 days before it, the board shows a reminder with **Renew…**; the
same page opens from Settings, **Renew keys…**. Renew **both** together:

1. **New phone key.** Make it on GitHub with the same settings (the inbox only, Issues read and write, 366 days).
   Paste it into the shortcut's `phone_key` variable in HTTP Shortcuts, then delete the old key on GitHub (the same
   Fine-grained tokens list: open the old key and delete it).
2. **New laptop key.** Make it the same way, paste it in the renew page. It is checked against the inbox once, then
   kept in Credential Manager in place of the old one. Delete the old one on GitHub too.
3. **New expiry date.** One date for both keys, as GitHub shows it.
4. **Share one post** and press **Check now** to see it arrive.

If you let the keys expire: every share fails with "Not sent: the phone key was refused", so none is lost silently,
and the board says the laptop key was refused. Renewing fixes both. Shares made after the expiry have to be shared
again. If you renew only one key, the other still fails with its own message and the date no longer matches, which is
why both are renewed together.

## A lost phone

1. On GitHub, from any browser: Settings, Developer settings, Personal access tokens, Fine-grained tokens, open the
   phone key and delete it. From then on every share from that phone is refused.
2. While the key existed, whoever held it could do what the key allows and no more: read **every item in the inbox,
   open or closed, with its whole shared text** (Transcript Shelf closes an item after collecting it; it never deletes
   one, and each item's body is the full text you shared, not only the link), add items, and close or edit them. It
   cannot reach your other repositories, your account settings or your laptop, and it is not the laptop key, which is
   unaffected. What it could read is everything you have ever shared to the inbox. To take that away, delete the
   items on GitHub (you, as the repository's owner, can delete an issue), or delete the inbox repository and make a
   new one (then change the inbox name in Settings, make new keys and import the shortcut's values again).
3. Anything someone adds to the inbox goes through the same rules as a share: only web links are taken, and an item
   that is not a link is left open and listed.
4. When you have a phone again, make a new phone key (see Renewing keys, step 1) and import the shortcut again.

The app's lock is what keeps the key from a person who has your unlocked phone but not the lock's password.

## Detours

- **"Send to Transcript Shelf" is not in the Share menu.** In HTTP Shortcuts (tap the open padlock first if the lock
  is on): press and hold the shortcut, **Edit**, **Trigger & Execution Settings**, and tick "Show as app shortcut on
  launcher". Then **⋮**, **Global Variables**, `shared_text`, and tick "Allow Receiving Value from Share Dialog". The
  first time, look under More.
- **The shortcut asks "Text to send" every time.** HTTP Shortcuts merges an imported file with older variables of the
  same name, and an old `shared_text` made for an earlier try won. Delete the old variables (and, if needed, the old
  shortcut), then import the file again.
- **"Not sent: the phone key was refused."** The key expired, was deleted, or was pasted wrongly. Make a new one (see
  Renewing keys).
- **"Not sent: the inbox wasn't found, or the key can't see it."** Check the inbox name (`owner/name`, not the
  address), and that the key was made for that one repository with Issues read and write.
- **"Not sent: the inbox is public."** Make the repository private on GitHub, then share again.
- **The laptop says "the key can't reach" the inbox.** Check the inbox name in Settings and the key's permission.
- **Nothing arrives.** Press **Check now** in the phone setup page. Transcript Shelf must be running for it to collect.
