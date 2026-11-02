"""Stands in for the hub's ``check_note.py``. The tool runs ``<hub python> <check_note.py> --root <repo> <rel>``
with the note on stdin; here ``hub_python`` is ``[python, this script]``, so the arguments arrive as the real
checker would get them. What it does comes from the environment.

FAKE_CHECKER_LOG    a file; each call appends one JSON line: its arguments and the text it was given
FAKE_CHECKER_MODE   rules (default: check the front matter with the copy of the hub's rules, exit 0 or 1)
                    | ok (exit 0, nothing printed) | problems (print FAKE_CHECKER_LINES, exit 1)
                    | usage (exit 2, a message on stderr) | silent_fail (exit 1, nothing printed)
                    | chatty (print a line, then exit 0) | hang (sleep for a minute)
FAKE_CHECKER_LINES  the problem lines for ``problems``, separated by ``|``
"""

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main(argv: list[str]) -> int:
    text = sys.stdin.buffer.read().decode("utf-8-sig")
    log = os.environ.get("FAKE_CHECKER_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"argv": argv, "text": text}) + "\n")
    mode = os.environ.get("FAKE_CHECKER_MODE", "rules")
    rel = argv[-1]
    if mode == "ok":
        return 0
    if mode == "problems":
        for line in os.environ.get("FAKE_CHECKER_LINES", "").split("|"):
            print(line)
        return 1
    if mode == "usage":
        print("usage: check_note.py ...", file=sys.stderr)
        return 2
    if mode == "silent_fail":
        return 1
    if mode == "chatty":
        print("looks fine to me")
        return 0
    if mode == "hang":
        time.sleep(60)
        return 0
    import yaml

    import transcript_rules

    head = text[4:].partition("\n---\n")[0] if text.startswith("---\n") else ""
    meta = yaml.safe_load(head)
    problems = transcript_rules.check(meta) if isinstance(meta, dict) else ["front matter is missing"]
    for problem in problems:
        print(f"{rel}: {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
