"""The kinds of computer the desktop app runs on, and what their files are called.

A platform is named as Go names it, ``<os>-<arch>``. A desktop app says which
it is with ``?platform=`` on the addresses that hand out files; one that does
not say is a Windows app, from before there was another.

Wherever the Portal keeps the desktop app's files (the image's
``EFP_DESKTOP_TOOLS_DIR``, a release pulled from GitHub), the Windows files
are in the directory itself, as they always were, and every other platform's
are in a folder of the platform's name beside them::

    jira.exe  aws.zip  efp-desktop.exe  efp-desktop.release.json
    darwin-arm64/jira
    darwin-arm64/aws.zip
    darwin-arm64/efp-desktop-darwin-arm64.zip
    darwin-arm64/efp-desktop-darwin-arm64.release.json

A tool that is one file is ``<tool>.exe`` for Windows and ``<tool>`` for a
Mac; a tool that is a folder is ``<tool>.zip`` for both. The app itself is one
program for Windows and a zip of ``EFP Desktop.app`` for a Mac.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from app.i18n import N_

WINDOWS = "windows-amd64"
MAC = "darwin-arm64"
PLATFORMS: tuple[str, ...] = (WINDOWS, MAC)
# What an app that does not say is.
DEFAULT = WINDOWS

_LABELS = {WINDOWS: N_("Windows"), MAC: N_("Mac")}

_ZIP = (b"PK\x03\x04",)
_PROGRAMS = {
    WINDOWS: (b"MZ",),
    # A Mac program for one kind of chip, or one that holds several.
    MAC: (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"),
}


def parse(value: object) -> Optional[str]:
    """The platform a request names; the default when it names none; None for one the Portal does not know."""
    name = value.strip() if isinstance(value, str) else ""
    if not name:
        return DEFAULT
    return name if name in PLATFORMS else None


def label(platform: str) -> str:
    """The platform as a person calls it: a catalogue key."""
    return _LABELS.get(platform, platform)


def query(platform: str) -> str:
    """What an address carries for a platform: nothing for the default, so the Windows addresses are what they were."""
    return "" if platform == DEFAULT else f"?platform={platform}"


def folder(base: Path, platform: str) -> Path:
    """Where a platform's files are, in a directory that holds the desktop app's files."""
    return base if platform == DEFAULT else base / platform


def program(tool: str, platform: str) -> str:
    """The file name of a tool that is one file."""
    return f"{tool}.exe" if platform == WINDOWS else tool


def tool_names(tool: str, platform: str) -> tuple[tuple[str, str], ...]:
    """The names a tool's file can have, each with what it is: "" for the program, "zip" for a folder."""
    return ((program(tool, platform), ""), (f"{tool}.zip", "zip"))


def app_file(platform: str) -> str:
    """The app itself: one program for Windows, a zip of the app for any other platform."""
    return "efp-desktop.exe" if platform == WINDOWS else f"efp-desktop-{platform}.zip"


def statement_file(platform: str) -> str:
    """The statement the app's build pipeline wrote about ``app_file``."""
    return "efp-desktop.release.json" if platform == WINDOWS else f"efp-desktop-{platform}.release.json"


def tools_package(platform: str) -> str:
    """The one file of a tools release that holds a platform's tools."""
    return f"efp-desktop-tools-{platform}.zip"


def _starts_with(path: Path, magics: tuple[bytes, ...]) -> bool:
    try:
        with path.open("rb") as handle:
            first = handle.read(4)
    except OSError:
        return False
    return any(first.startswith(magic) for magic in magics)


def is_program(path: Path, platform: str) -> bool:
    """Whether a file is a program for the platform, by its first bytes."""
    return _starts_with(path, _PROGRAMS.get(platform, ()))


def is_app(path: Path, platform: str) -> bool:
    """Whether a file can be the app itself for the platform."""
    return is_program(path, platform) if platform == WINDOWS else _starts_with(path, _ZIP)
