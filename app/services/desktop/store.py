"""Where the Portal keeps the releases an administrator pulled from GitHub.

``EFP_DESKTOP_RELEASES_DIR`` holds one folder per kind of release, ``app``
(the desktop app itself) and ``tools`` (the connectors' tools). In each, every
pulled release has a directory of its own, and ``current.json`` says which one
is in use and which was in use before it::

    tools/
      current.json          {"current": {...}, "previous": {...}}
      v1.4.0-3fa9c1/        jira.exe, aws.zip, ...
      v1.3.2-0b77de/

A release is downloaded into a directory nothing reads, checked there, and put
in use by rewriting ``current.json`` in one step, so a request sees the old
release or the new one and never half of each. The directory that was in use
stays, which is what "go back" returns to. With no release in use the Portal
offers what its image holds (``EFP_DESKTOP_TOOLS_DIR``).

The directory belongs on a volume: every pod of the Portal then reads the
same release, and a restart loses nothing.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import threading
import time
from typing import Any, Optional

from app.config import get_settings

logger = logging.getLogger(__name__)

APP = "app"
TOOLS = "tools"
KINDS = (APP, TOOLS)

POINTER = "current.json"
POINTER_MAX_BYTES = 16 * 1024
INCOMING = ".incoming-"
# How long the directory in use is remembered before current.json is read
# again: a request for twelve tools asks twelve times.
REMEMBER_SECONDS = 2.0
# A directory current.json does not name is removed once it is this old. Not
# sooner: it may be a download that another pod has not finished.
ABANDONED_SECONDS = 60 * 60

_DIR = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")

_lock = threading.Lock()
# (root, kind) -> (when it was read, the directory in use)
_remembered: dict[tuple[str, str], tuple[float, Optional[Path]]] = {}


class StoreError(Exception):
    """The releases directory cannot be used."""


@dataclass(frozen=True)
class Pulled:
    """One pulled release: which, where it is kept, and who pulled it when."""

    tag: str
    dir: str
    pulled_at: str
    by: str
    # The app's version; for the tools, how many of them the release brought.
    about: str = ""


@dataclass(frozen=True)
class Kept:
    """What ``current.json`` says. ``current`` None: the Portal offers what its image holds."""

    current: Optional[Pulled] = None
    previous: Optional[Pulled] = None


def root() -> Optional[Path]:
    """The directory pulled releases are kept in, or None when the deployment names none."""
    raw = str(get_settings().desktop_releases_dir or "").strip()
    return Path(raw) if raw else None


def _home(kind: str) -> Optional[Path]:
    base = root()
    return base / kind if base is not None and kind in KINDS else None


def _entry(value: Any, home: Path) -> Optional[Pulled]:
    """One entry of current.json, or None when it names no directory that is there."""
    if not isinstance(value, dict):
        return None
    name = value.get("dir")
    # The name is joined to a path: nothing but a plain directory name is taken.
    if not isinstance(name, str) or not _DIR.match(name) or not (home / name).is_dir():
        return None
    return Pulled(
        tag=str(value.get("tag") or "")[:200],
        dir=name,
        pulled_at=str(value.get("pulled_at") or "")[:40],
        by=str(value.get("by") or "")[:200],
        about=str(value.get("about") or "")[:200],
    )


def kept(kind: str) -> Kept:
    """The release in use and the one before it, as ``current.json`` has them."""
    home = _home(kind)
    if home is None:
        return Kept()
    pointer = home / POINTER
    try:
        if pointer.stat().st_size > POINTER_MAX_BYTES:
            return Kept()
        said = json.loads(pointer.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Kept()
    if not isinstance(said, dict):
        return Kept()
    return Kept(current=_entry(said.get("current"), home), previous=_entry(said.get("previous"), home))


def current_dir(kind: str) -> Optional[Path]:
    """The directory of the pulled release in use, or None when none is."""
    home = _home(kind)
    if home is None:
        return None
    key = (str(home.parent), kind)
    now = time.monotonic()
    with _lock:
        known = _remembered.get(key)
        if known is not None and now - known[0] < REMEMBER_SECONDS:
            return known[1]
    entry = kept(kind).current
    found = home / entry.dir if entry is not None else None
    with _lock:
        _remembered[key] = (now, found)
    return found


def forget() -> None:
    """Read ``current.json`` again at the next question (after a change, and in tests)."""
    with _lock:
        _remembered.clear()


def incoming(kind: str) -> Path:
    """A new, empty directory to download a release into. Nothing reads it until it is adopted."""
    home = _home(kind)
    if home is None:
        raise StoreError("no directory is named for pulled releases")
    home.mkdir(parents=True, exist_ok=True)
    staged = home / f"{INCOMING}{secrets.token_hex(6)}"
    staged.mkdir()
    return staged


def _write(home: Path, state: Kept) -> None:
    said = {
        "current": asdict(state.current) if state.current is not None else None,
        "previous": asdict(state.previous) if state.previous is not None else None,
    }
    draft = home / f"{POINTER}.{secrets.token_hex(6)}.tmp"
    draft.write_text(json.dumps(said, indent=2) + "\n", encoding="utf-8")
    os.replace(draft, home / POINTER)
    forget()


def adopt(kind: str, staged: Path, *, tag: str, by: str, about: str = "") -> Pulled:
    """Put a downloaded release in use. The one that was in use becomes the one to go back to."""
    home = _home(kind)
    if home is None or staged.parent != home:
        raise StoreError("the release was not downloaded into the releases directory")
    name = f"{(_UNSAFE.sub('_', tag).strip('._-') or 'release')[:40]}-{secrets.token_hex(3)}"
    os.replace(staged, home / name)
    entry = Pulled(
        tag=tag,
        dir=name,
        pulled_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        by=by,
        about=about,
    )
    _write(home, Kept(current=entry, previous=kept(kind).current))
    _prune(kind)
    logger.info("desktop: release %s of the %s is in use, pulled by %s", tag, kind, by)
    return entry


def go_back(kind: str) -> bool:
    """Use the release that was in use before this one; the two change places.

    With nothing before it, the Portal goes back to what its image holds, and
    the release stays to return to. False when nothing was ever pulled.
    """
    home = _home(kind)
    state = kept(kind)
    if home is None or (state.current is None and state.previous is None):
        return False
    _write(home, Kept(current=state.previous, previous=state.current))
    logger.info(
        "desktop: the %s went back to %s",
        kind,
        state.previous.tag if state.previous is not None else "what the image holds",
    )
    return True


def _prune(kind: str) -> None:
    """Remove the releases ``current.json`` no longer names, and downloads that were never finished."""
    home = _home(kind)
    if home is None:
        return
    state = kept(kind)
    named = {entry.dir for entry in (state.current, state.previous) if entry is not None}
    now = time.time()
    try:
        entries = list(os.scandir(home))
    except OSError:
        return
    for entry in entries:
        try:
            if entry.name in named or now - entry.stat(follow_symlinks=False).st_mtime < ABANDONED_SECONDS:
                continue
            if entry.is_dir(follow_symlinks=False):
                shutil.rmtree(entry.path, ignore_errors=True)
            elif entry.name.endswith(".tmp"):
                os.unlink(entry.path)
        except OSError:
            continue
