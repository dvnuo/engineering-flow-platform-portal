"""Pulling the desktop app and its tools from their GitHub releases.

The app and the tools are built elsewhere, each by its own repository's
pipeline, which publishes a GitHub release. An administrator presses a button
on ``/desktop/releases`` and the Portal fetches the latest release, checks it,
and offers it to the members from then on (app/services/desktop/store.py), so
a new build needs no new Portal image. The members never talk to GitHub: the
Portal reads the repositories with its own token and hands the files on.

What a release holds, for each platform the app runs on
(app/services/desktop/platforms.py):

* the app's repository (``EFP_DESKTOP_APP_REPO``): ``efp-desktop.exe`` and
  ``efp-desktop.release.json``, the statement its build signed, for Windows;
  ``efp-desktop-darwin-arm64.zip`` and ``efp-desktop-darwin-arm64.release.json``
  for a Mac. The Portal takes a pair only when the statement describes the
  file; the signature is the app's to judge (app/services/desktop/release.py).
* the tools' repository (``EFP_DESKTOP_TOOLS_REPO``): one package for each
  platform, ``efp-desktop-tools-<platform>.zip``, with the tools as the Portal
  offers them (``<tool>.exe`` or ``<tool>`` for a program, ``<tool>.zip`` for
  a folder) and ``manifest.json``, which lists each with its size and
  SHA-256. The Portal takes the tools it knows
  (app/services/desktop/catalogue.py), each only when it is as listed.

A release need not hold every platform: a pull takes the ones that are there,
and each is kept in its place in the release's directory.

GitHub is asked through the REST API at ``APPS_GITHUB_API_URL`` with
``EFP_DESKTOP_GITHUB_TOKEN`` (empty: ``GIT_REPO_AUTH_PAT``), and reached the
way the Portal's other GitHub calls are (app/services/apps/source.py). A file
of a release is served from another host, by a link GitHub signs; the token
is sent to the API only.

One pull at a time for each kind, in a thread of its own: a download can take
longer than a request may.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import logging
from pathlib import Path
import re
import shutil
import threading
import time
from typing import Any, Callable, Optional
from urllib.parse import urljoin, urlsplit
import zipfile
import zlib

import httpx

from app.config import get_settings
from app.i18n import N_
from app.redaction import sanitize_exception_message
from app.services.apps import settings as apps_settings
from app.services.desktop import catalogue, platforms, release as app_release, store
from app.services.tls_trust import describe_verification_failure

logger = logging.getLogger(__name__)

# The Windows tools' package; the others are named the same way (platforms.tools_package).
TOOLS_PACKAGE = platforms.tools_package(platforms.WINDOWS)
MANIFEST = "manifest.json"
MANIFEST_MAX_BYTES = 256 * 1024
# The app refuses a larger program too (its internal/selfupdate).
MAX_FILE_BYTES = 1 << 30

JSON_ACCEPT = "application/vnd.github+json"
BYTES_ACCEPT = "application/octet-stream"
USER_AGENT = "efp-portal"
MAX_REDIRECTS = 5
LOOKUP_TIMEOUT = httpx.Timeout(15.0, connect=5.0)
DOWNLOAD_TIMEOUT = httpx.Timeout(60.0, connect=10.0)
# How long an answer about the latest release is shown before GitHub is asked again.
LATEST_SECONDS = 60.0
LATEST_FAILURE_SECONDS = 20.0

RUNNING = "running"
DONE = "done"
FAILED = "failed"

_REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_REDIRECTS = frozenset({301, 302, 303, 307, 308})


class PullFailed(Exception):
    """Why a release was not pulled, as a sentence for the administrator: a catalogue key and its values."""

    def __init__(self, message: str, **params: Any) -> None:
        super().__init__(message)
        self.message = message
        self.params = params


# --- the deployment's settings ----------------------------------------------------


def repo_of(kind: str) -> str:
    """``owner/name`` of the repository a kind of release comes from; "" when none is named."""
    settings = get_settings()
    raw = settings.desktop_app_repo if kind == store.APP else settings.desktop_tools_repo
    value = str(raw or "").strip().strip("/")
    return value if _REPO.match(value) else ""


def token() -> str:
    settings = get_settings()
    own = str(settings.desktop_github_token or "").strip()
    return own or str(settings.git_repo_auth_pat or "").strip()


# --- GitHub -----------------------------------------------------------------------


@dataclass(frozen=True)
class Asset:
    id: int
    name: str
    size: int
    # As GitHub states it; "" from a GitHub that does not.
    sha256: str = ""


@dataclass(frozen=True)
class Found:
    """A release as GitHub lists it."""

    repo: str
    tag: str
    published: str = ""
    assets: tuple[Asset, ...] = ()

    def asset(self, name: str) -> Optional[Asset]:
        return next((asset for asset in self.assets if asset.name == name), None)


def _origin(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    return parts.scheme.lower(), (parts.hostname or "").lower(), parts.port or (443 if parts.scheme.lower() == "https" else 80)


class GitHub:
    """The two calls a pull needs, for one token and API base. Holds no connection."""

    def __init__(
        self,
        *,
        token_value: Optional[str] = None,
        api_url: Optional[str] = None,
        proxy_config: Optional[dict] = None,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        self.token = token() if token_value is None else str(token_value or "").strip()
        self.api_url = (api_url or apps_settings.github_api_url()).rstrip("/")
        self.proxy_config = proxy_config or {}
        self.transport = transport

    def _client(self, url: str, timeout: httpx.Timeout) -> httpx.Client:
        # Redirects are followed here by hand: the token must not travel with one.
        kwargs: dict[str, Any] = {"timeout": timeout, "follow_redirects": False}
        if self.transport is not None:
            kwargs["transport"] = self.transport
        else:
            from app.services.apps.source import egress_kwargs

            kwargs.update(egress_kwargs(urlsplit(url).hostname or "", self.proxy_config))
        return httpx.Client(**kwargs)

    def _headers(self, accept: str, *, signed: bool = True) -> dict[str, str]:
        headers = {"Accept": accept, "User-Agent": USER_AGENT}
        if signed and self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _unreachable(self, exc: BaseException, url: str) -> PullFailed:
        host = urlsplit(url).hostname or url
        reason = describe_verification_failure(exc, host=host)
        if not reason:
            reason = sanitize_exception_message(exc) or exc.__class__.__name__
            if self.token:
                reason = reason.replace(self.token, "[REDACTED]")
        return PullFailed(N_("GitHub could not be reached at {host}: {reason}"), host=host, reason=reason[:300])

    def _refused(self, response: httpx.Response, repo: str) -> Optional[PullFailed]:
        """What an answer that is not the one asked for means, whatever was asked."""
        status = response.status_code
        if status == 401:
            return PullFailed(N_("GitHub does not accept the Portal's token. Check EFP_DESKTOP_GITHUB_TOKEN, or GIT_REPO_AUTH_PAT when that is the one in use."))
        if status in (403, 429) and response.headers.get("x-ratelimit-remaining") == "0":
            return PullFailed(N_("GitHub answers no more requests from the Portal's token for now. Try again later."))
        if status in (403, 404):
            return PullFailed(
                N_("{repo} has no release that the Portal's token can read. Publish one, or give the token read access to the repository."),
                repo=repo,
            )
        if status != 200:
            return PullFailed(N_("GitHub answered {status} for {repo}."), status=status, repo=repo)
        return None

    @staticmethod
    def _not_understood(repo: str) -> PullFailed:
        return PullFailed(N_("GitHub's answer about {repo} is not one the Portal understands."), repo=repo)

    def latest(self, repo: str) -> Found:
        """The latest release of a repository, with the files attached to it."""
        url = f"{self.api_url}/repos/{repo}/releases/latest"
        try:
            with self._client(url, LOOKUP_TIMEOUT) as client:
                response = client.get(url, headers=self._headers(JSON_ACCEPT))
        except httpx.HTTPError as exc:
            raise self._unreachable(exc, url) from exc
        refused = self._refused(response, repo)
        if refused is not None:
            raise refused
        try:
            said = response.json()
        except ValueError:
            said = None
        tag = str(said.get("tag_name") or "").strip() if isinstance(said, dict) else ""
        if not tag or len(tag) > 200:
            raise self._not_understood(repo)
        assets = []
        for item in said.get("assets") if isinstance(said.get("assets"), list) else []:
            if not isinstance(item, dict):
                continue
            number, name, size = item.get("id"), item.get("name"), item.get("size")
            if isinstance(number, bool) or not isinstance(number, int) or not isinstance(name, str):
                continue
            if isinstance(size, bool) or not isinstance(size, int) or size < 0:
                continue
            stated = str(item.get("digest") or "").lower()
            digest = stated[len("sha256:"):] if stated.startswith("sha256:") else ""
            assets.append(Asset(id=number, name=name, size=size, sha256=digest if _SHA256.match(digest) else ""))
        return Found(repo=repo, tag=tag, published=str(said.get("published_at") or "")[:40], assets=tuple(assets))

    def fetch(self, found: Found, asset: Asset, target: Path, note: Optional[Callable[[int], None]] = None) -> None:
        """Download one file of a release to ``target``; it is there only when it is whole.

        ``note`` is told how many bytes arrived, now and then.
        """
        api = _origin(self.api_url)
        url = f"{self.api_url}/repos/{found.repo}/releases/assets/{asset.id}"
        for _hop in range(MAX_REDIRECTS + 1):
            # The token goes to the API. The file comes from wherever GitHub
            # keeps it, by a link that is its own permission.
            headers = self._headers(BYTES_ACCEPT, signed=_origin(url) == api)
            try:
                with self._client(url, DOWNLOAD_TIMEOUT) as client:
                    with client.stream("GET", url, headers=headers) as response:
                        if response.status_code in _REDIRECTS:
                            onward = urljoin(url, response.headers.get("location") or "")
                            scheme = urlsplit(onward).scheme.lower()
                            if scheme != "https" and scheme != api[0]:
                                raise self._not_understood(found.repo)
                            url = onward
                            continue
                        refused = self._refused(response, found.repo)
                        if refused is not None:
                            raise refused
                        self._save(response, found, asset, target, note)
                        return
            except httpx.HTTPError as exc:
                target.unlink(missing_ok=True)
                raise self._unreachable(exc, url) from exc
        raise self._not_understood(found.repo)

    @staticmethod
    def _save(response: httpx.Response, found: Found, asset: Asset, target: Path, note: Optional[Callable[[int], None]]) -> None:
        digest = hashlib.sha256()
        received = 0
        try:
            with target.open("wb") as handle:
                for block in response.iter_bytes(1 << 18):
                    received += len(block)
                    if received > asset.size:
                        break
                    digest.update(block)
                    handle.write(block)
                    if note is not None:
                        note(received)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        if received != asset.size or (asset.sha256 and digest.hexdigest() != asset.sha256):
            target.unlink(missing_ok=True)
            raise PullFailed(
                N_("{name} did not arrive as release {tag} lists it (the size or the checksum differs). Nothing was changed."),
                name=asset.name,
                tag=found.tag,
            )


def _github() -> GitHub:
    """GitHub as this deployment reaches it: through the platform's Proxy connector when one is set up."""
    from app.db import SessionLocal
    from app.services.apps.source import platform_proxy_config

    db = SessionLocal()
    try:
        proxy = platform_proxy_config(db)
    finally:
        db.close()
    return GitHub(proxy_config=proxy)


# --- what a release must hold -------------------------------------------------------


def _wanted(found: Found, name: str) -> Asset:
    asset = found.asset(name)
    if asset is None:
        raise PullFailed(N_("Release {tag} of {repo} has no file named {name}."), tag=found.tag, repo=found.repo, name=name)
    if asset.size > MAX_FILE_BYTES:
        raise PullFailed(N_("{name} of release {tag} is larger than the Portal takes ({limit_mb} MB)."), name=name, tag=found.tag, limit_mb=MAX_FILE_BYTES >> 20)
    return asset


def _pull_app(github: GitHub, found: Found, staged: Path, note: Callable[[int, int], None]) -> str:
    """The app and its statement, for every platform the release holds, into ``staged``; returns the version."""
    pairs = []
    for platform in platforms.PLATFORMS:
        names = (platforms.statement_file(platform), platforms.app_file(platform))
        if any(found.asset(name) is not None for name in names):
            # One of a platform's two files without the other is a release that is not whole.
            pairs.append((platform, _wanted(found, names[0]), _wanted(found, names[1])))
    if not pairs:
        _wanted(found, app_release.APP_FILE)  # says what a release must hold
    total = sum(program.size for _platform, _statement, program in pairs)
    before, version = 0, ""
    for platform, statement, program in pairs:
        home = platforms.folder(staged, platform)
        home.mkdir(parents=True, exist_ok=True)
        github.fetch(found, statement, home / statement.name)
        github.fetch(found, program, home / program.name, lambda received, before=before: note(before + received, total))
        before += program.size
        described = app_release.read(staged, platform)
        if described is None or not platforms.is_app(described.path, platform):
            raise PullFailed(
                N_("The statement in release {tag} does not describe the program beside it, so no desktop app would take it. Nothing was changed."),
                tag=found.tag,
            )
        version = version or described.version
    return version


def _unpack(packed: Path, staged: Path, tag: str, platform: str = platforms.DEFAULT) -> int:
    """The tools this Portal offers out of a platform's package, each checked against the manifest; returns how many."""
    offered = {name for spec in catalogue.TOOL_SPECS for name, _archive in platforms.tool_names(spec.name, platform)}
    unreadable = PullFailed(N_("The tools package of release {tag} cannot be read. Nothing was changed."), tag=tag)
    taken = 0
    try:
        with zipfile.ZipFile(packed) as archive:
            members = {info.filename: info for info in archive.infolist() if not info.is_dir()}
            listing = members.get(MANIFEST)
            if listing is None or listing.file_size > MANIFEST_MAX_BYTES:
                raise unreadable
            said = json.loads(archive.read(listing).decode("utf-8"))
            files = said.get("files") if isinstance(said, dict) else None
            # A manifest from before there was a second platform names none, and is the Windows tools'.
            if isinstance(said, dict) and (said.get("platform") or platforms.WINDOWS) != platform:
                raise PullFailed(
                    N_("{name} of release {tag} was packed for another platform than its name says. Nothing was changed."),
                    name=packed.name,
                    tag=tag,
                )
            for item in files if isinstance(files, list) else []:
                name = item.get("name") if isinstance(item, dict) else None
                if not isinstance(name, str) or name not in offered:
                    continue
                size, stated, info = item.get("size"), item.get("sha256"), members.get(name)
                listed = (
                    info is not None
                    and isinstance(size, int)
                    and not isinstance(size, bool)
                    and info.file_size == size <= MAX_FILE_BYTES
                    and isinstance(stated, str)
                    and _SHA256.match(stated) is not None
                )
                if not listed or not _extract(archive, info, staged / name, size, stated, platform):
                    raise PullFailed(
                        N_("{name} in the tools package of release {tag} is not as its manifest lists it. Nothing was changed."),
                        name=name,
                        tag=tag,
                    )
                taken += 1
    except (zipfile.BadZipFile, zlib.error, ValueError, KeyError, NotImplementedError, RuntimeError) as exc:
        raise unreadable from exc
    if taken == 0:
        raise PullFailed(N_("The tools package of release {tag} holds none of the tools this Portal offers. Nothing was changed."), tag=tag)
    return taken


def _extract(archive: zipfile.ZipFile, info: zipfile.ZipInfo, target: Path, size: int, stated: str, platform: str) -> bool:
    digest = hashlib.sha256()
    written = 0
    with archive.open(info) as source, target.open("wb") as handle:
        for block in iter(lambda: source.read(1 << 20), b""):
            written += len(block)
            if written > size:
                return False
            digest.update(block)
            handle.write(block)
    if written != size or digest.hexdigest() != stated:
        return False
    # A tool that is one file must be a program for the platform; a folder comes as a zip.
    return target.suffix == ".zip" or platforms.is_program(target, platform)


def _pull_tools(github: GitHub, found: Found, staged: Path, note: Callable[[int, int], None]) -> str:
    """The tools, for every platform the release has a package for, into ``staged``; returns how many, as text."""
    packages = [(platform, _wanted(found, platforms.tools_package(platform))) for platform in platforms.PLATFORMS if found.asset(platforms.tools_package(platform)) is not None]
    if not packages:
        _wanted(found, TOOLS_PACKAGE)  # says what a release must hold
    total = sum(package.size for _platform, package in packages)
    before, taken = 0, 0
    for platform, package in packages:
        home = platforms.folder(staged, platform)
        home.mkdir(parents=True, exist_ok=True)
        packed = staged / package.name
        github.fetch(found, package, packed, lambda received, before=before: note(before + received, total))
        before += package.size
        try:
            taken += _unpack(packed, home, found.tag, platform)
        finally:
            packed.unlink(missing_ok=True)
    return str(taken)


# --- the latest release, for the page ------------------------------------------------


@dataclass(frozen=True)
class Looked:
    """What GitHub said the latest release is, or why it could not be asked."""

    found: Optional[Found] = None
    failed: Optional[PullFailed] = None


_latest_lock = threading.Lock()
_latest: dict[str, tuple[float, Looked]] = {}


def latest(kind: str) -> Looked:
    """The latest release of a kind. GitHub is asked at most once a minute."""
    now = time.monotonic()
    with _latest_lock:
        known = _latest.get(kind)
        if known is not None and now - known[0] < (LATEST_SECONDS if known[1].found is not None else LATEST_FAILURE_SECONDS):
            return known[1]
    looked = _look(kind)
    with _latest_lock:
        _latest[kind] = (now, looked)
    return looked


def _look(kind: str) -> Looked:
    repo = repo_of(kind)
    if not repo:
        return Looked(failed=_no_repository(kind))
    try:
        return Looked(found=_github().latest(repo))
    except PullFailed as exc:
        return Looked(failed=exc)
    except Exception:  # noqa: BLE001 - the page must still open
        logger.warning("desktop: the latest %s release could not be looked up", kind, exc_info=True)
        return Looked(failed=PullFailed(N_("The release could not be pulled. The Portal's log says why.")))


def _no_repository(kind: str) -> PullFailed:
    return PullFailed(
        N_("No repository is named for this. Set {setting} to owner/name."),
        setting="EFP_DESKTOP_APP_REPO" if kind == store.APP else "EFP_DESKTOP_TOOLS_REPO",
    )


# --- pulling -----------------------------------------------------------------------


@dataclass
class Job:
    """One pull, running or over. The page reads it."""

    kind: str
    by: str
    state: str = RUNNING
    tag: str = ""
    received: int = 0
    total: int = 0
    message: str = ""
    params: dict = field(default_factory=dict)
    thread: Optional[threading.Thread] = None

    @property
    def percent(self) -> int:
        return min(100, self.received * 100 // self.total) if self.total > 0 else 0


_jobs_lock = threading.Lock()
_jobs: dict[str, Job] = {}


def job(kind: str) -> Optional[Job]:
    """The last pull of a kind in this process: running, done or failed."""
    with _jobs_lock:
        return _jobs.get(kind)


def start(kind: str, by: str) -> bool:
    """Pull the latest release of a kind in the background. False when one is being pulled already."""
    if kind not in store.KINDS:
        return False
    with _jobs_lock:
        running = _jobs.get(kind)
        if running is not None and running.state == RUNNING:
            return False
        started = Job(kind=kind, by=by)
        started.thread = threading.Thread(target=_run, args=(started,), name=f"desktop-pull-{kind}", daemon=True)
        _jobs[kind] = started
    started.thread.start()
    return True


def wait(kind: str, timeout: float = 30.0) -> Optional[Job]:
    """The pull of a kind once it is over (tests)."""
    current = job(kind)
    if current is not None and current.thread is not None:
        current.thread.join(timeout)
    return current


def dismiss(kind: str) -> None:
    """Stop saying how the last pull of a kind went, once it is over."""
    with _jobs_lock:
        ended = _jobs.get(kind)
        if ended is not None and ended.state != RUNNING:
            del _jobs[kind]


def forget() -> None:
    """Forget the pulls and the answers about the latest release (tests)."""
    with _jobs_lock:
        _jobs.clear()
    with _latest_lock:
        _latest.clear()


def _run(current: Job) -> None:
    staged: Optional[Path] = None
    try:
        repo = repo_of(current.kind)
        if not repo:
            raise _no_repository(current.kind)
        github = _github()
        found = github.latest(repo)
        current.tag = found.tag

        def note(received: int, total: int) -> None:
            current.received, current.total = received, total

        try:
            staged = store.incoming(current.kind)
            pulling = _pull_app if current.kind == store.APP else _pull_tools
            about = pulling(github, found, staged, note)
            store.adopt(current.kind, staged, tag=found.tag, by=current.by, about=about)
            staged = None
        except (OSError, store.StoreError) as exc:
            raise PullFailed(
                N_("The release could not be kept on the Portal: {reason}"),
                reason=(sanitize_exception_message(exc) or exc.__class__.__name__)[:300],
            ) from exc
        with _latest_lock:
            _latest[current.kind] = (time.monotonic(), Looked(found=found))
        current.state = DONE
    except PullFailed as exc:
        logger.warning("desktop: release %s of the %s was not pulled: %s %s", current.tag or "?", current.kind, exc.message, exc.params)
        current.message, current.params, current.state = exc.message, dict(exc.params), FAILED
    except Exception:  # noqa: BLE001 - the thread must say how it ended
        logger.exception("desktop: pulling the %s failed", current.kind)
        current.message, current.params, current.state = N_("The release could not be pulled. The Portal's log says why."), {}, FAILED
    finally:
        if staged is not None:
            shutil.rmtree(staged, ignore_errors=True)
