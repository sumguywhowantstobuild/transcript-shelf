"""Child process for the kill test: add links to the store and print each link after
its add has returned (so after the commit). The parent kills this process at any moment
and then checks that every printed link is in the reopened store.

Usage: python line_writer.py <path to line.db>
"""

import sys
from pathlib import Path

from study_transcriber.linestore import LineStore


def main(path: str) -> None:
    store = LineStore(Path(path))
    for i in range(1_000_000):
        url = f"https://x/{i}"
        store.add(url, "")
        print(url, flush=True)


if __name__ == "__main__":
    main(sys.argv[1])
