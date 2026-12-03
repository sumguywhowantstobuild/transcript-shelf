"""Child process for the lock tests: take the tool lock, print "locked", then hold it
until the parent kills this process.

Usage: python hold_lock.py <home folder>
"""

import sys
import time
from pathlib import Path

from transcript_shelf.lock import acquire


def main(home: str) -> None:
    lock = acquire(Path(home))
    print("locked" if lock else "refused", flush=True)
    while True:
        time.sleep(60)


if __name__ == "__main__":
    main(sys.argv[1])
