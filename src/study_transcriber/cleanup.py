"""Deleting a link's run folder, behind one guard.

``remove_run`` is the only place the tool deletes a run folder for a link the person cleared. The folder is removed only
when it is directly inside ``<home>\\runs`` once both are resolved, and is a real folder: a junction or symbolic link
(as the run folder itself, or as ``runs``) is refused, so a recorded path can never point the delete somewhere else.
A junction inside the folder is removed as a link; what it points to is never touched (``shutil.rmtree`` does not
follow links).
"""

import os
import shutil
from pathlib import Path


def _is_link(path: Path) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


def remove_run(home: Path, run_dir: str | None) -> bool:
    """Remove the run folder ``run_dir`` when it is directly inside ``<home>\\runs``. True when it is gone because of
    this call; False when refused, missing or None, or when the removal failed (the error is not raised)."""
    if not run_dir:
        return False
    try:
        runs = Path(home) / "runs"
        folder = Path(run_dir)
        if _is_link(runs) or _is_link(folder) or not folder.is_dir():
            return False
        real, real_runs = folder.resolve(strict=True), runs.resolve(strict=True)
        if real.parent != real_runs:
            return False
        shutil.rmtree(real, ignore_errors=True)
        return not real.exists()
    except (OSError, ValueError, RuntimeError):
        return False
