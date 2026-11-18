"""Child process for the engine setup's containment test: runs the by-hand entry (``engine_setup.main``) with the setup
itself replaced by a stand-in that starts one slow child program, prints "child <pid>" and then waits. The parent test
kills this process; the job object ``main`` put it in must take the child with it.

Usage: python run_setup_main.py        (STUDY_TRANSCRIBER_HOME points at a temporary folder)
"""

import subprocess
import sys
import time

from study_transcriber import engine_setup


def stand_in(home, engine, report, reserve, **kwargs):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    print("child", child.pid, flush=True)
    time.sleep(60)
    return engine_setup.SetupResult(True, "never reached")


if __name__ == "__main__":
    engine_setup.setup_engine = stand_in
    sys.exit(engine_setup.main())
