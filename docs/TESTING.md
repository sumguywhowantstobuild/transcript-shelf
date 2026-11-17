# Testing
<!-- how the project is tested and how to know it still works -->

## Running the tests

Every check in one call, from the project's own environment (set up as in `docs/SETUP.md`, with
`pip install --require-hashes -r requirements-dev.txt`):

```
.venv\Scripts\python.exe scripts\check.py
```

It runs side by side, and passes only when all three ran and passed:
- **tests:** pytest on every processor core (pytest-xdist); `--workers 4` uses fewer, `--serial` one process.
- **secrets:** a gitleaks scan of the whole git history (`winget install Gitleaks.Gitleaks`); it reads commits
  only, so a key in an uncommitted file is not seen until it is committed.
- **deps:** an OSV-Scanner audit of every pinned `requirements*.txt` (`winget install Google.OSVScanner`).

Each check's output is in `.check-logs\<name>.log`. Measured on the development laptop (16 cores, 2026-11-17): the
803 tests take about 30 s on every core against about 2 minutes in one process; under load, about 1.5 against
3.5 minutes.

The tests alone: `.venv\Scripts\python.exe -m pytest -q -n auto`.

## What they cover
<!-- which parts are tested, how, and what is knowingly not covered -->

## Live check
<!-- the manual check against the real system before a release or hand-over: steps and expected results -->

## Accuracy test set
<!-- for AI features only: the sample inputs with correct answers, the score required, and how to re-run it; delete if there are no AI features -->
