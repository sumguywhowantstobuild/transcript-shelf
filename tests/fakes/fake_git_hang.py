"""Stands in for a ``git push`` that never answers: it starts a child that also sleeps (as git starts
git-remote-https) and waits. The pids of both go to the file named by FAKE_GIT_PIDS, so a test can check that
both are gone after the tool's time limit."""

import os
import subprocess
import sys
import time
from pathlib import Path

child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
Path(os.environ["FAKE_GIT_PIDS"]).write_text(f"{os.getpid()} {child.pid}", encoding="utf-8")
time.sleep(60)
