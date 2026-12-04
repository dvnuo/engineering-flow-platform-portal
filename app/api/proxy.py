import asyncio
import inspect
import json
import logging
import re
import time
from pathlib import PurePosixPath
logger = logging.getLogger(__name__)
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response, WebSocket, WebSocketDisconnect, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask
import websockets

from app.i18n import N_
from app.services.work_visibility import can_see
from app.config import get_settings
from app.contracts.provider_projection import normalize_model_for_runtime
from app.db import get_db
from app.db import SessionLocal
from app.deps import get_current_user
from app.log_context import bind_log_context, generate_span_id, generate_trace_id, get_log_context, reset_log_context
from app.repositories.agent_repo import AgentRepository
from app.repositories.runtime_profile_repo import RuntimeProfileRepository
from app.services.agent_activity import touch_agent_activity
from app.repositories.user_repo import UserRepository
from app.repositories.user_allowlist_repo import UserAllowlistRepository
from app.services.auth_service import parse_session_token
from app.security.origin_guard import origin_guard_enabled
from app.security.request_origin import browser_request_is_same_origin, loggable_header
from app.security.session_cookie import read_session_token
from app.services.agent_trust import agent_trust_headers
from app.services.proxy_service import build_portal_user_metadata
from app.services.proxy_service import (
    ProxyService,
    build_portal_agent_headers,
    build_runtime_trace_headers,
    sanitize_header_value,
)
from app.services.agent_execution_registry import (
    ChatStreamExecutionObserver,
    finish_chat_response_best_effort,
    mark_execution_failed_best_effort,
    record_chat_started_best_effort,
)
from app.services.runtime_execution_context_service import RuntimeExecutionContextService
from app.services.inference_settings_service import (
    apply_inference_overrides_to_runtime_metadata,
    normalize_agent_inference_overrides,
)
from app.redaction import sanitize_exception_message
from app.schemas.runtime_profile import parse_runtime_profile_config_json
from app.services.runtime_profile_service import RuntimeProfileService
from app.services.session_run_settings_service import apply_session_run_settings
from app.services.locale_service import resolve_locale_for_request

router = APIRouter(tags=["proxy"])
proxy_service = ProxyService()
runtime_execution_context_service = RuntimeExecutionContextService()
settings = get_settings()


def _can_access(agent, user) -> bool:
    return can_see(agent, user)


def _can_write(agent, user) -> bool:
    return user.role == "admin" or agent.owner_user_id == user.id


def _requires_write_access(method: str, subpath: str) -> bool:
    normalized = (subpath or "").strip("/").lower()
    method_upper = method.upper()
    if normalized.startswith("api/server-files"):
        return True
    if normalized == "api/sessions" or normalized.startswith("api/sessions/"):
        return method_upper not in {"GET", "HEAD", "OPTIONS"}
    if normalized == "api/agent/system-prompt/config" or normalized.startswith("api/agent/system-prompt/"):
        return method_upper not in {"GET", "HEAD", "OPTIONS"}
    return False


def _is_removed_legacy_ssh_path(subpath: str) -> bool:
    normalized = (subpath or "").strip("/").lower()
    return normalized == "api/ssh" or normalized.startswith("api/ssh/")


def _is_removed_portal_managed_config_path(subpath: str) -> bool:
    normalized = (subpath or "").strip("/").lower()
    return normalized in {"api/config", "api/config/save"}


def _is_control_plane_only_runtime_path(subpath: str) -> bool:
    normalized = (subpath or "").strip("/").lower()
    return normalized == "api/internal" or normalized.startswith("api/internal/")


def _filter_proxy_query_items(query_items):
    return [(k, v) for k, v in query_items if k.lower() != "token"]


def _safe_download_filename(name: str, fallback: str = "download") -> str:
    candidate = str(name or "")
    candidate = candidate.replace("\r", "").replace("\n", "").replace("\t", "").replace("\x00", "")
    candidate = candidate.replace("/", "").replace("\\", "").replace('"', "'").strip()
    return candidate or fallback


def _attachment_content_disposition(filename: str) -> str:
    safe_filename = _safe_download_filename(filename, fallback="download")
    return f'attachment; filename="{safe_filename}"'


def _is_zip_content_type(content_type: str | None) -> bool:
    if not content_type:
        return False
    return "application/zip" in content_type.lower()


def _server_files_download_fallback_filename(query_items, content_type: str) -> str:
    paths = [value for key, value in query_items if key == "paths" and value]
    if not paths:
        single_path = next((value for key, value in query_items if key == "path" and value), "")
        if single_path:
            paths = [single_path]

    if len(paths) > 1:
        return "server-files-selection.zip"

    selected_path = paths[0] if paths else ""
    basename = PurePosixPath(selected_path).name if selected_path else ""

    if _is_zip_content_type(content_type):
        if basename:
            if not basename.lower().endswith(".zip"):
                basename = f"{basename}.zip"
        else:
            basename = "server-files.zip"
    elif not basename:
        basename = "server-files"

    return _safe_download_filename(basename, fallback="server-files.zip" if _is_zip_content_type(content_type) else "server-files")




_LOGGABLE_ID_UNSAFE_RE = re.compile(r"[^A-Za-z0-9._:-]")


def _loggable_id(value, fallback: str = "-") -> str:
    """Sanitize an identifier for a ``key=value`` log line.

    Only ids/sizes are ever logged from the chat path -- never bodies, chat
    content, auth headers or tokens. But session_id/request_id come straight
    from the client (chat JSON body, or ?session_id=/?request_id=), and merely
    stripping control characters still leaves spaces and '=' through: a value
    like ``sess-1 status=999 trace_id=forged`` would inject its own fields
    ahead of ours and poison trace correlation. So anything outside a
    conservative id charset becomes '_', and non-scalar JSON values (dict,
    list, ...) are dropped rather than rendered with their repr braces.
    """
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return fallback
    sanitized = _LOGGABLE_ID_UNSAFE_RE.sub("_", sanitize_header_value(value, max_length=128))
    return sanitized or fallback


def _is_direct_chat_execution_path(method: str, subpath: str) -> bool:
    normalized = (subpath or "").strip("/").lower()
    return method.upper() == "POST" and normalized in {"api/chat", "api/chat/stream"}


_USER_INPUT_RESPOND_RE = re.compile(r"^api/sessions/([^/]+)/(?:question|permission)/respond$", re.IGNORECASE)


def _user_input_respond_session_id(method: str, subpath: str) -> str | None:
    """The session an answer to a question or permission card belongs to.

    Such an answer resumes the parked chat turn, so its body gets the same
    server-owned metadata as a chat post (identity, runtime metadata, run
    settings, the connectors this tab may relay). The id keeps the case the
    URL had: session ids are not lower-cased like the path comparison.
    """
    if method.upper() != "POST":
        return None
    match = _USER_INPUT_RESPOND_RE.match((subpath or "").strip("/"))
    return match.group(1) if match else None


_SESSION_TURN_REQUEST_RE = re.compile(
    r"^api/sessions/([^/]+)/(?:messages/[^/]+/edit(?:/async)?|title/generate|compact)$",
    re.IGNORECASE,
)


def _session_turn_request_session_id(method: str, subpath: str) -> str | None:
    """The session of a request that has the runtime write member-visible text outside a chat post.

    Editing an earlier message regenerates the answer from it, and
    ``title/generate`` names the session with a model call. Both used to be
    forwarded untouched, so the regenerated turn ran without the chat post's
    server-owned metadata: no identity block and no reply language. They get
    the same enrichment as an answer to a card. Connectors still come only
    from a body's ``connectors`` hint; the edit form sends the same hint as
    a chat post, so the browser tool stays available to the regenerated turn.

    ``compact`` has the session's own model write the summary the assistant
    goes on working from. Without the runtime profile and the session's run
    settings the runtime has no provider for that call and can only stitch a
    summary together from the conversation's own sentences.
    """
    if method.upper() != "POST":
        return None
    match = _SESSION_TURN_REQUEST_RE.match((subpath or "").strip("/"))
    return match.group(1) if match else None


def _is_streaming_runtime_path(method: str, subpath: str) -> bool:
    normalized = (subpath or "").strip("/").lower()
    method_upper = method.upper()
    return (method_upper == "POST" and normalized == "api/chat/stream") or (
        method_upper == "GET" and normalized in {"api/events", "api/events/stream"}
    )


def _content_type_is_json(content_type: str | None) -> bool:
    return bool(content_type and "application/json" in content_type.lower())


def _select_streaming_response_headers(upstream_headers) -> dict[str, str]:
    allowed = {"content-type", "cache-control", "x-accel-buffering"}
    selected = {}
    for key in allowed:
        value = upstream_headers.get(key)
        if value:
            selected[key] = value
    return selected


# Types a browser would run scripts or styles from when shown inline. A chat
# attachment of one of these is always handed out as a download, so an
# uploaded page can never execute with the viewer's Portal session.
ACTIVE_MARKUP_CONTENT_TYPES = frozenset({
    "text/html",
    "application/xhtml+xml",
    "image/svg+xml",
    "application/xml",
    "text/xml",
})


def _harden_attachment_response_headers(content_type: str | None, upstream_headers) -> dict[str, str]:
    """Headers for a chat attachment served through the proxy.

    Keeps the runtime's Content-Disposition (inline for text, pdf, images;
    attachment on request), forces a download for active markup, and adds
    nosniff so a text/plain body is never promoted to HTML.
    """
    headers: dict[str, str] = {}
    for key, value in dict(upstream_headers or {}).items():
        if str(key).lower() == "content-disposition" and value:
            headers["Content-Disposition"] = str(value)
    base_type = str(content_type or "").split(";")[0].strip().lower()
    disposition = headers.get("Content-Disposition", "")
    if base_type in ACTIVE_MARKUP_CONTENT_TYPES and not disposition.lower().startswith("attachment"):
        params = disposition.split(";", 1)[1] if ";" in disposition else ' filename="download"'
        headers["Content-Disposition"] = "attachment;" + params
    headers["X-Content-Type-Options"] = "nosniff"
    return headers


def _select_download_response_headers(upstream_headers) -> dict[str, str]:
    # Downloads must keep the filename and length (browser progress), unlike
    # SSE which strips them.
    allowed = {
        "content-disposition",
        "content-type",
        "content-length",
        "content-range",
        "accept-ranges",
        "etag",
        "last-modified",
        "cache-control",
    }
    selected: dict[str, str] = {}
    for key in allowed:
        value = upstream_headers.get(key)
        if value:
            selected[key] = value
    return selected


def _websocket_connect_header_kwargs(headers: dict[str, str]) -> dict[str, dict[str, str]]:
    try:
        params = inspect.signature(websockets.connect).parameters
    except (TypeError, ValueError):
        return {"additional_headers": headers}

    if "additional_headers" in params:
        return {"additional_headers": headers}
    if "extra_headers" in params:
        return {"extra_headers": headers}
    return {"additional_headers": headers}


_CONNECTOR_CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# What the local bridge can be asked for on an assistant's behalf: the page
# names the ones switched on on the member's computer (CONNECTORS_CONTRACT
# section 2). Mobile recording is the Mobile testing panel's, never a tool.
_LOCAL_BRIDGE_PROTOCOL_VERSION = 2
_LOCAL_BRIDGE_CAPABILITIES = ("browser", "files", "terminal")
_LOCAL_BRIDGE_OS = ("windows", "darwin", "linux")
_LOCAL_BRIDGE_SHELL_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
_LOCAL_BRIDGE_MAX_PATH_CHARS = 400
_LOCAL_BRIDGE_MAX_FOLDERS = 32


def _local_bridge_path(value) -> str:
    """A path on the member's computer as the page reported it, or ``""``."""

    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text or len(text) > _LOCAL_BRIDGE_MAX_PATH_CHARS or any(ord(char) < 32 for char in text):
        return ""
    return text


def _local_bridge_computer(hint) -> dict:
    """What the page said about the member's computer, bounded.

    The values are the page's own reading of the bridge's ``/ping``: they tell
    the runtime how to address the computer (its system, the default shell,
    the folders the member authorised) and are kept as data. Anything that
    does not fit is dropped rather than repaired.
    """

    if not isinstance(hint, dict):
        return {}
    computer: dict = {}
    os_name = hint.get("os")
    if isinstance(os_name, str) and os_name in _LOCAL_BRIDGE_OS:
        computer["os"] = os_name
    shell = hint.get("shell")
    if isinstance(shell, str) and _LOCAL_BRIDGE_SHELL_RE.fullmatch(shell):
        computer["shell"] = shell
    home = _local_bridge_path(hint.get("home"))
    if home:
        computer["home"] = home
    folders = hint.get("folders")
    if isinstance(folders, list):
        kept: list[dict] = []
        for folder in folders:
            if len(kept) >= _LOCAL_BRIDGE_MAX_FOLDERS:
                break
            if not isinstance(folder, dict):
                continue
            path = _local_bridge_path(folder.get("path"))
            access = folder.get("access")
            if not path or access not in ("read", "write"):
                continue
            kept.append({"path": path, "access": access})
        computer["folders"] = kept
    return computer


def _local_bridge_hint(hint: dict) -> dict | None:
    """The local bridge's part of the injected entry, or ``None`` to omit it.

    A hint that speaks an older protocol, or names nothing an assistant can
    use, is treated like a connector the member has not enabled.
    """

    protocol_version = hint.get("protocol_version")
    if not isinstance(protocol_version, int) or isinstance(protocol_version, bool):
        return None
    if protocol_version < _LOCAL_BRIDGE_PROTOCOL_VERSION:
        return None
    requested = hint.get("capabilities")
    if not isinstance(requested, list):
        return None
    capabilities = [name for name in _LOCAL_BRIDGE_CAPABILITIES if name in requested]
    if not capabilities:
        return None
    return {
        "protocol_version": protocol_version,
        "capabilities": capabilities,
        "computer": _local_bridge_computer(hint.get("computer")),
    }


def _inject_connectors_metadata(payload: dict, db, user) -> dict:
    """Turn the page's ``connectors`` hint into server-trusted runtime metadata.

    The page may only *ask* for a connector; whether the member actually
    enabled it is decided here from ``user_connectors``. The runtime treats
    ``metadata.connectors`` like any other Portal-vouched metadata, so nothing
    from the request body is copied through unchecked (CONNECTORS_CONTRACT §2).
    What the local bridge may do is the member's to switch on, on their own
    computer: the page reports it, and it reaches the runtime bounded and as
    data, where it decides which tools an assistant is offered and never what
    the bridge allows.
    """

    requested = payload.pop("connectors", None)
    metadata = payload.get("metadata")
    if not isinstance(metadata, dict):
        return payload
    metadata.pop("connectors", None)
    # A flag of protocol 1; nothing reads it any more and a client must not
    # be able to plant it.
    metadata.pop("enable_browser_tool", None)
    if not isinstance(requested, dict) or not requested:
        return payload
    try:
        from app.services.connector_service import enabled_connectors_for_user

        enabled = enabled_connectors_for_user(db, getattr(user, "id", None))
    except Exception:
        logger.exception("connector lookup failed; chat continues without connectors")
        return payload

    injected: dict[str, dict] = {}
    for connector_type, hint in requested.items():
        if connector_type not in enabled or not isinstance(hint, dict):
            continue
        client_id = str(hint.get("client_id") or "").strip()
        if not _CONNECTOR_CLIENT_ID_RE.fullmatch(client_id):
            continue
        entry: dict = {"enabled": True, "client_id": client_id}
        if connector_type == "local_bridge":
            bridge = _local_bridge_hint(hint)
            if bridge is None:
                continue
            entry.update(bridge)
        else:
            protocol_version = hint.get("protocol_version")
            if not isinstance(protocol_version, int) or isinstance(protocol_version, bool):
                protocol_version = 1
            entry["protocol_version"] = protocol_version
        entry["config"] = dict(enabled.get(connector_type) or {})
        injected[connector_type] = entry
    if injected:
        metadata["connectors"] = injected
    return payload


def _enrich_chat_payload_with_runtime_metadata(
    payload: dict,
    runtime_metadata: dict,
    user,
    inference_overrides: dict | None = None,
    reply_language=None,
) -> dict:
    enriched = dict(payload)
    enriched.pop("metadata", None)
    enriched.pop("portal_user_id", None)
    enriched.pop("portal_user_name", None)

    # Identity is server-owned: whatever the browser put in the payload was
    # dropped above, and the signed-in member goes in as structured metadata so
    # the runtime can tell the model who "me" is (the CLI credentials belong to
    # a shared service account, not to the member). The member's reply
    # language rides along the same way (``reply_language`` is the request's
    # resolved locale), so a stale page cannot pick another member's language.
    runtime_metadata = dict(runtime_metadata) if isinstance(runtime_metadata, dict) else {}
    runtime_metadata.pop("portal_user", None)
    portal_user = build_portal_user_metadata(user, reply_language=reply_language)
    if portal_user:
        runtime_metadata["portal_user"] = portal_user

    if inference_overrides is None:
        enriched["metadata"] = runtime_metadata
        model_override = enriched.get("model_override")
        if isinstance(model_override, str) and model_override.strip():
            full_model = normalize_model_for_runtime(model_override.strip())
            if full_model:
                enriched["metadata"]["model"] = full_model
        return enriched
    inferred = dict(inference_overrides or {})
    model_override = enriched.get("model_override")
    if isinstance(model_override, str) and model_override.strip():
        inferred.setdefault("model", model_override.strip())
    reasoning_effort = enriched.get("reasoning_effort")
    if isinstance(reasoning_effort, str) and reasoning_effort.strip():
        inferred.setdefault("reasoning_effort", reasoning_effort.strip().lower())
    max_context_tokens = enriched.get("max_context_tokens")
    if isinstance(max_context_tokens, int) and not isinstance(max_context_tokens, bool):
        inferred.setdefault("max_context_tokens", max_context_tokens)
    enriched["metadata"] = apply_inference_overrides_to_runtime_metadata(runtime_metadata, inferred)
    return enriched


def _normalize_and_validate_model_override_for_agent(
    payload: dict,
    *,
    agent,
    db: Session,
) -> dict:
    normalized = dict(payload)
    if "model_override" not in normalized:
        return normalized
    override = normalized.get("model_override")
    if override is None:
        normalized.pop("model_override", None)
        return normalized
    if not isinstance(override, str):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=N_("model_override must be a string"))
    trimmed = override.strip()
    if not trimmed:
        normalized.pop("model_override", None)
        return normalized
    runtime_profile_id = str(getattr(agent, "runtime_profile_id", "") or "").strip()
    allowed = False
    if runtime_profile_id:
        profile = RuntimeProfileRepository(db).get_by_id(runtime_profile_id)
        if profile:
            parsed = parse_runtime_profile_config_json(profile.config_json, fallback_to_empty=True)
            llm = parsed.get("llm") if isinstance(parsed, dict) else {}
            if not isinstance(llm, dict):
                llm = {}
            provider = RuntimeProfileService.normalize_managed_llm_provider(llm.get("provider"))
            allowed = RuntimeProfileService.is_managed_model_allowed(provider, trimmed, db=db)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=N_("model_override is not allowed for the agent's current runtime profile provider"),
        )
    normalized["model_override"] = trimmed
    return normalized


def _normalize_and_validate_inference_overrides_for_agent(
    payload: dict,
    *,
    agent,
    db: Session,
) -> tuple[dict, dict]:
    normalized = dict(payload)
    raw_overrides = {
        "model_override": normalized.get("model_override") if "model_override" in normalized else normalized.get("model"),
        "reasoning_effort": normalized.get("reasoning_effort"),
        "max_context_tokens": normalized.get("max_context_tokens"),
    }
    try:
        overrides = normalize_agent_inference_overrides(db, agent, raw_overrides)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    if "model" in overrides:
        normalized["model_override"] = overrides["model"]
    else:
        normalized.pop("model_override", None)
    # An endpoint that reads ``model`` (the runtime's edit endpoint) must see
    # the validated value, never a raw one riding along next to a validated
    # ``model_override``.
    if "model" in normalized:
        if "model" in overrides:
            normalized["model"] = overrides["model"]
        else:
            normalized.pop("model")
    if "reasoning_effort" in overrides:
        normalized["reasoning_effort"] = overrides["reasoning_effort"]
    else:
        normalized.pop("reasoning_effort", None)
    if "max_context_tokens" in overrides:
        normalized["max_context_tokens"] = overrides["max_context_tokens"]
    else:
        normalized.pop("max_context_tokens", None)
    return normalized, overrides


@router.api_route("/a/{agent_id}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
@router.api_route("/a/{agent_id}/{subpath:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def proxy_agent(
    agent_id: str,
    request: Request,
    subpath: str = "",
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    agent = AgentRepository(db).get_by_id(agent_id)
    if not agent:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("Agent not found"))
    if not _can_access(agent, user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=N_("Forbidden"))
    if _is_removed_legacy_ssh_path(subpath):
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail=N_("Legacy SSH runtime endpoints have been removed"),
        )
    if _is_removed_portal_managed_config_path(subpath):
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail=N_("Runtime config endpoints are no longer exposed via Portal proxy. Use Runtime Profiles in Portal instead."),
        )
    if _is_control_plane_only_runtime_path(subpath):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=N_("Runtime internal endpoints are not exposed via the user-facing Portal proxy."),
        )
    if _requires_write_access(request.method, subpath) and not _can_write(agent, user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=N_("Forbidden"))
    if agent.status != "running":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=N_("Agent is not running"))
    touch_agent_activity(agent.id)

    try:
        forward_headers = {}
        content_type = request.headers.get("content-type")
        if content_type:
            forward_headers["content-type"] = content_type

        request_body = (await request.body()) or None
        is_direct_chat_execution = _is_direct_chat_execution_path(request.method, subpath)
        # An answer to a question or permission card resumes the parked chat
        # turn on a request of its own. It used to pass through untouched, so
        # the resumed run had none of the chat post's server-owned metadata --
        # in particular no `connectors`, hence no browser tool right after the
        # member agreed to an upload -- while any client `metadata` in the
        # body reached the runtime as if Portal had vouched for it. A message
        # edit (which regenerates the answer) and title generation are turns of
        # the same kind, so they get the same treatment.
        respond_session_id = _user_input_respond_session_id(request.method, subpath) or _session_turn_request_session_id(
            request.method, subpath
        )
        extra_headers = {
            **build_runtime_trace_headers(get_log_context()),
            **build_portal_agent_headers(user, agent),
        }

        chat_execution_id = None
        chat_session_id = _loggable_id(request.query_params.get("session_id"))
        chat_request_id = _loggable_id(request.query_params.get("request_id"))
        if (is_direct_chat_execution or respond_session_id) and request_body:
            if not _content_type_is_json(content_type):
                raise HTTPException(
                    status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                    detail=N_("Direct chat execution requires application/json content-type"),
                )
            try:
                parsed_payload = json.loads(request_body.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=N_("Invalid JSON payload")) from exc
            if not isinstance(parsed_payload, dict):
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=N_("JSON payload must be an object"))
            if respond_session_id and not parsed_payload.get("session_id"):
                # The runtime reads the session from the path; the id is here
                # for the session's run settings and the request log.
                parsed_payload["session_id"] = respond_session_id
            chat_session_id = _loggable_id(parsed_payload.get("session_id"), fallback=chat_session_id)
            chat_request_id = _loggable_id(parsed_payload.get("request_id"), fallback=chat_request_id)
            # The edit form names the composer's model as ``model`` where a chat
            # post says ``model_override``: either way it is the request's own
            # choice, so it counts as one before saved settings are considered.
            if "model" in parsed_payload and "model_override" not in parsed_payload:
                parsed_payload["model_override"] = parsed_payload["model"]
            # Run settings saved for the session stand in when the request names
            # none of its own (another tab, another device, a resumed run);
            # anything the request says wins.
            parsed_payload = apply_session_run_settings(db, agent, parsed_payload)
            parsed_payload, inference_overrides = _normalize_and_validate_inference_overrides_for_agent(
                parsed_payload,
                agent=agent,
                db=db,
            )
            runtime_metadata = runtime_execution_context_service.build_runtime_metadata(db, agent)
            parsed_payload = _enrich_chat_payload_with_runtime_metadata(
                parsed_payload,
                runtime_metadata,
                user,
                inference_overrides=inference_overrides,
                # The member's saved language, else the browser's: what the
                # runtime's "Reply language" prompt block is built from.
                reply_language=resolve_locale_for_request(request, user),
            )
            parsed_payload = _inject_connectors_metadata(parsed_payload, db, user)
            if is_direct_chat_execution:
                chat_execution = record_chat_started_best_effort(
                    db,
                    agent=agent,
                    user=user,
                    payload=parsed_payload,
                    execution_path=f"/{subpath.strip('/')}" if subpath else "/",
                )
                chat_execution_id = getattr(chat_execution, "id", None)
            request_body = json.dumps(parsed_payload).encode("utf-8")

        if _is_streaming_runtime_path(request.method, subpath):
            # Closed-over local: the request log contextvar is already reset by
            # the time the StreamingResponse body is drained, so anything read
            # from it in the callbacks below would render '-'.
            stream_trace_id = _loggable_id(get_log_context().get("trace_id"))
            stream_started_at = time.perf_counter()
            resolve_started_at = stream_started_at
            try:
                base = proxy_service.build_agent_base_url(agent).rstrip("/")
            except ValueError as exc:
                raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
            resolve_ms = round((time.perf_counter() - resolve_started_at) * 1000, 2)

            path = f"/{subpath.strip('/')}" if subpath else "/"
            upstream_url = f"{base}{path}"
            outbound_headers = proxy_service._build_outbound_headers(forward_headers, extra_headers)
            outbound_headers.update(agent_trust_headers(agent))
            client = httpx.AsyncClient(timeout=None)
            stream_cm = client.stream(
                method=request.method.upper(),
                url=upstream_url,
                params=_filter_proxy_query_items(request.query_params.multi_items()),
                content=request_body,
                headers=outbound_headers,
            )
            open_started_at = time.perf_counter()
            try:
                upstream_response = await stream_cm.__aenter__()
            except Exception as exc:
                await client.aclose()
                logger.warning(
                    "Runtime stream open failed agent_id=%s session_id=%s request_id=%s upstream_url=%s "
                    "resolve_ms=%s open_ms=%s exception_class=%s message=%s trace_id=%s",
                    agent_id,
                    chat_session_id,
                    chat_request_id,
                    upstream_url,
                    resolve_ms,
                    round((time.perf_counter() - open_started_at) * 1000, 2),
                    exc.__class__.__name__,
                    sanitize_exception_message(exc),
                    stream_trace_id,
                )
                mark_execution_failed_best_effort(
                    db,
                    execution_id=chat_execution_id,
                    error_code="chat_stream_upstream_open_failed",
                    error_message=sanitize_exception_message(exc),
                )
                raise
            open_ms = round((time.perf_counter() - open_started_at) * 1000, 2)

            closed = False
            ttfb_ms = None
            request_body_bytes = len(request_body or b"")
            stream_observer = ChatStreamExecutionObserver(chat_execution_id)

            async def _close_stream_resources() -> None:
                nonlocal closed
                if closed:
                    return
                closed = True
                try:
                    await stream_cm.__aexit__(None, None, None)
                finally:
                    try:
                        await client.aclose()
                    finally:
                        # ttfb_ms is THE number that shows whether the wait is
                        # the runtime's pre-LLM work rather than Portal.
                        logger.info(
                            "Runtime stream end agent_id=%s session_id=%s request_id=%s upstream_url=%s "
                            "status=%s request_body_bytes=%s resolve_ms=%s open_ms=%s ttfb_ms=%s total_ms=%s trace_id=%s",
                            agent_id,
                            chat_session_id,
                            chat_request_id,
                            upstream_url,
                            upstream_response.status_code,
                            request_body_bytes,
                            resolve_ms,
                            open_ms,
                            "-" if ttfb_ms is None else ttfb_ms,
                            round((time.perf_counter() - stream_started_at) * 1000, 2),
                            stream_trace_id,
                        )

            async def _iter_upstream_response():
                nonlocal ttfb_ms
                stream_error = None
                try:
                    async for chunk in upstream_response.aiter_raw():
                        if ttfb_ms is None:
                            ttfb_ms = round((time.perf_counter() - stream_started_at) * 1000, 2)
                        stream_observer.feed(chunk)
                        yield chunk
                except Exception as exc:
                    stream_error = sanitize_exception_message(exc)
                    raise
                finally:
                    stream_observer.finish(status_code=upstream_response.status_code, stream_error=stream_error)
                    await _close_stream_resources()

            stream_headers = _select_streaming_response_headers(upstream_response.headers)
            media_type = upstream_response.headers.get("content-type")
            return StreamingResponse(
                _iter_upstream_response(),
                status_code=upstream_response.status_code,
                media_type=media_type,
                headers=stream_headers,
                background=BackgroundTask(_close_stream_resources),
            )

        filtered_query_items = _filter_proxy_query_items(request.query_params.multi_items())
        normalized_subpath = (subpath or "").strip("/").lower()
        if request.method.upper() == "GET" and normalized_subpath == "api/server-files/download":
            # Stream the download instead of buffering the whole file/zip into
            # Portal memory (a large workspace download would otherwise spike
            # RSS on the shared control plane).
            try:
                base = proxy_service.build_agent_base_url(agent).rstrip("/")
            except ValueError as exc:
                raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

            download_path = f"/{subpath.strip('/')}" if subpath else "/"
            download_url = f"{base}{download_path}"
            outbound_headers = proxy_service._build_outbound_headers(forward_headers, extra_headers)
            outbound_headers.update(agent_trust_headers(agent))
            # A <video> element seeks with Range requests; the runtime's file
            # response answers them with 206, which passes straight through.
            for range_header in ("range", "if-range"):
                range_value = request.headers.get(range_header)
                if range_value:
                    outbound_headers[range_header.title()] = range_value
            download_client = httpx.AsyncClient(timeout=None)
            download_stream = download_client.stream(
                method="GET",
                url=download_url,
                params=filtered_query_items,
                headers=outbound_headers,
            )
            try:
                download_upstream = await download_stream.__aenter__()
            except Exception as exc:
                await download_client.aclose()
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=sanitize_exception_message(exc),
                ) from exc

            download_closed = False

            async def _close_download() -> None:
                nonlocal download_closed
                if download_closed:
                    return
                download_closed = True
                try:
                    await download_stream.__aexit__(None, None, None)
                finally:
                    await download_client.aclose()

            async def _iter_download():
                try:
                    async for chunk in download_upstream.aiter_raw():
                        yield chunk
                finally:
                    await _close_download()

            response_headers = _select_download_response_headers(download_upstream.headers)
            if download_upstream.status_code < 400 and not any(
                key.lower() == "content-disposition" for key in response_headers
            ):
                fallback_filename = _server_files_download_fallback_filename(
                    filtered_query_items, download_upstream.headers.get("content-type")
                )
                response_headers["Content-Disposition"] = _attachment_content_disposition(fallback_filename)
            return StreamingResponse(
                _iter_download(),
                status_code=download_upstream.status_code,
                media_type=download_upstream.headers.get("content-type"),
                headers=response_headers,
                background=BackgroundTask(_close_download),
            )

        # A chat attachment opened from the transcript keeps the runtime's
        # Content-Disposition (inline vs download, and the original name).
        passthrough_headers: dict[str, str] = {}
        wants_disposition = request.method.upper() == "GET" and normalized_subpath.startswith("api/files/")
        forwarded = await proxy_service.forward(
            agent=agent,
            method=request.method,
            subpath=subpath,
            query_items=filtered_query_items,
            body=request_body,
            headers=forward_headers,
            extra_headers=extra_headers,
            return_response_headers=wants_disposition,
        )
        if wants_disposition:
            # forward() already reduced the upstream headers to a sanitized
            # Content-Disposition (inline or attachment); harden it so markup
            # never renders under the Portal's origin whatever the runtime sent.
            status_code, content, content_type, upstream_headers = forwarded
            passthrough_headers = _harden_attachment_response_headers(content_type, upstream_headers)
        else:
            status_code, content, content_type = forwarded
        if is_direct_chat_execution:
            finish_chat_response_best_effort(
                db,
                execution_id=chat_execution_id,
                status_code=status_code,
                content=content,
            )
    except HTTPException:
        raise
    except Exception as exc:
        mark_execution_failed_best_effort(
            db,
            execution_id=locals().get("chat_execution_id"),
            error_code="chat_proxy_exception",
            error_message=sanitize_exception_message(exc),
        )
        logger.exception("Proxy error agent_id=%s method=%s subpath=%s", agent_id, request.method, subpath)
        safe_error = sanitize_exception_message(exc)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Proxy upstream failure: {safe_error}") from exc

    return Response(status_code=status_code, content=content, media_type=content_type, headers=passthrough_headers or None)


@router.websocket("/a/{agent_id}/api/events")
async def proxy_agent_events(agent_id: str, websocket: WebSocket):
    trace_id = generate_trace_id()
    context_token = bind_log_context(
        trace_id=trace_id,
        span_id=generate_span_id(),
        parent_span_id="-",
        portal_dispatch_id="-",
        portal_task_id="-",
        agent_id=agent_id,
        path=f"/a/{agent_id}/api/events",
    )
    try:
        # A browser sends the session cookie on a WebSocket handshake from any
        # page of the same site, a sibling subdomain's included, so a handshake
        # from anywhere but the Portal's own pages is refused before it is
        # accepted. The rule is the HTTP guard's (app/security/request_origin.py):
        # Sec-Fetch-Site decides when the handshake carries it, which a proxy
        # that replaces Host cannot confuse; without it the page's Origin is
        # compared with Host and BASE_URI; a client that sends neither is not
        # a browser page.
        ws_fetch_site = websocket.headers.get("sec-fetch-site")
        ws_origin = websocket.headers.get("origin")
        ws_host = websocket.headers.get("host")
        if origin_guard_enabled(settings) and not browser_request_is_same_origin(
            sec_fetch_site=ws_fetch_site,
            origin=ws_origin,
            host_header=ws_host,
            base_uri=settings.base_uri,
        ):
            # Origin and Host are what an operator needs to tell a hostile page
            # from a proxy that replaced Host while BASE_URI names another address.
            logger.warning(
                "Cross-site WebSocket handshake refused agent_id=%s sec_fetch_site=%s origin=%s host=%s",
                _loggable_id(agent_id),
                loggable_header(ws_fetch_site),
                loggable_header(ws_origin),
                loggable_header(ws_host),
            )
            await websocket.close(code=4403, reason="Cross-site request blocked")
            return

        db = SessionLocal()
        try:
            # Try cookie first, then query param
            token = read_session_token(websocket.cookies)
            if not token:
                # Check query parameter
                token = websocket.query_params.get("token")

            if not token:
                await websocket.close(code=4401, reason="Not authenticated")
                return

            user_id = parse_session_token(token)
            if not user_id:
                await websocket.close(code=4401, reason="Invalid session")
                return

            user = UserRepository(db).get_by_id(user_id)
            if not user:
                await websocket.close(code=4401, reason="User not found")
                return
            if not UserAllowlistRepository(db).get_active_by_username(user.username):
                await websocket.close(code=4401, reason="User is not allowlisted")
                return

            agent = AgentRepository(db).get_by_id(agent_id)
            if not agent:
                await websocket.close(code=4404, reason="Agent not found")
                return
            if not _can_access(agent, user):
                await websocket.close(code=4403, reason="Forbidden")
                return
            if agent.status != "running":
                await websocket.close(code=4409, reason="Agent is not running")
                return
            touch_agent_activity(agent.id)
        finally:
            db.close()

        try:
            base = proxy_service.build_agent_base_url(agent).rstrip("/")
        except ValueError:
            await websocket.close(code=1011, reason="Runtime URL unavailable")
            return

        await websocket.accept()

        if base.startswith("https://"):
            ws_base = "wss://" + base[len("https://") :]
        elif base.startswith("http://"):
            ws_base = "ws://" + base[len("http://") :]
        else:
            ws_base = base

        upstream_url = f"{ws_base}/api/events"
        query_items = _filter_proxy_query_items(websocket.query_params.multi_items())
        if query_items:
            upstream_url = f"{upstream_url}?{urlencode(query_items)}"

        try:
            upstream_headers = {
                **build_runtime_trace_headers(get_log_context()),
                **build_portal_agent_headers(user, agent),
                **agent_trust_headers(agent),
            }
            async with websockets.connect(
                upstream_url,
                **_websocket_connect_header_kwargs(upstream_headers),
            ) as upstream:
                async def client_to_upstream():
                    while True:
                        try:
                            message = await websocket.receive()
                        except WebSocketDisconnect:
                            break

                        msg_type = message.get("type")
                        if msg_type == "websocket.disconnect":
                            break

                        if message.get("text") is not None:
                            await upstream.send(message["text"])
                        elif message.get("bytes") is not None:
                            await upstream.send(message["bytes"])

                async def upstream_to_client():
                    async for message in upstream:
                        if isinstance(message, bytes):
                            await websocket.send_bytes(message)
                        else:
                            await websocket.send_text(message)

                upstream_task = asyncio.create_task(upstream_to_client())
                client_task = asyncio.create_task(client_to_upstream())
                done, pending = await asyncio.wait(
                    {upstream_task, client_task}, return_when=asyncio.FIRST_COMPLETED
                )
                for task in pending:
                    task.cancel()
                for task in done:
                    await task
        except Exception:
            await websocket.close(code=1011)
    finally:
        reset_log_context(context_token)
