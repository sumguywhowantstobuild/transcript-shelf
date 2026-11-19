import sys

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--open-outside":
        # The helper that opens the person's own apps: no Qt and no app module are loaded for it.
        from study_transcriber import opener

        sys.exit(opener.main(sys.argv[2:]))
    from study_transcriber.app import main_window

    sys.exit(main_window(sys.argv[1:]))
