"""The command in its own process, as a session or an automation runs it, with the pipe name replaced (a test must never
reach the person's own window) and a word on what it loaded.

Usage: python run_cli.py <pipe name> <command words...>
The command's own output goes where it always goes; the last line on stderr is ``LOADED <Qt widgets> <window> <app>``, each
``True`` when that module was imported by the time the command ended.
"""

import sys

from transcript_shelf import cli

if __name__ == "__main__":
    name = sys.argv[1]
    cli._window_name = lambda: name
    code = cli.main(sys.argv[2:])
    loaded = [module in sys.modules for module in ("PySide6.QtWidgets", "transcript_shelf.window", "transcript_shelf.app")]
    print("LOADED", *loaded, file=sys.stderr, flush=True)
    sys.exit(code)
