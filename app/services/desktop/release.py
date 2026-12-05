"""The desktop app's own releases: the build its members update to.

The deployment puts the app next to the tools (``EFP_DESKTOP_TOOLS_DIR``):
``efp-desktop.exe``, and ``efp-desktop.release.json``, the statement its build
made about it: the version, the program's size and SHA-256, and a signature
over the version and the hash. The Portal hands both on and holds no key. The
app checks the signature against the key it was built with, so a Portal whose
files were changed cannot make an app install anything.

Those two are the Windows app. A Mac's is a zip of the app,
``efp-desktop-darwin-arm64.zip``, with ``efp-desktop-darwin-arm64.release.json``,
in the folder ``darwin-arm64`` (app/services/desktop/platforms.py). Its
statement also names the platform, which is signed with the rest.

A statement that does not describe the file beside it, or is for another
platform, is not offered.

An administrator can also pull the two from the app's GitHub release
(app/services/desktop/pull.py); a pulled build is offered instead of the one
in that directory.

``EFP_DESKTOP_MINIMUM_VERSION`` is the oldest app this Portal still answers.
The app says which it is in ``User-Agent: EFP-Desktop/<version>``; one that is
older, or does not say, is told to update (426) on every call that needs a
sign-in.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Optional

from app.config import get_settings
from app.services.desktop import catalogue, platforms, store

# The Windows app's two files.
APP_FILE = platforms.app_file(platforms.WINDOWS)
RELEASE_FILE = platforms.statement_file(platforms.WINDOWS)
RELEASE_MAX_BYTES = 16 * 1024

_VERSION = re.compile(r"^\d{1,6}(?:\.\d{1,6}){1,3}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_AGENT = re.compile(r"\bEFP-Desktop/(\d{1,6}(?:\.\d{1,6}){1,3})(?![\d.])")


@dataclass(frozen=True)
class Release:
    version: str
    size: int
    sha256: str
    signature: str
    path: Path
    platform: str = platforms.DEFAULT


def version_key(text: object) -> Optional[tuple[int, ...]]:
    """A version as something to compare: ``0.5`` and ``0.5.0`` are the same. None when it is not a version."""
    value = text.strip() if isinstance(text, str) else ""
    if not _VERSION.match(value):
        return None
    parts = [int(part) for part in value.split(".")]
    return tuple(parts + [0] * (4 - len(parts)))


def current(platform: str = platforms.DEFAULT) -> Optional[Release]:
    """The build on offer for a platform, or None when the deployment has none that is whole.

    The pulled release in use, else the one the deployment was built with.
    """
    for base in (store.current_dir(store.APP), catalogue.tools_dir()):
        found = read(base, platform) if base is not None else None
        if found is not None:
            return found
    return None


def by_file(name: str) -> Optional[Release]:
    """The build on offer whose file has this name, whichever platform it is for."""
    for platform in platforms.PLATFORMS:
        if name == platforms.app_file(platform):
            return current(platform)
    return None


def read(base: Path, platform: str = platforms.DEFAULT) -> Optional[Release]:
    """A platform's build in a directory: the program and the statement that describes it, or None."""
    if platform not in platforms.PLATFORMS:
        return None
    home = platforms.folder(base, platform)
    statement, program = home / platforms.statement_file(platform), home / platforms.app_file(platform)
    try:
        if statement.stat().st_size > RELEASE_MAX_BYTES:
            return None
        said = json.loads(statement.read_text(encoding="utf-8"))
        size, digest = catalogue.file_digest(program)
    except (OSError, ValueError):
        return None
    if not isinstance(said, dict):
        return None
    version, signature, claimed = said.get("version"), said.get("signature"), said.get("sha256")
    if version_key(version) is None:
        return None
    # A statement from before there was a second platform names none, and is the Windows app's.
    if (said.get("platform") or platforms.WINDOWS) != platform:
        return None
    if not isinstance(claimed, str) or not _SHA256.match(claimed) or claimed != digest:
        return None
    if isinstance(said.get("size"), bool) or said.get("size") != size:
        return None
    try:
        # An Ed25519 signature is 64 bytes. Whether it is the right one is the app's to judge.
        if not isinstance(signature, str) or len(base64.b64decode(signature, validate=True)) != 64:
            return None
    except ValueError:
        return None
    return Release(version=version.strip(), size=size, sha256=digest, signature=signature, path=program, platform=platform)


def minimum_version() -> str:
    """The oldest app this Portal answers, or "" when any will do."""
    raw = str(get_settings().desktop_minimum_version or "").strip()
    return raw if version_key(raw) is not None else ""


def too_old(user_agent: object) -> bool:
    """Whether the app that sent this User-Agent is older than the Portal answers."""
    least = version_key(minimum_version())
    if least is None:
        return False
    found = _AGENT.search(str(user_agent or ""))
    have = version_key(found.group(1)) if found else None
    return have is None or have < least
