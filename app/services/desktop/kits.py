"""What an assistant type gives a desktop app: its instructions and its skills, as one archive.

An assistant type names a branch of the agent settings repository and a
branch of the skills repository (app/models/assistant_type.py). A hosted
assistant gets both by a clone when its pod starts
(app/services/k8s_service.py). A desktop app cannot read those repositories,
so the Portal reads them with its own service account, the way it reads the
repositories of apps (app/services/apps/source.py), and hands the app one
zip:

    AGENTS.md
    instructions/...
    skills/...          the skills repository as it is

The files are passed on unchanged. Making a skill fit the program that runs
it is the business of whoever runs it, here as for the hosted runtimes.

An archive is named by the two commits it was made from and by what the
Portal takes of them, so the same name is always the same content: the app
keeps what it has and asks again with the name (``If-None-Match``), and an
archive is built once and kept in the temporary folder of the pod that built
it.

Making a kit asks GitHub and can take a while. The caller holds no database
connection meanwhile (app/api/desktop.py), only a few kits are made at a
time, and a kit that could not be made is not tried again for half a minute:
the desktop apps of a whole team asking at once must not take the Portal's
workers from everything else it does.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import logging
import os
from pathlib import Path, PurePosixPath
import tarfile
import tempfile
import threading
import time
from typing import Any, Optional
import zipfile

from app.config import get_settings
from app.i18n import N_
from app.services.apps.errors import AppError
from app.services.apps.source import source_for

logger = logging.getLogger(__name__)

AGENTS_FILE = "AGENTS.md"
INSTRUCTIONS_DIR = "instructions"
SKILLS_DIR = "skills"

# Raise it whenever a kit made from the same two commits would come out
# different (which files are kept, how they are named): apps then fetch anew.
FORMAT = "1"

# One repository's download, and what a whole kit may hold once unpacked.
MAX_SOURCE_BYTES = 64 * 1024 * 1024
MAX_SOURCE_ENTRIES = 50_000  # in one download, kept or not
MAX_KIT_BYTES = 128 * 1024 * 1024
MAX_KIT_FILES = 5000
# How long a branch is taken to still be at the commit GitHub last named.
COMMIT_SECONDS = 60.0
# How long a kit that could not be made is not tried again.
FAILURE_SECONDS = 30.0
KEPT_ARCHIVES = 12
# How many requests may be asking GitHub or waiting for a kit at once.
BUILDERS = 8

NOT_SET_UP = N_("This Portal names no repository for assistant settings or for skills.")
TOO_LARGE = N_("The instructions and skills of this assistant type are too large to send to a desktop app.")
# Why is in the Portal's log: the member's app is not told which repository, branch or account it was.
UNREADABLE = N_("The instructions and skills of this assistant type could not be read.")
BUSY = N_("The Portal is busy preparing instructions and skills. Try again in a moment.")

_lock = threading.Lock()
_commits: dict[tuple[str, str], tuple[str, float]] = {}
_failures: dict[str, tuple[str, float]] = {}
_builds: dict[str, threading.Lock] = {}
_slots = threading.BoundedSemaphore(BUILDERS)


class KitUnavailable(Exception):
    """Why an assistant type's kit cannot be handed out right now, in words for the member."""


@dataclass(frozen=True)
class Part:
    """One of the two repositories a kit is made from."""

    kind: str  # "agents" or "skills"
    repo_url: str
    branch: str
    subdir: str


def _subdir(value: Any) -> str:
    parts = [part for part in str(value or "").replace("\\", "/").strip("/").split("/") if part and part != "."]
    if ".." in parts:
        # As for a hosted assistant, whose clone refuses such a folder: not the whole repository instead.
        logger.warning("desktop: the folder %r set for a repository leaves the repository", value)
        raise KitUnavailable(UNREADABLE)
    return "/".join(parts)


def parts_of(assistant_type: Any) -> tuple[Part, Part]:
    """Where a type's instructions and skills are: the Portal's repositories, at the type's branches."""
    settings = get_settings()
    agents = Part(
        "agents",
        str(settings.default_agent_settings_repo_url or "").strip(),
        str(getattr(assistant_type, "agent_settings_branch", None) or settings.default_agent_settings_branch or "master").strip(),
        _subdir(settings.default_agent_settings_repo_subdir),
    )
    skills = Part(
        "skills",
        str(settings.default_skill_repo_url or "").strip(),
        str(getattr(assistant_type, "skill_branch", None) or settings.default_skill_branch or "master").strip(),
        _subdir(settings.default_skill_repo_subdir),
    )
    return agents, skills


def cache_dir() -> Path:
    return Path(tempfile.gettempdir()) / "efp-desktop-kits"


def forget() -> None:
    """Drop what is remembered about branches and failures (tests, and a repository setting changed on a running Portal)."""
    with _lock:
        _commits.clear()
        _failures.clear()


def _digest(*values: str) -> str:
    return hashlib.sha256("\x00".join(values).encode("utf-8", "replace")).hexdigest()


def _name(shas: tuple[str, str], agents: Part, skills: Part) -> str:
    """What an archive is called: the two commits, and a mark of what the Portal takes of them."""
    taken = _digest(FORMAT, agents.repo_url, agents.subdir, skills.repo_url, skills.subdir)
    return f"{shas[0][:12]}-{shas[1][:12]}-{taken[:8]}"


def _known(part: Part, now: float) -> Optional[str]:
    """The commit a branch was at when GitHub was last asked, while that is still taken to hold. Call with _lock held."""
    known = _commits.get((part.repo_url, part.branch))
    return known[0] if known is not None and now - known[1] < COMMIT_SECONDS else None


def _commit(source: Any, part: Part) -> str:
    key = (part.repo_url, part.branch)
    now = time.monotonic()
    with _lock:
        known = _known(part, now)
        if known is not None:
            return known
    sha = source.resolve_ref(source.parse(part.repo_url), part.branch).sha
    with _lock:
        _commits[key] = (sha, now)
    return sha


_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{n}" for n in range(1, 10)), *(f"LPT{n}" for n in range(1, 10))}


def _portable(name: str) -> bool:
    """Whether a file's name can be written on every system the app runs on, Windows included."""
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    for part in name.split("/"):
        if not part:
            continue
        if any(char in '<>:"|?*\\' or ord(char) < 32 for char in part):
            return False
        if part[-1] in ". " or part.split(".")[0].upper() in _RESERVED:
            return False
    return True


def _kept(kind: str, inner: PurePosixPath) -> Optional[str]:
    """Where a repository's file goes in the kit, or None for one that is left out."""
    names = inner.parts
    if not names or any(name in {"", ".", ".."} for name in names):
        return None
    if kind == "agents":
        if names == (AGENTS_FILE,):
            return AGENTS_FILE
        return "/".join(names) if names[0] == INSTRUCTIONS_DIR and len(names) > 1 else None
    # The skills repository whole, without what belongs to the repository itself (.git*, .github).
    if names[0].startswith("."):
        return None
    return "/".join((SKILLS_DIR, *names))


def _add(source: Any, part: Part, sha: str, out: zipfile.ZipFile, budget: dict[str, int]) -> None:
    """Copy what the kit takes of one repository at a commit into the archive."""
    under = PurePosixPath(part.subdir).parts if part.subdir else ()
    with tempfile.TemporaryFile() as download:
        source.download_tarball(source.parse(part.repo_url), sha, download, max_bytes=MAX_SOURCE_BYTES)
        download.seek(0)
        with tarfile.open(fileobj=download, mode="r:gz") as tar:
            entries = 0
            for member in tar:
                entries += 1
                if entries > MAX_SOURCE_ENTRIES:
                    raise KitUnavailable(TOO_LARGE)
                # Regular files only: a link in a repository must not become one on a member's computer.
                # And only names every system can write: one that Windows cannot is left out, not sent to fail there.
                if not member.isfile() or not _portable(member.name):
                    continue
                names = PurePosixPath(member.name).parts[1:]  # without GitHub's "<owner>-<repo>-<sha>/"
                if names[: len(under)] != under:
                    continue
                name = _kept(part.kind, PurePosixPath(*names[len(under) :]))
                if name is None:
                    continue
                budget["files"] += 1
                budget["bytes"] += int(member.size)
                if budget["files"] > MAX_KIT_FILES or budget["bytes"] > MAX_KIT_BYTES:
                    raise KitUnavailable(TOO_LARGE)
                data = tar.extractfile(member)
                if data is None:
                    continue
                entry = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
                entry.compress_type = zipfile.ZIP_DEFLATED
                with out.open(entry, "w") as target:
                    while chunk := data.read(256 * 1024):
                        target.write(chunk)


def _used(path: Path) -> None:
    """Mark an archive as just handed out: the ones not asked for longest are the ones dropped."""
    try:
        os.utime(path, None)
    except OSError:
        pass


def _prune(folder: Path, keep: Path) -> None:
    try:
        old = sorted((path for path in folder.glob("*.zip") if path != keep), key=lambda path: path.stat().st_mtime, reverse=True)
    except OSError:
        return
    for path in old[KEPT_ARCHIVES - 1 :]:
        try:
            path.unlink()
        except OSError:
            pass
    # What a build that was cut off (a pod that was stopped) left half-written.
    for path in folder.glob("*.part"):
        try:
            if time.time() - path.stat().st_mtime > 3600:
                path.unlink()
        except OSError:
            pass


def _make(agents: Part, skills: Part, source: Any, folder: Path) -> tuple[str, Path]:
    shas = (_commit(source, agents), _commit(source, skills))
    name = _name(shas, agents, skills)
    path = folder / f"{name}.zip"
    with _lock:
        building = _builds.setdefault(name, threading.Lock())
    try:
        with building:
            if path.is_file():
                _used(path)
                return name, path
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            handle, partial = tempfile.mkstemp(dir=folder, suffix=".part")
            try:
                budget = {"files": 0, "bytes": 0}
                with os.fdopen(handle, "wb") as raw, zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as out:
                    _add(source, agents, shas[0], out, budget)
                    _add(source, skills, shas[1], out, budget)
                os.replace(partial, path)
            finally:
                if os.path.exists(partial):
                    os.unlink(partial)
            _prune(folder, path)
            logger.info("desktop: built kit %s (%s files)", name, budget["files"])
            return name, path
    finally:
        with _lock:
            _builds.pop(name, None)


def archive(agents: Part, skills: Part, source: Any) -> tuple[str, Path]:
    """The kit made of two repositories as they are now: ``(name, zip file)``. KitUnavailable says why there is none.

    The caller reads ``parts_of`` and ``source_for`` first and lets go of the
    database before it calls this, which may wait for GitHub.
    """
    if not agents.repo_url or not skills.repo_url:
        raise KitUnavailable(NOT_SET_UP)
    asked = _digest(FORMAT, agents.repo_url, agents.branch, agents.subdir, skills.repo_url, skills.branch, skills.subdir)
    folder = cache_dir()
    now = time.monotonic()
    with _lock:
        failed = _failures.get(asked)
        if failed is not None and now - failed[1] < FAILURE_SECONDS:
            raise KitUnavailable(failed[0])
        known = (_known(agents, now), _known(skills, now))
    if known[0] is not None and known[1] is not None:
        # The usual request: the branches were looked at within the minute and the kit is there.
        name = _name((known[0], known[1]), agents, skills)
        path = folder / f"{name}.zip"
        if path.is_file():
            _used(path)
            return name, path
    if not _slots.acquire(blocking=False):
        raise KitUnavailable(BUSY)
    try:
        return _make(agents, skills, source, folder)
    except KitUnavailable as exc:
        problem = str(exc)
    except AppError as exc:
        # The repository's own error says which repository, branch or account it was: that is for the log.
        logger.warning("desktop: a kit could not be built: %s", exc.message)
        problem = UNREADABLE
    except Exception as exc:  # a download cut short, an archive that is none, a full disk: no kit, and not an error page
        logger.warning("desktop: a kit could not be built: %s: %s", exc.__class__.__name__, exc)
        problem = UNREADABLE
    finally:
        _slots.release()
    with _lock:
        _failures[asked] = (problem, time.monotonic())
    raise KitUnavailable(problem)
