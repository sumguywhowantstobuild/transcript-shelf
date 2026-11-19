"""The second copy's side, in its own process: ``ask_first_to_show`` with a Qt application but no event loop, as the
tool has when it asks. Prints ``True`` or ``False`` and the seconds it took.

Usage: python ask_show.py <server name> <timeout seconds>
"""

import sys
import time

from PySide6.QtCore import QCoreApplication

from study_transcriber.instance import ask_first_to_show

if __name__ == "__main__":
    app = QCoreApplication([])
    started = time.monotonic()
    answer = ask_first_to_show(sys.argv[1], float(sys.argv[2]))
    print(answer, round(time.monotonic() - started, 2), flush=True)
