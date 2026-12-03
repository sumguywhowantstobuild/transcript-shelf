"""The CI gate's decision: passes only when every other job of the workflow passed.

The workflow's ``gate`` job (the one check a branch rule requires) runs this on a plain runner, so it uses nothing outside
Python's own library. It reads, from the environment:

    NEEDS    ``toJSON(needs)``: each job the gate waits for, as {"result": "success", ...}
    EVENT    ``github.event_name``
    IS_TAG   ``startsWith(github.ref, 'refs/tags/')``, "true" or "false"
    BASE_REF ``github.base_ref``: the branch a pull request is into (empty for any other event)

and the workflow file's own list of jobs. Exit 0 when it passes, 1 with each reason printed when it does not. It passes only
when the needs are not empty, every other job of the workflow is among them, and every one of them is a ``success``, except
the installer job, which may be ``skipped`` where its ``if:`` skips it on purpose: on an ordinary push to a branch, and on a
pull request into a branch other than ``main``; never on a pull request into ``main``, a tag or a start by hand.
Anything it cannot read fails.
"""

import json
import os
import re
import sys
from pathlib import Path

GATE = "gate"  # the gate's own job, which is not among its needs
INSTALLER = "installer"  # the one job the workflow skips on purpose, and only on an ordinary push to a branch
WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "ci.yml"

_JOB = re.compile(r"^  ([A-Za-z_][A-Za-z0-9_-]*):[ \t]*(?:#.*)?$")
_TOP_LEVEL_KEY = re.compile(r"^[^\s#]")


def workflow_jobs(text: str) -> list[str]:
    """The job ids under the workflow's ``jobs:`` key, in order (an empty list when there are none to find)."""
    jobs: list[str] = []
    inside = False
    for line in text.splitlines():
        if not inside:
            inside = re.fullmatch(r"jobs:[ \t]*(?:#.*)?", line) is not None
        elif _TOP_LEVEL_KEY.match(line):
            break  # the next top-level key ends the jobs
        elif found := _JOB.match(line):
            jobs.append(found.group(1))
    return jobs


def problems(needs_text: str, event: str, is_tag: str, workflow_text: str, base_ref: str = "") -> list[str]:
    """Everything that stops the gate passing (an empty list means it passes). An unknown base branch is not "not main"."""
    try:
        needs = json.loads(needs_text)
    except (ValueError, TypeError):
        return ["the needs are not JSON, so no job's result could be read"]
    if not isinstance(needs, dict) or not needs:
        return ["no job's result was given: an empty list of needs is not a pass"]
    wrong: list[str] = []
    jobs = workflow_jobs(workflow_text)
    if not jobs:
        wrong.append("the workflow's list of jobs could not be read")
    # Where the workflow's own `if:` skips the installer on purpose (it builds for pull requests into main, tags and starts by hand).
    skip_is_expected = is_tag == "false" and (event == "push" or (event == "pull_request" and base_ref not in ("", "main")))
    for name in jobs:
        if name != GATE and name not in needs:
            wrong.append(f"{name}: the job is not in the gate's needs, so its result was never checked")
    for name, entry in needs.items():
        result = entry.get("result") if isinstance(entry, dict) else None
        if not isinstance(result, str):
            wrong.append(f"{name}: no result was given")
        elif result == "success":
            continue
        elif name == INSTALLER and result == "skipped" and skip_is_expected:
            continue
        elif name == INSTALLER and result == "skipped":
            wrong.append(f"{name}: skipped, which is allowed only on an ordinary push to a branch or a pull request into another "
                         f"branch than main (this is event {event or 'unknown'}, tag {is_tag or 'unknown'}, "
                         f"base {base_ref or 'none'})")
        else:
            wrong.append(f"{name}: {result}")
    return wrong


def main(environ: dict[str, str] | None = None, workflow: Path = WORKFLOW) -> int:
    environ = os.environ if environ is None else environ
    try:
        workflow_text = workflow.read_text(encoding="utf-8")
    except OSError:
        workflow_text = ""
    found = problems(environ.get("NEEDS", ""), environ.get("EVENT", ""), environ.get("IS_TAG", ""), workflow_text,
                     environ.get("BASE_REF", ""))
    if found:
        print("CI gate: failed")
        for line in found:
            print(f"  {line}")
        return 1
    print("CI gate: every job passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
