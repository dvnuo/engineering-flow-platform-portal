"""The tools the desktop app can download, and which connector each belongs to.

The programs are Windows builds that the deployment puts in one directory
(``EFP_DESKTOP_TOOLS_DIR``): ``<tool>.exe`` for a program that is one file,
``<tool>.zip`` for one that is a folder (the app unpacks it and runs
``<tool>.exe`` inside). The Portal offers the ones it finds there and says
how big each is and what its SHA-256 is, so the app can tell a finished
download from a broken one and a new build from the one it has.

An administrator can also pull the tools from their GitHub release
(app/services/desktop/pull.py). A pulled tool is offered instead of the one
of the same name in that directory, and a tool the release does not hold is
still offered from the directory.

With no tool in either place the Portal has nothing for the desktop app, and
every desktop address answers 404. An image built without
``scripts/prepare-desktop-tools.sh`` is such a Portal until a release is
pulled: it has the directory and nothing in it.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import threading
from typing import Optional

from app.config import get_settings
from app.services.desktop import store

ARCHIVE_ZIP = "zip"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    # One line for the assistant, which reads it before it picks a command.
    about: str = ""
    # Reads the connector's settings and credentials.
    config: bool = False
    # A helper another tool starts; the assistant is not offered it.
    hidden: bool = False


TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec("jira", "Jira: search, read and update issues, projects, boards and sprints.", config=True),
    ToolSpec("confluence", "Confluence: search and read pages and spaces.", config=True),
    ToolSpec("jenkins", "Jenkins: jobs, builds, build logs and deployments.", config=True),
    ToolSpec("nexus", "Nexus Repository: find components, artifacts and image versions.", config=True),
    ToolSpec("splunk", "Splunk: search service logs.", config=True),
    ToolSpec("pgsql", "PostgreSQL: inspect schemas and run queries.", config=True),
    ToolSpec("heet", "HEET: engineering metrics, applications, changes, releases and pipelines.", config=True),
    ToolSpec("aws-auth", "Sign in to the AWS accounts and set up access to their EKS clusters. Run it before aws or kubectl.", config=True),
    ToolSpec("aws", "The AWS command line, with the accounts aws-auth signed in to."),
    ToolSpec("kubectl", "Kubernetes on the EKS clusters aws-auth set up."),
    ToolSpec("adfs-assume", hidden=True),
    ToolSpec("saml2aws", hidden=True),
)
_SPECS = {spec.name: spec for spec in TOOL_SPECS}

# Connector type (app/services/connector_registry.py) -> its tools, in the
# order the assistant reads about them. The desktop app offers these
# connectors and no others.
CONNECTOR_TOOLS: dict[str, tuple[str, ...]] = {
    "jira": ("jira",),
    "confluence": ("confluence",),
    "jenkins": ("jenkins",),
    "nexus": ("nexus",),
    "heet": ("heet",),
    "splunk": ("splunk",),
    "pgsql": ("pgsql",),
    "aws": ("aws-auth", "aws", "kubectl", "adfs-assume", "saml2aws"),
}

_digest_lock = threading.Lock()
# path -> ((size, mtime in ns), sha256): a file is hashed again only when it changed.
_digests: dict[str, tuple[tuple[int, int], str]] = {}


def tools_dir() -> Optional[Path]:
    """The directory of downloads the deployment was built with, or None when it has none."""
    raw = str(get_settings().desktop_tools_dir or "").strip()
    if not raw:
        return None
    path = Path(raw)
    return path if path.is_dir() else None


def tool_dirs() -> list[Path]:
    """Where a tool is looked for, in order: the pulled release in use, then what the deployment was built with."""
    return [found for found in (store.current_dir(store.TOOLS), tools_dir()) if found is not None]


def holds_tools(base: Path) -> bool:
    """Whether a directory holds one of the tools the Portal offers."""
    try:
        present = {entry.name for entry in os.scandir(base)}
    except OSError:
        return False
    return any(f"{spec.name}{suffix}" in present for spec in TOOL_SPECS for suffix in (".exe", ".zip"))


def desktop_enabled() -> bool:
    """Whether the deployment has anything for the desktop app: one tool is enough."""
    return any(holds_tools(base) for base in tool_dirs())


def tool_spec(name: str) -> Optional[ToolSpec]:
    return _SPECS.get(name)


def tool_file(name: str) -> Optional[tuple[Path, str]]:
    """``(file, archive)`` of a tool the Portal has; None for any other name.

    Only the names in ``TOOL_SPECS`` are looked for, so no request can name
    a path.
    """
    if name not in _SPECS:
        return None
    for base in tool_dirs():
        for suffix, archive in ((".exe", ""), (".zip", ARCHIVE_ZIP)):
            candidate = base / f"{name}{suffix}"
            if candidate.is_file():
                return candidate, archive
    return None


def file_digest(path: Path) -> tuple[int, str]:
    """A file's size and SHA-256. It is read again only when it changed."""
    stat = path.stat()
    stamp = (stat.st_size, stat.st_mtime_ns)
    key = str(path)
    with _digest_lock:
        known = _digests.get(key)
        if known is not None and known[0] == stamp:
            return stat.st_size, known[1]
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    value = digest.hexdigest()
    with _digest_lock:
        _digests[key] = (stamp, value)
    return stat.st_size, value


def offered_tools() -> list[dict]:
    """Every tool the Portal has a file for, as the desktop app reads it."""
    tools: list[dict] = []
    for spec in TOOL_SPECS:
        found = tool_file(spec.name)
        if found is None:
            continue
        path, archive = found
        try:
            size, digest = file_digest(path)
        except OSError:
            continue
        tools.append(
            {
                "name": spec.name,
                "about": spec.about,
                "hidden": spec.hidden,
                "config": spec.config,
                "size": size,
                "sha256": digest,
                "archive": archive,
                "entry": "",
                "url": f"/api/desktop/tools/{spec.name}",
            }
        )
    return tools


def reset_digests() -> None:
    """Forget the hashes (tests)."""
    with _digest_lock:
        _digests.clear()
