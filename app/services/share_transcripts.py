"""The transcript behind a share link: live from the runtime, or the Portal's copy of it.

While the assistant runs, the page gets the session as the runtime has it.
A page left open on auto-refresh, or several viewers of one link, must not
turn into a stream of session reads against the pod: one runtime read per
share per window serves them all, and viewers who arrive while a read is in
flight wait for that read instead of starting their own.

Every live read also keeps the Portal's copy equal to what was read
(``share_transcript_store``), and that copy is what the page gets while the
assistant is stopped or does not answer. A session only changes while its
assistant runs, so the copy is kept current by reading at the moments that
matter: when the share is made, when the runtime reports a turn, on every
live view, and before the Portal stops the pod.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
import logging
from typing import Any, Awaitable, Callable, Iterator, Optional
from urllib.parse import quote

from sqlalchemy.orm import Session, object_session

from app.db import SessionLocal
from app.models import Agent, SessionShare
from app.repositories.session_share_repo import SessionShareRepository
from app.services import share_transcript_store as store
from app.services.session_share_service import (
    ShareTranscriptCache,
    is_inline_image_type,
    project_shared_transcript,
    session_run_in_progress,
    transcript_file_ids,
)

logger = logging.getLogger(__name__)

RUNTIME_CACHE_SECONDS = 5.0
# The forwarder itself has no timeout. A viewer's read of a pod that accepts
# the request and then says nothing ends after this long, and the page gets
# the Portal's copy instead of a spinner that never stops.
LIVE_READ_TIMEOUT_SECONDS = 15.0
# A read made only to keep the copy (no viewer is waiting for it) gives up
# sooner: it runs while a member waits for a share link or for a stop.
SYNC_READ_TIMEOUT_SECONDS = 6.0
# All the shares of one assistant, read before the Portal stops its pod.
SYNC_BEFORE_STOP_TIMEOUT_SECONDS = 12.0
SYNC_BEFORE_STOP_CONCURRENCY = 4
# The runtime reports the start and the end of a turn, then the session's
# name, within seconds of each other; one read a moment later covers them.
SYNC_AFTER_PUBLISH_DELAY_SECONDS = 2.0

# The session is read the way a chat page reads it (what was said, without
# tool output), in pages of whole turns from its end back to its start. A
# runtime image from before that view answers with the whole session at once.
TRANSCRIPT_PAGE_MESSAGES = 500
TRANSCRIPT_MAX_PAGES = 40

STATUS_OK = "ok"
STATUS_ASSISTANT_STOPPED = "assistant_stopped"
STATUS_SESSION_MISSING = "session_missing"
STATUS_RUNTIME_UNREACHABLE = "runtime_unreachable"
RUNTIME_UNREACHABLE_MESSAGE = "The assistant did not answer."

_cache = ShareTranscriptCache(ttl_seconds=RUNTIME_CACHE_SECONDS, max_entries=128)
_inflight: dict[str, "asyncio.Future[dict[str, Any]]"] = {}
# Shares with a read already scheduled after a runtime report, and shares
# whose images are being copied: a second request for the same work is dropped.
_pending_syncs: set[str] = set()
_mirroring: set[str] = set()
# Images the runtime would not hand over as a raster image within the size
# limits, per share, so they are not asked for again on every view.
_unkept_files: dict[str, set[str]] = {}
_UNKEPT_SHARES_MAX = 256
_background: set[asyncio.Task] = set()

Forwarder = Callable[..., Awaitable[Any]]


def _unavailable(status: str, error: Optional[str] = None) -> dict[str, Any]:
    return {
        "status": status,
        "messages": [],
        "name": None,
        "running": False,
        "file_ids": set(),
        "error": error,
        "stored": False,
        "stored_reason": None,
        "synced_at": None,
    }


def invalidate_share_transcript(token: str) -> None:
    _cache.invalidate(token)


def clear_share_transcripts() -> None:
    _cache.clear()
    _inflight.clear()
    _pending_syncs.clear()
    _mirroring.clear()
    _unkept_files.clear()


def _default_forward() -> Forwarder:
    # Imported here: app.web imports the routers that import this module.
    from app import web as portal_web

    return portal_web._forward_runtime


def _is_running(agent) -> bool:
    return str(getattr(agent, "status", "") or "").strip().lower() == "running"


def _bound_session(row) -> Optional[Session]:
    """The database session a row was loaded in; None for anything that is not a loaded row."""

    try:
        return object_session(row)
    except Exception:  # noqa: BLE001 - not a mapped row
        return None


@contextmanager
def _session_of(row, db: Optional[Session] = None) -> Iterator[Session]:
    """The session to work in: the one given, the one the row was loaded in, or a short one of our own."""

    bound = db if db is not None else _bound_session(row)
    if bound is not None:
        yield bound
        return
    own = SessionLocal()
    try:
        yield own
    finally:
        own.close()


def _share_id(share) -> Optional[str]:
    value = getattr(share, "id", None)
    return str(value) if value else None


async def load_share_transcript(share, agent, forward: Forwarder, *, fresh: bool = False) -> dict[str, Any]:
    """What the share page shows now: the live session, the Portal's copy of it, or why there is neither.

    ``forward`` is ``app.web._forward_runtime``; it is called with the agent
    context only, never with a viewer identity. A stopped assistant is not
    called (and never started): its page gets the copy, marked ``stored``.
    """

    if not _is_running(agent):
        return _stored_copy(share, STATUS_ASSISTANT_STOPPED) or _unavailable(STATUS_ASSISTANT_STOPPED)

    token = str(share.token)
    if not fresh:
        cached = _cache.get(token)
        if cached is not None:
            return cached
        pending = _inflight.get(token)
        if pending is not None:
            return await asyncio.shield(pending)

    loop = asyncio.get_running_loop()
    future: "asyncio.Future[dict[str, Any]]" = loop.create_future()
    _inflight[token] = future
    try:
        result, images_to_copy = await _read_and_keep(share, agent, forward)
        _cache.put(token, result)
        future.set_result(result)
        if images_to_copy:
            _copy_images_in_background(_share_id(share))
        return result
    except BaseException as exc:  # noqa: BLE001 - waiters must be released whatever happened
        if not future.done():
            future.set_exception(exc)
        raise
    finally:
        if _inflight.get(token) is future:
            _inflight.pop(token, None)


async def _read_and_keep(share, agent, forward: Forwarder) -> tuple[dict[str, Any], bool]:
    """One runtime read, with the copy brought in line; ``(what the page gets, images still to copy)``."""

    live = await _read_transcript(share, agent, forward)
    if live["status"] == STATUS_OK:
        return live, _keep_copy(share, live)
    if live["status"] == STATUS_SESSION_MISSING:
        # Deleted on the assistant: the copy must not bring it back.
        _drop_copy(share)
        return live, False
    return _stored_copy(share, live["status"]) or live, False


async def _fetch_session(share, agent, forward: Forwarder) -> tuple[int, Any, Optional[dict[str, Any]]]:
    """The session's transcript, every page of it: ``(status, body of a refusal, payload)``.

    The payload is the newest page's answer with ``messages`` holding all
    pages in order; None when the runtime did not answer with JSON.
    """

    subpath = f"api/sessions/{quote(share.session_id, safe='')}"
    payload: Optional[dict[str, Any]] = None
    before = ""
    for _ in range(TRANSCRIPT_MAX_PAGES):
        query_items = [("view", "transcript"), ("limit", str(TRANSCRIPT_PAGE_MESSAGES))]
        if before:
            query_items.append(("before", before))
        status_code, content, _content_type = await forward(
            user=None,
            agent=agent,
            method="GET",
            subpath=subpath,
            query_items=query_items,
            body=None,
        )
        if status_code >= 400:
            # Only the first answer says the session is gone. Later a 404 is
            # a page whose cursor went away because the session changed while
            # it was being read: the next read gets it whole.
            return (status_code if payload is None else 502), content, None
        try:
            page_payload = json.loads(content.decode("utf-8"))
        except (AttributeError, TypeError, ValueError):
            return 200, content, None
        if not isinstance(page_payload, dict):
            page_payload = {}
        page_messages = page_payload.get("messages") if isinstance(page_payload.get("messages"), list) else []
        if payload is None:
            payload = page_payload
            payload["messages"] = list(page_messages)
        else:
            payload["messages"] = list(page_messages) + payload["messages"]
        page = page_payload.get("page")
        if not (isinstance(page, dict) and page.get("has_more") and page.get("before")):
            break
        before = str(page["before"])
    else:
        logger.info("Shared session %s: transcript cut at %s pages", share.token, TRANSCRIPT_MAX_PAGES)
    return 200, None, payload


async def _read_transcript(share, agent, forward: Forwarder) -> dict[str, Any]:
    try:
        status_code, content, payload = await asyncio.wait_for(
            _fetch_session(share, agent, forward),
            timeout=LIVE_READ_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        logger.info("Shared session %s: its runtime did not answer within %.0f s", share.token, LIVE_READ_TIMEOUT_SECONDS)
        return _unavailable(STATUS_RUNTIME_UNREACHABLE, RUNTIME_UNREACHABLE_MESSAGE)
    except Exception as exc:  # noqa: BLE001 - the runtime being down is a page state, not a 500
        logger.info("Shared session %s could not reach its runtime: %s", share.token, exc)
        return _unavailable(STATUS_RUNTIME_UNREACHABLE, RUNTIME_UNREACHABLE_MESSAGE)

    if status_code == 404:
        return _unavailable(STATUS_SESSION_MISSING)
    if status_code >= 400:
        # The body may carry node addresses or exception text; viewers get a
        # fixed sentence and the log gets the detail.
        logger.info("Shared session %s: runtime answered %s: %s", share.token, status_code, (content or b"")[:300])
        return _unavailable(STATUS_RUNTIME_UNREACHABLE, RUNTIME_UNREACHABLE_MESSAGE)

    if payload is None:
        logger.info("Shared session %s: runtime answer was not JSON", share.token)
        return _unavailable(STATUS_RUNTIME_UNREACHABLE, RUNTIME_UNREACHABLE_MESSAGE)

    messages = project_shared_transcript(payload, assistant_name=str(getattr(agent, "name", "") or ""))
    name = payload.get("name")
    return {
        "status": STATUS_OK,
        "messages": messages,
        "name": name.strip() if isinstance(name, str) and name.strip() else None,
        "running": session_run_in_progress(payload.get("metadata")),
        "file_ids": transcript_file_ids(messages),
        "error": None,
        "stored": False,
        "stored_reason": None,
        "synced_at": None,
    }


# --- the Portal's copy -----------------------------------------------------------


def _stored_copy(share, reason: str) -> Optional[dict[str, Any]]:
    """The copy as a page result, or None when the Portal holds none for this share."""

    share_id = _share_id(share)
    if share_id is None:
        return None
    try:
        with _session_of(share) as db:
            copy = store.load_transcript(db, share_id)
    except Exception:  # noqa: BLE001 - a copy that cannot be read is no copy; the page says why it is empty
        logger.warning("Stored transcript of share %s could not be read", share.token, exc_info=True)
        return None
    if copy is None:
        return None
    messages = copy["messages"]
    return {
        "status": STATUS_OK,
        "messages": messages,
        "name": copy["name"],
        "running": False,
        "file_ids": transcript_file_ids(messages),
        "error": None,
        "stored": True,
        "stored_reason": reason,
        "synced_at": copy["synced_at"],
    }


def _keep_copy(share, live: dict[str, Any]) -> bool:
    """Bring the copy in line with a live read; True when it shows images the Portal does not hold yet.

    Never fails the read it follows: the viewer has the live transcript
    either way, and the next read tries again.
    """

    share_id = _share_id(share)
    if share_id is None:
        return False
    wanted = set(live["file_ids"])
    try:
        with _session_of(share) as db:
            store.save_transcript(db, share_id, name=live["name"], messages=live["messages"])
            kept = store.stored_file_ids(db, share_id)
            if kept - wanted:
                store.prune_files(db, share_id, wanted)
    except Exception:  # noqa: BLE001
        logger.warning("Shared session %s: its copy could not be stored", share.token, exc_info=True)
        return False
    return bool(wanted - kept - _unkept_files.get(share_id, set()))


def _drop_copy(share) -> None:
    share_id = _share_id(share)
    if share_id is None:
        return
    try:
        with _session_of(share) as db:
            store.drop_copy(db, share_id)
    except Exception:  # noqa: BLE001
        logger.warning("Shared session %s: its copy could not be removed", share.token, exc_info=True)


def _remember_unkept(share_id: str, file_id: str) -> None:
    if share_id not in _unkept_files and len(_unkept_files) >= _UNKEPT_SHARES_MAX:
        _unkept_files.clear()
    _unkept_files.setdefault(share_id, set()).add(file_id)


async def copy_share_images(share_id: str, forward: Optional[Forwarder] = None, *, db: Optional[Session] = None) -> int:
    """Fetch the images the stored transcript shows and the Portal does not hold yet; how many were kept.

    Works from the stored copy and, unless given one, in a database session
    of its own, so it can run after the request that noticed the gap has
    been answered.
    """

    if share_id in _mirroring:
        return 0
    _mirroring.add(share_id)
    own = db is None
    db = SessionLocal() if own else db
    try:
        share = db.get(SessionShare, share_id)
        agent = db.get(Agent, share.agent_id) if share is not None else None
        copy = store.load_transcript(db, share_id) if share is not None else None
        if share is None or agent is None or copy is None:
            return 0
        wanted = transcript_file_ids(copy["messages"])
        store.prune_files(db, share_id, wanted)
        missing = sorted(wanted - store.stored_file_ids(db, share_id) - _unkept_files.get(share_id, set()))
        if not missing or not _is_running(agent):
            return 0
        fetch = forward or _default_forward()
        kept = 0
        for file_id in missing:
            try:
                status_code, content, content_type, _headers = await asyncio.wait_for(
                    fetch(
                        user=None,
                        agent=agent,
                        method="GET",
                        subpath=f"api/files/{quote(file_id, safe='')}",
                        query_items=[("session_id", share.session_id)],
                        body=None,
                        return_response_headers=True,
                    ),
                    timeout=SYNC_READ_TIMEOUT_SECONDS,
                )
            except Exception:  # noqa: BLE001 - the pod going away mid-copy leaves the rest for the next read
                logger.info("Shared session %s: image %s could not be read for the copy", share.token, file_id, exc_info=True)
                break
            if status_code not in (200, 404):
                # The pod is unwell; what is left is tried again with the next read.
                logger.info("Shared session %s: runtime answered %s for image %s", share.token, status_code, file_id)
                break
            # The same rule as the live route: the bytes the runtime serves
            # must be a raster image, whatever the transcript declared.
            if status_code == 200 and is_inline_image_type(content_type) and store.save_file(db, share_id, file_id, content_type=content_type, content=content):
                kept += 1
            else:
                # Gone, not an image, or over the size limits: not asked for again.
                _remember_unkept(share_id, file_id)
        return kept
    except Exception:  # noqa: BLE001
        logger.warning("Images of share %s could not be copied", share_id, exc_info=True)
        return 0
    finally:
        if own:
            db.close()
        _mirroring.discard(share_id)


def _copy_images_in_background(share_id: Optional[str]) -> None:
    if not share_id or share_id in _mirroring:
        return
    try:
        task = asyncio.get_running_loop().create_task(copy_share_images(share_id))
    except RuntimeError:  # no running loop
        return
    _background.add(task)
    task.add_done_callback(_background.discard)


# --- reads made to keep the copy current -------------------------------------------


async def sync_share_copy(share_id: str, forward: Optional[Forwarder] = None, *, db: Optional[Session] = None) -> bool:
    """Read one shared session from its runtime now and store what was read, images included.

    True when the copy equals the session afterwards. A stopped or silent
    assistant leaves the copy as it was: nothing here starts a pod. Works
    in the caller's database session when given one, else in its own.
    """

    fetch = forward or _default_forward()
    own = db is None
    db = SessionLocal() if own else db
    images_to_copy = False
    try:
        share = db.get(SessionShare, share_id)
        agent = db.get(Agent, share.agent_id) if share is not None else None
        if share is None or agent is None or not _is_running(agent):
            return False
        token = str(share.token)
        try:
            result, images_to_copy = await asyncio.wait_for(_read_and_keep(share, agent, fetch), timeout=SYNC_READ_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            logger.info("Shared session %s: its runtime did not answer in time for the copy", token)
            return False
        _cache.put(token, result)
        synced = result["status"] == STATUS_OK and not result["stored"]
    except Exception:  # noqa: BLE001 - keeping the copy is never what fails the caller
        logger.warning("Copy of share %s could not be refreshed", share_id, exc_info=True)
        return False
    finally:
        if own:
            db.close()
    if synced and images_to_copy:
        await copy_share_images(share_id, fetch, db=None if own else db)
    return synced


async def sync_agent_share_copies(agent_id: str, forward: Optional[Forwarder] = None) -> int:
    """Refresh the copy of every shared session of one assistant; how many are current afterwards."""

    db = SessionLocal()
    try:
        share_ids = [str(share.id) for share in SessionShareRepository(db).list_by_agent(agent_id)]
    finally:
        db.close()
    if not share_ids:
        return 0
    gate = asyncio.Semaphore(SYNC_BEFORE_STOP_CONCURRENCY)

    async def one(share_id: str) -> bool:
        async with gate:
            return await sync_share_copy(share_id, forward)

    results = await asyncio.gather(*(one(share_id) for share_id in share_ids), return_exceptions=True)
    return sum(1 for result in results if result is True)


def _run_blocking(make_coroutine: Callable[[], Awaitable[Any]], *, timeout: float, what: str) -> Any:
    """Run a sync to its end from a thread that has no event loop (a threadpool route, a worker thread)."""

    async def bounded():
        return await asyncio.wait_for(make_coroutine(), timeout=timeout)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        logger.warning("%s: skipped, the caller is on the event loop", what)
        return None
    try:
        return asyncio.run(bounded())
    except asyncio.TimeoutError:
        logger.info("%s: gave up after %.0f s", what, timeout)
    except Exception:  # noqa: BLE001
        logger.warning("%s failed", what, exc_info=True)
    return None


def sync_share_copy_blocking(share_id: str, *, db: Optional[Session] = None, timeout: float = SYNC_READ_TIMEOUT_SECONDS) -> bool:
    """``sync_share_copy`` for a synchronous caller; False when the copy could not be brought up to date.

    ``timeout`` bounds the session read; the images that follow get as long
    again before the caller is let go.
    """

    return bool(_run_blocking(lambda: sync_share_copy(share_id, db=db), timeout=timeout * 2, what=f"Copy of share {share_id}"))


def sync_agent_share_copies_before_stop(agent) -> int:
    """Store the shared sessions of an assistant the Portal is about to stop, while its pod still answers.

    Called from the stop route and the idle worker, both synchronous. An
    assistant with no shares costs one query; one that is not running is
    left alone. Never raises: a copy that could not be refreshed keeps what
    the last turn left in it, and the stop goes ahead.
    """

    try:
        if not _is_running(agent):
            return 0
        agent_id = str(agent.id)
        with _session_of(agent) as db:
            if not SessionShareRepository(db).list_by_agent(agent_id):
                return 0
        return int(
            _run_blocking(
                lambda: sync_agent_share_copies(agent_id),
                timeout=SYNC_BEFORE_STOP_TIMEOUT_SECONDS,
                what=f"Copies of the shared sessions of assistant {agent_id}",
            )
            or 0
        )
    except Exception:  # noqa: BLE001
        logger.warning("Shared sessions of an assistant could not be stored before its stop", exc_info=True)
        return 0


def share_id_for_session(db: Session, agent_id: str, session_id: str) -> Optional[str]:
    """The share of a session, when it has one (what a runtime report is checked against)."""

    share = SessionShareRepository(db).get_by_agent_and_session(agent_id, session_id)
    return str(share.id) if share is not None else None


async def sync_share_copy_after_publish(share_id: str) -> bool:
    """The read that follows a runtime report about a shared session (a turn started or ended, a name arrived).

    Runs as a background task of the report's request. Reports come in
    bursts, so the read waits a moment and reports that arrive while it
    waits are covered by it.
    """

    if share_id in _pending_syncs:
        return False
    _pending_syncs.add(share_id)
    try:
        if SYNC_AFTER_PUBLISH_DELAY_SECONDS > 0:
            await asyncio.sleep(SYNC_AFTER_PUBLISH_DELAY_SECONDS)
    finally:
        _pending_syncs.discard(share_id)
    return await sync_share_copy(share_id)
