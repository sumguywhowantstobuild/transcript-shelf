import sys

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--cleanup":
        # The uninstaller's own call (``TranscriberApp.exe --cleanup``, run in view by installer.iss): handled before any window
        # is made or Qt loaded. It is here and not in the command because this program has no console to hide, and the
        # ``transcriber`` command no longer reaches it. Typing ``TranscriberApp --cleanup`` (or ``python -m study_transcriber
        # --cleanup`` from source) still runs it without a question: not documented, parked by the stop rule (end-of-plan
        # review, 2026-12-02). The clean-up shows its own message boxes (uninstall.py).
        from study_transcriber import uninstall

        sys.exit(uninstall.main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "--open-outside":
        # The helper that opens the person's own apps: no Qt and no app module are loaded for it.
        from study_transcriber import opener

        sys.exit(opener.main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] in ("add", "run", "check", "-h", "--help"):
        # The command (Task 17): no window, no application and no Qt widget is loaded for it. A help flag first is the
        # command's own help (it used to open the window).
        from study_transcriber import cli

        sys.exit(cli.main(sys.argv[1:]))
    from study_transcriber.app import main_window

    sys.exit(main_window(sys.argv[1:]))
