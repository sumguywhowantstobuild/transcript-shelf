import sys

if __name__ == "__main__":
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
