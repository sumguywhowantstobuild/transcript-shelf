"""A stand-in for a first copy of the tool, in its own process: holds the tool lock in the given working folder and
listens on the instance pipe. Prints ``ready`` once it listens, then one ``show`` for each time it was asked to show
itself. Runs until the parent test ends it.

Usage: python fake_first_copy.py <working folder> <server name>
"""

import sys
from pathlib import Path

from PySide6.QtCore import QCoreApplication

from study_transcriber.instance import InstanceServer
from study_transcriber.lock import acquire

if __name__ == "__main__":
    app = QCoreApplication([])
    lock = acquire(Path(sys.argv[1]))
    if lock is None:
        print("refused", flush=True)
        raise SystemExit(2)
    server = InstanceServer(sys.argv[2], lambda: print("show", flush=True))
    if not server.listen():
        print("cannot listen", flush=True)
        raise SystemExit(2)
    print("ready", flush=True)
    app.exec()
