"""Deleting run folders, behind one guard.

``remove_run`` removes the run folder of a link that is finished or that the person cleared, and ``sweep`` removes the old
ones nobody needs any more (at start). Both go through the same check: a folder is removed only when it is directly inside
``<home>\\runs`` once both are resolved, and is a real folder: a junction or symbolic link (as the run folder itself, or as
``runs``) is refused, so a recorded path can never point the delete somewhere else. A junction inside the folder is removed
as a link; what it points to is never touched (``shutil.rmtree`` does not follow links). Nothing here raises: what cannot
be removed is left for the next sweep.
"""

import os
import re
import shutil
from pathlib import Path

_DAY_SECONDS = 24 * 60 * 60
# The only names the sweep deletes (ASCII only, whole name): what ``worker._new_run_dir`` makes, ``<link id>-<YYYYMMDD>-<HHMMSS>``
# with ``-<n>`` (2 to 99) added when the name is taken, and the folder of the setup's test clip, ``setup-clip-<12 hex>``
# (``setup_steps.try_clip``). A test makes each of those and checks it passes, so the names and this cannot drift apart.
_RUN_FOLDER_NAME = re.compile(r"[0-9]+-[0-9]{8}-[0-9]{6}(?:-(?:[2-9]|[1-9][0-9]))?|setup-clip-[0-9a-f]{12}")
_ERRORS = (OSError, ValueError, RuntimeError)  # a path that cannot be read, or cannot be resolved


def _is_link(path: Path) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


def is_run_folder_name(name: str) -> bool:
    """Whether ``name`` is a name the tool gives its own run folders (the only ones ``sweep`` deletes)."""
    return _RUN_FOLDER_NAME.fullmatch(name) is not None


def _remove_folder(runs: Path, folder: Path) -> bool:
    """Remove ``folder`` when it is a real folder (not a link) directly inside ``runs`` (not a link either), once both are
    resolved. True when it is gone because of this call. May raise what the file system raises: callers catch it."""
    if _is_link(runs) or _is_link(folder) or not folder.is_dir():
        return False
    real, real_runs = folder.resolve(strict=True), runs.resolve(strict=True)
    if real.parent != real_runs:
        return False
    shutil.rmtree(real, ignore_errors=True)
    return not real.exists()


def remove_run(home: Path, run_dir: str | None) -> bool:
    """Remove the run folder ``run_dir`` when it is directly inside ``<home>\\runs``. True when it is gone because of
    this call; False when refused, missing or None, or when the removal failed (the error is not raised)."""
    if not run_dir:
        return False
    try:
        return _remove_folder(Path(home) / "runs", Path(run_dir))
    except _ERRORS:
        return False


def _key(path: Path | str) -> str:
    """A path as a string to compare with another: made absolute with ``..`` collapsed, its folder resolved and the letter
    case folded (``normcase``: Windows ignores case). The last name is not resolved, so a link directly in ``runs`` is
    compared as itself and never as the folder it points to."""
    try:
        parent, name = os.path.split(os.path.abspath(path))
        return os.path.normcase(os.path.join(os.path.realpath(parent), name))
    except _ERRORS:
        return os.path.normcase(str(path))


def sweep(runs: Path, keep: set[Path], now: float, max_age_days: int = 7) -> list[Path]:
    """Remove the direct children of ``runs`` that are named as the tool names its run folders (``is_run_folder_name``), are
    older than ``max_age_days`` at ``now`` (by their own modification time) and are not in ``keep``. Returns what it removed.

    Only real folders and links with such a name go: a plain file in ``runs``, a folder or link named otherwise (someone's
    notes put there), and everything outside ``runs`` stay. A junction
    or symbolic link directly in ``runs`` is removed as a link, under the same rules; what it points to is not touched.
    ``runs`` itself being a link, or missing, removes nothing. One child that will not go never stops the others, and
    nothing raises."""
    removed: list[Path] = []
    try:
        runs = Path(runs)
        if _is_link(runs) or not runs.is_dir():
            return removed
        real_runs = str(runs.resolve(strict=True))
        kept = {_key(path) for path in keep}
        with os.scandir(runs) as entries:
            names = [entry.name for entry in entries]
    except _ERRORS:
        return removed
    cutoff = now - max_age_days * _DAY_SECONDS
    for name in names:
        if not is_run_folder_name(name):  # deleted by name, never by exclusion: anything else in ``runs`` is not ours
            continue
        child = runs / name
        try:
            if os.path.normcase(os.path.join(real_runs, name)) in kept or os.lstat(child).st_mtime >= cutoff:
                continue
            if _is_link(child):
                os.unlink(child)  # the link itself: never the folder it leads to (a junction too, on Windows)
                if not os.path.lexists(child):
                    removed.append(child)
            elif _remove_folder(runs, child):
                removed.append(child)
        except _ERRORS:
            continue
    return removed
