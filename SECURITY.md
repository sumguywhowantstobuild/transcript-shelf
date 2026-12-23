# Security

## Reporting a vulnerability

Please report it privately, not as a public issue: open this repository's **Security tab**, choose **Report a
vulnerability**, and describe what you found and how to reproduce it. Only the maintainer sees the report. There is no
email address for reports.

This is a one-person project, so a reply can take a few days.

## Supported versions

Only the latest release gets fixes. If you are on an older one, update first (Settings, **Check for a new version**),
then report again if the problem is still there.

## What the app keeps, and where

- **The working folder**, `%LOCALAPPDATA%\transcript-shelf`: your settings, the line of links waiting to be filed,
  yt-dlp, the speech engine, subtitle copies and the folders of runs in progress.
- **Your transcripts**, in the folder you pick in first setup. The app never deletes the folder itself. It deletes a
  single note only when you click **Delete…** and confirm, and then only into the library's history (a study library,
  where **Bring it back** restores it) or the Windows Recycle Bin (a plain folder). When the Recycle Bin can't take a
  note, the app refuses rather than delete it for good. If Windows deletes one for good anyway (for example after a Yes
  to Windows' own warning that it will delete the file permanently), the app says the note was deleted for good.
- **The phone key**, if you use the phone route: the laptop's key is kept only in Windows Credential Manager, under
  `transcript-shelf/inbox-key`, never in a file. The phone's key lives in the HTTP Shortcuts app on your phone.
- **The speech engine**, in its own folder inside the working folder.

Transcribing happens on your computer, and your transcripts stay on it unless you turn on the optional GitHub backup of
a study library, which pushes them to your own private repository.

## What goes over the network, and to whom

- **The video sites** (YouTube, TikTok, Facebook, Instagram, X), through yt-dlp, to get the video or post you asked for.
- **X's embed service**, `publish.x.com`: only for an X post, with or without a video, to read its words.
- **X itself**, `api.x.com`: the app's own call goes there only for a link that leads to an X Article, to read its text.
  It asks the way X's own page does for a visitor who isn't signed in: with the public key that page sends for everyone,
  and a visitor pass it asks X for each time and doesn't keep. No account is used. yt-dlp asks the same address about
  any X link.
- **yt-dlp's own update**: each time the app starts working, yt-dlp checks GitHub for a newer version of itself and
  updates itself if there is one.
- **The speech engine's setup**: its Python runtime from GitHub, its packages from PyPI, the speech model from Hugging
  Face and, for the graphics card version, NVIDIA's libraries from NVIDIA. yt-dlp itself comes from its GitHub releases,
  checked against the SHA-256 it publishes. The engine's packages and downloads are checked against pinned SHA-256
  values.
- **GitHub, for the phone route**: the laptop collects links from your own private inbox repository with your own key.
- **GitHub, for a backup**: only if you keep a study library and choose a backup, the app pushes it to your own
  repository, and asks GitHub again for each push whether that repository is private (an answer is used for one push,
  and only within a few minutes of the check).
- **GitHub, for the update check**: only when you press **Check for a new version**, the app asks GitHub for the newest
  release. It sends no key and no personal data.

There is no analytics, no telemetry and no account. The app makes no other network calls.

## The installer is an unsigned preview

The installer is not signed yet, so Windows SmartScreen may say it comes from an unknown publisher. Before you run it,
check that the download is the one that was published: each release lists the installer's SHA-256 and has a `.sha256`
file beside it. In PowerShell:

```
Get-FileHash .\TranscriptShelf-Setup-<version>.exe -Algorithm SHA256
```

The hash it prints must be the one on the release page. If it differs, do not run the file. The steps are also in the
[setup guide](docs/SETUP.md#installing-from-the-installer).
