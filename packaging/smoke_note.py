"""Makes a tiny made-up transcripts folder for the build's smoke test: ``python packaging/smoke_note.py <folder> <bundle>``.

First checks the built bundle itself: every package file ``bundle_files.datas`` lists must be in ``<bundle>\\_internal``
at its place, so a file left out of the bundle stops the build here (the build environment's own copy of the package
proves nothing about the bundle). Then writes the folder's marker file, copied from the bundle's own scaffold, and one
made-up note (the package's own note writer, so it passes the checker), and prints the note's path inside the folder.
The build then runs the built ``transcriber.exe check`` on it, which proves the bundle starts and reads its data.
"""

import sys
from datetime import date
from pathlib import Path

import study_transcriber
from study_transcriber.download import VideoInfo
from study_transcriber.note import note_rel, render_note
from study_transcriber.paragraphs import Paragraph
from study_transcriber.repo import MARKER

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bundle_files  # noqa: E402 - beside this script

MARKER_SOURCE = "scaffold/study-transcriber-repo.txt"


def missing_from_bundle(bundle: Path) -> list[str]:
    """The package files the bundle should carry and does not, as ``<destination>/<name>`` under ``_internal``."""
    package = Path(study_transcriber.__file__).resolve().parent
    internal = bundle / "_internal"
    return sorted(f"{destination}/{Path(source).name}" for source, destination in bundle_files.datas(package)
                  if not (internal / destination / Path(source).name).is_file())


def make(folder: Path, bundle: Path) -> str:
    missing = missing_from_bundle(bundle)
    if missing:
        raise SystemExit("the bundle is missing package files: " + ", ".join(missing))
    today = date(2026, 1, 2)
    link = "https://www.youtube.com/watch?v=MUsmoke0001"
    info = VideoInfo("youtube", "MUsmoke0001", "Made-up smoke test", "Made-up creator", 60, link, False)
    rel = note_rel(info, today)
    note = folder / rel
    note.parent.mkdir(parents=True, exist_ok=True)
    (folder / MARKER).write_bytes((bundle / "_internal" / "study_transcriber" / MARKER_SOURCE).read_bytes())
    note.write_text(render_note(info, ["smoke"], [Paragraph(0.0, "Hello there.")], today, link), encoding="utf-8", newline="")
    return rel


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: smoke_note.py <folder> <bundle>")
    print(make(Path(sys.argv[1]), Path(sys.argv[2])))
