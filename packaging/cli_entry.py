"""The entry of ``transcriber.exe`` (the console program): the command, nothing else. ``TranscriberApp.exe`` starts at the
package's own ``__main__.py`` instead, which routes the window, the command words, ``--open-outside`` and the uninstaller's
``--cleanup`` (this program refuses ``--cleanup``: it is on the person's ``PATH`` and must never delete the tool's data)."""

import sys

from study_transcriber import cli

if __name__ == "__main__":
    sys.exit(cli.main(sys.argv[1:]))
