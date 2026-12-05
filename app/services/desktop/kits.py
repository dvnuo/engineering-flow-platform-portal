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

An archive is named by the two commits it was made from, so the same name is
always the same content: the app keeps what it has and asks again with the
name (``If-None-Match``), and an archive is built once and kept in the
temporary folder of the pod that built it.
"""

from __future__ import annotations

from dataclasses import dataclass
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

# One repository's download, and what a whole kit may hold once unpacked.
MAX_SOURCE_BYTES = 64 * 1024 * 1024
MAX_KIT_BYTES = 128 * 1024 * 1024
MAX_KIT_FILES = 5000
# How long a branch is taken to still be at the commit GitHub last named.
COMMIT_SECONDS = 60.0
KEPT_ARCHIVES = 12

NOT_SET_UP = N_("This Portal names no repository for assistant settings or for skills.")
TOO_LARGE = N_("The instructions and skills of this assistant type are too large to send to a desktop app.")

_lock = threading.Lock()
_commits: dict[tuple[str, str], tuple[str, float]] = {}
_builds: dict[str, threading.Lock] = {}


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
    return "" if ".." in parts else "/".join(parts)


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
    """Drop what is remembered about branches (tests, and a repository setting changed on a running Portal)."""
    with _lock:
        _commits.clear()


def _commit(source: Any, part: Part) -> str:
    key = (part.repo_url, part.branch)
    now = time.monotonic()
    with _lock:
        known = _commits.get(key)
        if known is not None and now - known[1] < COMMIT_SECONDS:
            return known[0]
    sha = source.resolve_ref(source.parse(part.repo_url), part.branch).sha
    with _lock:
        _commits[key] = (sha, now)
    return sha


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
            for member in tar:
                # Regular files only: a link in a repository must not become one on a member's computer.
                if not member.isfile() or "\\" in member.name or "\x00" in member.name:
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


def archive(db: Any, assistant_type: Any, *, source: Any = None) -> tuple[str, Path]:
    """The kit of an assistant type as it is now: ``(name, zip file)``. KitUnavailable says why there is none."""
    agents, skills = parts_of(assistant_type)
    if not agents.repo_url or not skills.repo_url:
        raise KitUnavailable(NOT_SET_UP)
    source = source if source is not None else source_for(db)
    try:
        shas = (_commit(source, agents), _commit(source, skills))
        name = f"{shas[0][:12]}-{shas[1][:12]}"
        folder = cache_dir()
        path = folder / f"{name}.zip"
        with _lock:
            building = _builds.setdefault(name, threading.Lock())
        with building:
            if path.is_file():
                return name, path
            folder.mkdir(parents=True, exist_ok=True)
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
    except AppError as exc:
        # The repository's own errors already say what to do (which account to add, which branch is missing).
        raise KitUnavailable(exc.message) from exc
    except (tarfile.TarError, zipfile.BadZipFile, OSError) as exc:
        logger.warning("desktop: a kit could not be built: %s", exc.__class__.__name__)
        raise KitUnavailable(N_("The instructions and skills of this assistant type could not be read.")) from exc
