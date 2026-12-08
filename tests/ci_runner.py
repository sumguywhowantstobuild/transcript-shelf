"""Where the real Recycle Bin call may run: only on CI's hosted Windows runner, a machine thrown away after the job.

One condition, used twice by ``conftest.py``: a test marked ``windows_runner`` is skipped everywhere else, and the autouse guard
that makes any test reaching the real Recycle Bin call fail lets a marked test through only where this says yes."""


def on_ci_runner(env: dict[str, str], platform: str) -> bool:
    """True on GitHub's own Windows runner: ``GITHUB_ACTIONS`` is "true", ``RUNNER_ENVIRONMENT`` is "github-hosted" (a
    self-hosted machine, which could be somebody's own PC, is not it) and the system is Windows."""
    return (platform == "win32" and env.get("GITHUB_ACTIONS") == "true"
            and env.get("RUNNER_ENVIRONMENT") == "github-hosted")
