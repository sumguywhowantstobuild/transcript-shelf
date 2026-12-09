import sys

if __name__ == "__main__":
    from transcript_shelf import proc

    proc.harden_environment()  # first of all: no program is looked for in the current folder from here on, by us or a child
    if len(sys.argv) > 1 and sys.argv[1] == "--cleanup":
        # The uninstaller's own call (``TranscriptShelf.exe --cleanup``, run in view by installer.iss): handled before any window
        # is made or Qt loaded. It is here and not in the command because this program has no console to hide, and the
        # ``tshelf`` command no longer reaches it. Typing ``TranscriptShelf --cleanup`` (or ``python -m transcript_shelf
        # --cleanup`` from source) still runs it without a question: not documented, parked by the stop rule (end-of-plan
        # review, 2026-12-02). The clean-up shows its own message boxes (uninstall.py).
        from transcript_shelf import uninstall

        sys.exit(uninstall.main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "--open-outside":
        # The helper that opens the person's own apps: no Qt and no app module are loaded for it.
        from transcript_shelf import opener

        sys.exit(opener.main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] in ("add", "run", "check", "-h", "--help"):
        # The command (Task 17): no window, no application and no Qt widget is loaded for it. A help flag first is the
        # command's own help (it used to open the window).
        from transcript_shelf import cli

        sys.exit(cli.main(sys.argv[1:]))
    from transcript_shelf.app import main_window

    sys.exit(main_window(sys.argv[1:]))
