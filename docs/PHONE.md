# The phone route

Share a post from your phone (TikTok, Facebook, Instagram or X), and its link waits in a private GitHub inbox until
Transcript Shelf, running on your laptop, collects it and files the transcript. Nothing else happens on the phone.

This route is optional. It needs a free GitHub account and an Android phone, and takes about 10 minutes, once. Pasting
a link or dropping a video file at the laptop works without any of this, and is the main way in. How the route fits
into first setup is in [SETUP.md](SETUP.md).

How it works, in short: your phone adds one item (a GitHub "issue") to a private repository, the inbox, using the
**phone key**. Transcript Shelf on the laptop reads the inbox's open items with the **laptop key**, adds each link to its
line, and only then closes the item. Two keys, so either can be cut off on its own.

## Making the inbox

On GitHub, make a new repository, for example `<your-github-name>/transcript-shelf-inbox`. Make it **private**, and leave
it empty. Transcript Shelf and the phone shortcut both refuse an inbox that is public, because the whole shared text goes
into it.

## Making the phone key

In a browser, signed in to GitHub: your profile picture, **Settings**, **Developer settings**, **Personal access
tokens**, **Fine-grained tokens**, **Generate new token**. Then:

- Token name: for example "Transcript Shelf phone".
- Expiration: a custom date 366 days from today. Write the date down; you will enter it in Transcript Shelf.
- Resource owner: your own account.
- Repository access: **Only select repositories**, and pick the inbox, only.
- Permissions: under Repository permissions, set **Issues** to **Read and write**. Leave everything else at No
  access. (GitHub adds read-only Metadata for any repository key by itself.)
- **Generate token.** GitHub shows the key once. Keep the page open until it is pasted into the shortcut (see
  "Importing the shortcut").

## Making the laptop key

Make it the same way, **on the same day**, with the same one repository, the same Issues read and write permission and
the same expiry date. Name it differently, for example "Transcript Shelf laptop". Both keys must be made the same day so
that one date covers both and you renew them together.

## Where each key lives

- **The laptop key** lives only in Windows Credential Manager (a generic credential named
  `transcript-shelf/inbox-key`, kept on this laptop only). You paste it into Transcript Shelf once, in Settings, **Set
  up the phone…**, the **Laptop key** box, then **Check and save**. Transcript Shelf checks it once against the inbox
  (the inbox must be private and the key must be able to read its issues) and saves it only if GitHub says yes. It
  is never written to a file, a log or a message, and it is never shown on screen. Uninstalling Transcript Shelf removes
  it.
- **The phone key** lives only in HTTP Shortcuts, as a secret variable that is kept out of exports, behind the app's
  lock (see "Importing the shortcut"). It is never in the shortcut file.

Then write the expiry date into Transcript Shelf: Settings, **Phone inbox**, **Expiry date**, or step 4 of the phone
setup page. One date covers both keys. From 14 days before it, the board reminds you to renew. Transcript Shelf does not
rely on GitHub sending an email.

Checked against GitHub's own documentation on 2026-12-02 (managing personal access tokens): the menu path above, that
a fine-grained key can be limited to selected repositories, and that GitHub shows the key once.

## Installing HTTP Shortcuts

The share button is an app called **HTTP Shortcuts**, by Waboodoo (on Google Play its listing is called "HTTP Request
Shortcuts"). It is free and open source, has no ads, and runs on Android 8 or newer. Install it from Google Play or
from F-Droid. The F-Droid build sends no crash reports. The shortcut file was made for version 4.10.0 (released
2026-11-13, the latest when this guide was written).

## Importing the shortcut

1. **Get the file.** In Transcript Shelf, Settings, **Set up the phone…**, step 3, **Get the shortcut** shows
   `send-to-transcript-shelf.json` in a folder window. (From source it is `src\transcript_shelf\phone\send-to-transcript-shelf.json`.)
   Send the file to the phone yourself, for example by email to yourself, then open it with HTTP Shortcuts. Or, on the
   phone, open [the file in the project's repository](https://github.com/sumguywhowantstobuild/transcript-shelf/blob/main/src/transcript_shelf/phone/send-to-transcript-shelf.json)
   and save it with GitHub's **Download raw file** button (or open **Raw** and save the page as a file). It is the same
   file, and it contains no key.
2. **Import it.** The app imports one shortcut named **Send to Transcript Shelf** and four variables: `shared_text`,
   `phone_key`, `inbox` and `link`.
3. **Fill in two values.** `inbox` is the inbox name, `<your-github-name>/transcript-shelf-inbox`. `phone_key` is the
   phone key you made. The import has already set `phone_key` to "Treat value as secret" and "Exclude stored value
   from exports"; check both boxes are still ticked if you edit it.
4. **Turn on the app's lock** in HTTP Shortcuts' own settings. The app's documentation says a secret variable is
   still reachable from a shortcut or an export, and recommends a lock to protect it fully.
5. **Check the two share boxes.** On the variable `shared_text` (the one that receives what you share; `link` is
   filled in by the shortcut's script, not by you), "Allow Receiving Value from Share Dialog" must be ticked. On the
   shortcut, "Show as app shortcut on launcher" must be ticked: that box is what puts **Send to Transcript Shelf** in the
   Share menu (Android's Direct Share). The import ticks both. The first time you share, Android may list it under
   More; after that it moves up.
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
3. Transcript Shelf checks the inbox when it opens, every 5 minutes while it is open, and whenever the line empties. The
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

The app lock on HTTP Shortcuts is what keeps the key from a person who has your unlocked phone but not your app.

## Detours

- **"Send to Transcript Shelf" is not in the Share menu.** Tick "Show as app shortcut on launcher" on the shortcut, and
  "Allow Receiving Value from Share Dialog" on the `shared_text` variable. The first time, look under More.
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
