# Study transcriber: the speech engine without Buzz (design amendment)

Amends `docs/design/2026-10-29-study-transcriber-design.md` and
`docs/design/2026-11-01-transcripts-repo-design.md`. Where they differ, this document wins; everything it does not
mention stays as approved. Status: reviewed 2026-11-02 by a fresh Claude Opus 5.5, because Codex was at its usage limit
(1 high, 4 medium, 10 low; all acted on; re-check 1 medium and 4 lows fixed, 1 low parked). Approved by Ariel 2026-11-02.

## Why

Decided with Ariel on 2026-11-02, during the build (milestones 1 and 2 merged, Task 10 committed on its branch):

1. **A frozen run blocks the line and the screen hides it.** Buzz froze once at start-up, on a plugin step it runs
   every start with no time limit (cause unproven). The window said "almost done" for 13 minutes, because its estimate
   comes from the video's length, not from anything Buzz reports. Buzz prints nothing while it runs.
2. **The tool uses almost none of Buzz.** It uses Buzz's speech engine and its caption file. The window, the queue, the
   plugins and the history are unused, and that is where the start-up cost and the freeze sit.
3. **A measured trial passed** (2026-11-02; numbers below). This reverses the original design's choice to keep Buzz and
   its "not now" on retiring Buzz.

## Trial results

Same model (`small`), word list and engine settings as Buzz, on the laptop's RTX 3060, with Python 3.14:

| | Buzz | Helper |
|---|---|---|
| 14-minute YouTube clip, audio to captions | 38 s | 16 s |
| 14-minute Facebook clip | 35 s | 12 s |
| 4 h 10 min video | 236 s (2026-10-29) | 213 s |
| Loading the engine and model | up to 109 s under load, including the plugin step | about 1.4 s |
| Words matching Buzz's text | | 99.97%, 100%, 99.93% |
| "Claude Code" / "cloud code" on the long video | 173 / 2 | 173 / 2 |
| Repeated captions in a row | none | none |

The long video's differences are 103 small edits of at most 3 words, mostly punctuation. Silence gives an empty file.
Not proven: that the engine never hangs. The no-progress limit below is there for that.

NVIDIA's own cuBLAS 12.9.0.13 was then tried in place of Buzz's copy, its SHA-256 matching NVIDIA's index. Text on the
long video was word for word the same, and the 14-minute clip took 15 s on both when run alternately. One run shows what
a slow moment looks like: the first long run on the fresh files took 563 s, with audio decoding about three times slower
too, which does not touch these libraries. So the cause was the laptop's load or a scan of new files, not the library,
though which of the two is not proven. In that run the first caption took 143 s to appear.

## Requirements (changed)

- (Changed) What the window shows for a link being transcribed comes from the engine's own progress, not an estimate:
  how far through the video it is, and how long the step has run.
- (New) A transcription that makes no progress for 10 minutes is stopped and shown under Failed with its audio kept, and
  the line carries on with the next link.
- (Changed) The tool needs no Buzz installed. Ariel may uninstall Buzz (8.5 GB, plus 3.9 GB of its models) when ready;
  this design does not do it.

## The parts

```
tool (standard library only, as before)
  └─ runs: <engine>\venv\Scripts\python.exe -I <repo>\...\engine_helper.py  <audio> <out dir> <word list>
       ├─ stdout: one JSON line per caption, the tool's sign of life and its progress
       └─ <out dir>\captions.srt, the same caption file the tool already parses
```

- **The engine stays an outside program.** The tool's rule "standard library only at run time" holds: the helper runs
  in its own Python environment, as a child process in the tool's job object, the same way Buzz did. Closing the window
  ends it. A crash or out-of-memory in the engine cannot take the window with it.
- **`engine_helper.py`** is one small script in the package, importing the engine only inside its `main`, so the tool's
  tests can run its pure parts without the engine installed. It does: decode the audio with FFmpeg (already required),
  load the model from a local folder, run faster-whisper's `BatchedInferencePipeline` with Buzz's settings, write the
  captions and report. Decoding with FFmpeg is what Buzz does, and it also avoids a real bug: faster-whisper 1.2.1's own
  decoder fails on the `av` 19 that a plain install picks (seen in the trial).
- **The settings the trial proved,** all of which the helper must repeat: `libs\` first on `PATH` before the engine
  loads; FFmpeg `-nostdin -threads 0 -f s16le -ac 1 -acodec pcm_s16le -ar 16000`; `device="cuda"` (the engine's default
  `"auto"` would silently fall back to the processor), `compute_type="default"`, `cpu_threads` half the processor count;
  temperature 0, the word list as `initial_prompt`, language detected, `no_speech_threshold` 0.4. That last one is passed
  for parity with Buzz, though in the batched path it appears to have no effect: "no speech" comes from the engine's
  speech filter.
- **The caption file stays.** The helper writes `captions.srt.part` and renames it to `captions.srt` when complete, in
  the fresh per-attempt folder. `parse_srt`, `group`, the note and everything after them do not change.
- **A clean end.** After the rename the helper flushes and calls `os._exit(0)`, which skips Python's own teardown of the
  graphics libraries, the usual place for a slow or crashing exit to turn finished captions into a false failure.
- **No network at run time.** The model is given as a local path and `HF_HUB_OFFLINE=1` is set. ONNX Runtime, which
  faster-whisper uses to find the speech, has telemetry on by default in its official builds (its `docs/Privacy.md`). In
  the installed 1.31.1 the code holds the older Windows trace provider, and the `ORT_DISABLE_TELEMETRY` variable the same
  document offers does not appear in it, so setting that variable would do nothing. The helper therefore imports
  `onnxruntime` and calls `disable_telemetry_events()` before any session is made, and sets the variable as well, in
  case a later version honours it. The document warns one start-up event may already have fired before that call can
  run. This replaces `BUZZ_DISABLE_TELEMETRY`.
- **The helper runs with `-I`** (ignores `PYTHON*` variables, the user's packages and the current folder) and with its
  working folder set to the engine folder, so a planted file in a run folder is never imported.

## Progress and the limit

- **Protocol:** one JSON object per line on stdout, flushed: `{"at": <seconds>, "of": <seconds>}` after each caption.
  The tool accepts only that shape with finite numbers, and a line counts as progress only when `at` is greater than
  the last one. Any other line is ignored.
- **No heartbeat, on purpose.** A timer thread in the helper would keep reporting life while the engine itself is stuck,
  which is the failure this exists to catch. Only real captions count.
- **The limit:** 10 minutes with no accepted line, from the start of the step, one fixed number. The longest wait
  measured is 143 s before the first caption of the 4-hour video on a busy laptop (57 s when quiet), for decoding and
  finding the speech, so the limit is about four times that and allows for a much longer video. Long silences are not a
  problem, because the engine skips them before it starts writing captions.
- **Laptop sleep does not count.** The clock can keep running while a laptop sleeps, so waking would otherwise kill a
  healthy run. The watcher counts in ticks of about a second, and a gap between ticks counts as one tick.
- **What happens at the limit:** the helper and its children are killed, and the link fails at step `transcribe` with
  `No new text for 10 minutes, so the run was stopped. The audio is kept at: <path>`. `retry` brings it back and reuses
  the audio, as every failure does. It is not retried automatically: a run that froze once should not hold the line a
  second time without Ariel seeing it.
- **A kill that does not take.** A process stuck in a graphics driver may not die at once, and `venv\Scripts\python.exe`
  is a launcher with the real interpreter as its child, so the kill goes down the tree. The launcher's exit alone proves
  nothing, because the interpreter can outlive it. So after the kill the runner waits up to 60 seconds for both the
  launcher's exit and the end of stdout, which comes only when the interpreter's copy of the pipe has closed, and it
  joins its reader thread with the same bound. If either is missing, the link fails with `The stuck run could not be
  stopped. Close this window and open it again; if links still fail, restart the laptop. The audio is kept at: <path>`,
  and the runner stops waiting, so the tool itself never hangs. Links after it may fail on the graphics card until then;
  they show under Failed and `retry` brings them back. Holding the line for this case is not worth the machinery.
- **The window:** `transcribe, 0:43, at 9:23 of 14:46`; before the first caption `transcribe, 0:08, getting ready`. The
  time estimate and its "about 28 times real time" constant go, along with the "almost done" wording, so the screen only
  says what it knows.
- **A new runner** beside `run` in `proc.py`: `run_watched(cmd, env, cwd, stderr_path, on_line, stall_seconds) ->
  WatchedResult(code, stalled, unstoppable)`, where `on_line` returns whether the line was progress, and an optional
  `clock` parameter lets a test jump the time. It reads stdout line
  by line on a thread and sends stderr to the given file, so neither pipe can fill and block the child. `run` stays as it
  is for every other program.

## Failures in plain words

| What happens | The tool's response |
|---|---|
| No progress for 10 minutes | As above |
| The graphics card cannot be used (helper exit code 30: any engine failure from import to the first caption, such as the driver, a library or out of memory) | `The graphics card could not be used. The audio is kept at: <path>`; there is no slow fallback to the processor, because a silent fallback makes a 4-hour video take hours and looks like a freeze |
| The audio cannot be decoded (exit code 31) | `That audio could not be read. The audio is kept at: <path>` |
| Any other non-zero exit | `The transcriber did not finish (exit code N). The audio is kept at: <path>` |
| The engine folder is missing or incomplete at start | Blocks links and says to run the engine setup, like the other missing programs |
| No speech | Empty caption file, the existing `NoSpeech` |

The stderr file stays in the run folder for diagnosis; its text is never shown on screen, since it can hold strangers'
text from a title or path.

## Installing the engine

- **Where:** `%LOCALAPPDATA%\study-transcriber\engine\` by default, with `venv\`, `libs\` and `model\`. About 1.5 GB in
  all: 281 MB, 735 MB and 461 MB. Setting: `ENGINE_PATH`. `BUZZ_PATH` and `BUZZ_MODEL_SIZE` are removed (an unknown name
  stops the tool with a message, so an old settings file says so; no settings file exists on this laptop today). The
  model size is fixed at `small`: the trials found `large-v3-turbo` adds nothing, and the model's hash is pinned.
- **One setup script, run by hand once per laptop** (`python -m study_transcriber.engine_setup`). Never run by the tool
  itself, so a download or an upgrade never happens during normal use. It stops at the first failed check and leaves a
  working engine in place: it takes the tool's lock and refuses if the tool is open, deletes any `engine.new\` left by an
  earlier run, builds in `engine.new\`, checks the build, and only then swaps it in (below).
  1. A Python environment, installed with `pip --require-hashes --only-binary=:all:` from `requirements-engine.txt`
     (pip-compile with hashes, like `requirements-dev.txt`): faster-whisper 1.2.1, ctranslate2 4.8.4, and everything
     they pull in.
  2. `libcublas-windows-x86_64-12.9.0.13-archive.zip` (549 MB) from NVIDIA's download server, checked against a SHA-256
     pinned in the script; only `cublas64_12.dll`, `cublasLt64_12.dll` and `LICENSE` are extracted.
  3. The `small` model's files from `Systran/faster-whisper-small` at a pinned revision, each checked against a pinned
     SHA-256. These hashes are taken from the copy Buzz already holds and compared with the published ones when the
     task is built. Downloading (461 MB) rather than copying from Buzz is the one path that also works on a new laptop.
  4. A self-check: the helper, run from `engine.new\`, imports the engine, loads the model on the graphics card and
     encodes one block of zeros (silence alone would skip the graphics card). A failure stops the setup here.
  5. A manifest, `engine.json`, listing the setup's version and each file's name and size.
  6. The swap, for an upgrade: `engine\` to `engine.old\`, `engine.new\` to `engine\`, then delete `engine.old\`, with a
     few retries because a virus scan of new files can briefly hold them. A run that finds `engine.old\` and no `engine\`
     puts it back first. It replaces `engine\` only when that folder holds a manifest, so a wrong `ENGINE_PATH` never
     removes someone's folder.
- **The start check** reads the manifest and checks its version and each listed file's name and size. It does not re-hash
  1.2 GB on every start. A missing or older manifest blocks links and says to run the setup, so changed pins are noticed.
- **Upgrades:** edit the pins and the setup's version, and re-run the setup. Nothing updates itself; unlike yt-dlp, this
  engine has no site that changes under it.

### Licences and ownership

faster-whisper, CTranslate2, ONNX Runtime and the Whisper `small` model are MIT; PyAV is BSD-3 and its Windows wheel
bundles FFmpeg libraries, including GPL `libx264` and `libx265`. NVIDIA's cuBLAS is under the CUDA Toolkit licence. None
of these files go into the repo: the script downloads them onto the laptop, so the repo redistributes nothing. There is no account, key or login in any of it. It all lives on
the laptop and moves by re-running the setup.

### Alternatives checked

- `nvidia-cublas-cu12` on PyPI: no Windows wheel, Linux only.
- Purfview's standalone Whisper build and its DLL bundle: no licence declared, last pushed November 2025.
- whisper.cpp (active, v1.9.5): no official Windows downloads, community builds unverified, and it would need new
  word-list and quality trials.
- Borrowing the libraries from Buzz's folder: proven in the trial, but a Buzz update could move or change them, and it
  keeps 8.5 GB installed for two files.

## Security plan changes

| Risk | Change |
|---|---|
| 8, Buzz reports laptop details | Becomes: the engine's parts report usage. The helper calls `onnxruntime.disable_telemetry_events()` before any session, and `HF_HUB_OFFLINE=1` is set. Tested by a fake module recording the call and its order, and in the live run by confirming the helper opens no network connections. That check cannot see the installed build's trace provider, which goes through Windows' own diagnostics rather than a connection of its own, so the call is relied on for those events, and one start-up event may fire before it. The 2026-11-02 trial ran without the call |
| 13, closing the window leaves a program running | Wording changes from Buzz to the helper; the same test holds, with the stall kill added |
| New: a tampered engine or library download | Every file is pinned by SHA-256, and the setup refuses a mismatch; runtime has no network need. Tested with a wrong hash, on small fake files |
| New: strangers' audio reaches FFmpeg and the engine | Same exposure as before: Buzz did the same with the same parts. Run as an argument list; text comes back only as captions, which `parse_srt` already treats as untrusted |

## What changes in the code

- `captions.py`: `buzz_command` and `buzz_env` become `engine_command` and `engine_env`; `transcribe` uses `run_watched`
  and the messages above. `parse_srt` and everything below it do not change.
- `proc.py`: adds `run_watched`.
- `startup.py`, `settings.py`, `.env.example`: the engine replaces Buzz.
- `console.py`, `app.py`, `worker.py`: progress from the helper replaces the estimate; `buzz-<attempt>` becomes
  `engine-<attempt>`.
- `download.py`: the download failure message becomes `Could not download that video. It may be private, removed, or the
  site changed.` Its old advice to open a saved video in Buzz goes, and this amends the approved design's fallback: the
  tool still takes only links, so a video it cannot download has no route to a note through the tool (see Not now).
- New: `engine_helper.py`, `engine_setup.py`, `requirements-engine.in`, `requirements-engine.txt`, `tests/fakes/fake_engine.py`
  (replacing `fake_buzz.py`).
- CI gains two checks: `requirements-engine.txt` installs with `--require-hashes --only-binary=:all:` on Windows, and the
  `pip-audit` job covers it as well as the development file. CI has no graphics card, so the real engine is checked only
  in the live run.

## How we'll know it works

- **Tests, with a fake engine:** a fake that prints one line and then sleeps is killed at the limit (given a short limit),
  children included, and the link fails with the message and the audio kept; a fake that prints nothing, one that keeps
  printing rubbish, and one that repeats the same `at` are all stopped; a fake whose parent dies while a child keeps
  stdout open gives the "could not be stopped" failure without hanging the tool; a large clock jump counts as one tick; each exit code gives its message;
  the command holds `-I`; the window shows "at x of y".
- **Tests of the setup, on small fake files:** a wrong hash stops it; an open tool stops it; a leftover `engine.new\` is
  removed; a failed self-check leaves the old engine working; the swap recovers from `engine.old\`; a folder with no
  manifest is not replaced; the start check blocks on each missing piece and on an older manifest.
- **Live, with the real engine:** the setup on this laptop from nothing, then a second time as an upgrade; the same videos
  filed through the tool with text matching the Buzz-made captions at 99% or better, and `check_note.py` passing; typing
  during a run still works; Buzz closed or absent from the path throughout; no network connection opened by the helper
  during a run. The kill is also tried once on the real helper, by giving it an unrealistically short limit in a scratch
  run.

## Stays as approved

The line, the window's typing, one worker at a time, the word list and its setting, the caption parsing, paragraphs, the
note, the check, the write, the outbox, commits and pushes.

## Not now

- Using the processor when the graphics card is not available.
- Choosing the model in settings.
- Uninstalling Buzz: Ariel's call, after this has been used for a while. The tracker's "remove the unused turbo model"
  item goes with it.
- A local video file as input. Today, Buzz by hand is the only route for a video the tool cannot download, which is worth
  weighing before uninstalling it. Add this if that case turns out to matter.
- A time limit on the whole step. Progress is what shows a run is alive; a long video is not a stuck one.
