"""Finds the last published release and verifies it, so the installer build can upgrade from it and step back to it.

    python scripts/previous_release.py        every input comes from an environment variable, never from the command line

The installer build (.github/workflows/build-installer.yml) installs, upgrades and uninstalls the installer it just made. That
proves the new code can replace itself, not that it can replace what people actually have. This script finds the release
people have, and the build then installs that file on the clean runner, upgrades it to the new installer, and steps back.

  * the newest published release is the one with the highest version among the repository's releases whose tag is a plain
    ``vX.Y.Z`` (``release_guard.parse_tag``), compared as numbers; a draft is never one, a pre-release is, and a withdrawn
    release (a line of its notes starting with "withdrawn", the project's mark) is never one;
  * its installer is downloaded once and checked the way the site's build checks the release it shows
    (``site_build.fetch_release``): exactly the installer and its ``.sha256``, GitHub's own digest for the installer (required
    here: nothing else pins the expected value), the sidecar and the downloaded bytes all equal, the tag read from GitHub and
    peeled to its commit, and ``gh attestation verify`` for both statements, signed by this repository's ``release.yml`` on
    ``main``. Any refusal stops the job: a published installer that fails a check is never installed;
  * what it is upgraded to depends on the candidate (the installer the build just made): a higher version is upgraded to
    itself, the exact bytes that ship; the same version (the code before its version is raised) is upgraded to the next-version
    build the build also made, so the upgrade over the real release is still proved; a lower version is refused.

Inputs (environment): GITHUB_TOKEN and GITHUB_REPOSITORY, CANDIDATE (the installer's path), NEXT_DIR (the next-version build's
folder), WORK_DIR (where the download is kept), GITHUB_OUTPUT (the step's output file) and REQUIRE_PREVIOUS (the text ``true``
makes "no published release" and "the candidate is not higher" refusals: the release sets it; anything else leaves it off, and a
repository without a published release, a fork or a new one, is then a plain line and ``found=false``).

Outputs, written once and only when every check passed: ``found``, ``installer``, ``version``, ``upgrade`` and ``upgrade-to``.

Exit status: 0 done (or nothing to upgrade from, and not required), 1 refused (the reason on stderr), 2 not understood. It uses
only Python's own library, ``release_guard.py`` and ``site_build.py``.
"""

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # release_guard.py and site_build.py are this folder's other scripts

import release_guard as guard  # noqa: E402
import site_build  # noqa: E402
from release_guard import Refused  # noqa: E402

_DIGEST = re.compile(r"sha256:([0-9a-f]{64})", re.ASCII)
_SETUP_NAME = re.compile(r"TranscriptShelf-Setup-(.+)\.exe", re.ASCII)


def version_key(version: str) -> tuple[int, ...]:
    """A version as numbers, so 0.2.10 is higher than 0.2.9 (compared as text it would be lower)."""
    return tuple(int(part) for part in version.split("."))


def is_withdrawn(release: dict) -> bool:
    """The project withdraws a release by keeping it as a pre-release with a withdrawn line in its notes (docs/UPKEEP.md "Going
    back", which sends a person back to a release that is not withdrawn). The line is one of the notes' own lines that starts
    with the word, after any quote or emphasis marks; a mention in the middle of a sentence is not one."""
    body = release.get("body")
    return isinstance(body, str) and re.search(r"^(?:[^\w\n]|_)*withdrawn(?![A-Za-z])", body, re.IGNORECASE | re.MULTILINE) is not None


def pick_previous(releases: list) -> dict | None:
    """The newest published release: the highest version among the releases that are published (``draft`` is plainly false;
    a pre-release counts), are not withdrawn, and whose tag is a plain ``vX.Y.Z``. A withdrawn release is never the one to
    upgrade from or step back to: it was withdrawn because it misbehaves. None when there is no such release."""
    best = None
    for release in releases:
        if not isinstance(release, dict) or release.get("draft") is not False or is_withdrawn(release):
            continue
        try:
            version = guard.parse_tag(release.get("tag_name"))
        except Refused:
            continue
        if best is None or version_key(version) > best[0]:
            best = (version_key(version), release)
    return best[1] if best else None


def _setup_version(path: Path, what: str) -> str:
    """The version in an installer's file name ``TranscriptShelf-Setup-<version>.exe``; Refused for any other name."""
    found = _SETUP_NAME.fullmatch(path.name)
    try:
        if found is None:
            raise Refused("no match")
        return guard.parse_tag(f"v{found[1]}")
    except Refused:
        raise Refused(f"{what} must be an installer named TranscriptShelf-Setup-<version>.exe (got {path.name[:80]!r})") from None


def _candidate(env: dict) -> tuple[Path, str]:
    path = Path(_need(env, "CANDIDATE"))
    version = _setup_version(path, "the candidate")
    if not path.is_file():
        raise Refused(f"the candidate installer {path.name} is not a file")
    return path, version


def _next_build(folder: Path, candidate_version: str) -> Path:
    """The one next-version installer the build made, which must be a higher version than the candidate."""
    found = sorted(path for path in folder.glob("TranscriptShelf-Setup-*.exe") if path.is_file()) if folder.is_dir() else []
    if len(found) != 1:
        raise Refused(f"expected exactly one next-version installer in {folder}, found {len(found)}")
    if version_key(_setup_version(found[0], "the next-version build")) <= version_key(candidate_version):
        raise Refused(f"the next-version build {found[0].name} is not higher than the candidate {candidate_version}")
    return found[0]


def _github_digest(release: dict, name: str) -> str:
    """GitHub's own sha256 digest for the installer asset, which is the value the download is held to."""
    assets = release.get("assets")
    listed = [a for a in assets if isinstance(a, dict) and a.get("name") == name] if isinstance(assets, list) else []
    found = _DIGEST.fullmatch(listed[0].get("digest")) if len(listed) == 1 and isinstance(listed[0].get("digest"), str) else None
    if found is None:
        raise Refused(f"GitHub gives no sha256 digest for {name}, so the download cannot be checked against one")
    return found[1]


def _need(env: dict, name: str) -> str:
    value = env.get(name)
    if not isinstance(value, str) or value == "":
        raise Refused(f"{name} is not set")
    return value


def find_and_verify(env: dict, transport=None, run_gh=None) -> dict:
    """Finds, downloads and verifies the last published release for the candidate. Returns ``{"found": False}`` when there is
    none and one is not required, else the values to write: ``found``, ``installer``, ``version``, ``upgrade``, ``upgrade-to``."""
    repository = guard.check_repository(env.get("GITHUB_REPOSITORY"))
    require = env.get("REQUIRE_PREVIOUS") == "true"
    _need(env, "WORK_DIR"), _need(env, "GITHUB_OUTPUT")  # named before anything is fetched, not after
    candidate, candidate_version = _candidate(env)
    api = guard.Api(env.get("GITHUB_TOKEN"), repository, transport=transport)
    previous = pick_previous(api.list("releases"))
    if previous is None:
        if require:
            raise Refused("no published release was found to upgrade from, and this run needs one")
        return {"found": False, "message": "no published release was found: nothing was installed from a release and no upgrade "
                                           "from one was tested (a fork or a new repository has none)"}
    tag = previous["tag_name"]
    version = guard.parse_tag(tag)
    # The candidate against the published release, before anything is downloaded.
    if version_key(candidate_version) < version_key(version):
        raise Refused(f"the candidate {candidate_version} is lower than the published release {version}: this build would "
                      f"take people back")
    if version_key(candidate_version) == version_key(version):
        if require:
            raise Refused(f"the candidate {candidate_version} is not higher than the published release {version}: a release "
                          f"must be a higher version than the last one")
        upgrade, upgrade_to = _next_build(Path(_need(env, "NEXT_DIR")), candidate_version), "the next build"
    else:
        upgrade, upgrade_to = candidate, "the candidate"
    expected = _github_digest(previous, guard.installer_name(version))
    checked = site_build.fetch_release(api, tag, expected, run_gh, Path(_need(env, "WORK_DIR")), repository=repository)
    installer = Path(env["WORK_DIR"]) / checked["name"]
    if not installer.is_file():
        raise Refused("the verified installer is not where the download was kept")
    message = (f"the published release {tag} is verified: GitHub's digest, the sidecar and the download agree "
               f"(SHA-256 {checked['sha256']}), the tag names {checked['source']}, and both attestations are signed by "
               f"{repository}'s release.yml on main. It is upgraded to {upgrade_to}: {upgrade.name}")
    return {"found": True, "installer": str(installer), "version": version, "upgrade": str(upgrade), "upgrade-to": upgrade_to,
            "message": message}


def main(argv: list[str] | None = None, env: dict | None = None, transport=None, run_gh=None) -> int:
    """Runs the step; returns the exit status. ``transport`` and ``run_gh`` are for tests."""
    argv = sys.argv[1:] if argv is None else argv
    env = dict(os.environ) if env is None else env
    if argv:
        print("previous-release: takes no arguments; every input is an environment variable", file=sys.stderr)
        return 2
    try:
        result = find_and_verify(env, transport=transport, run_gh=run_gh)
        values = {"found": "true" if result["found"] else "false"}
        if result["found"]:
            values.update({name: result[name] for name in ("installer", "version", "upgrade", "upgrade-to")})
        # Written last and once: a refusal above leaves no output behind.
        guard.write_outputs(_need(env, "GITHUB_OUTPUT"), values)
    except Exception as error:  # a refusal, or anything unexpected: both stop the job, with the reason
        message = str(error) if isinstance(error, Refused) else f"{type(error).__name__}: {error}"
        token = env.get("GITHUB_TOKEN")
        if token:
            message = message.replace(token, "***")
        print(f"previous-release: {message}", file=sys.stderr)
        return 1
    print(result["message"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
