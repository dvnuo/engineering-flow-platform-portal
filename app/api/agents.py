import asyncio
import json
import logging
from datetime import datetime
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.i18n import N_
from app.services.work_visibility import VISIBILITY_PLATFORM, VISIBILITY_PUBLIC, can_see
from app.config import get_settings
from app.contracts.llm_catalog import COPILOT_PROVIDER
from app.contracts.runtime_type import (
    RUNTIME_TYPE_LABELS,
    InvalidRuntimeType,
    normalize_enabled_runtime_types,
    normalize_runtime_type,
    normalize_runtime_type_or_default,
    pick_enabled_runtime_type,
    require_enabled_runtime_type,
)
from app.db import get_db
from app.deps import get_current_user
from app.repositories.audit_repo import AuditRepository
from app.services.error_log_service import DEDUP_WINDOW_SECONDS as ERROR_DEDUP_WINDOW_SECONDS, record_error
from app.repositories.agent_repo import AgentRepository
from app.repositories.assistant_type_repo import AssistantTypeRepository
from app.repositories.runtime_profile_repo import RuntimeProfileRepository
from app.schemas.agent import (
    ALLOWED_AGENT_TYPES,
    AgentChatModelProfileResponse,
    AgentCreateRequest,
    AgentDeleteResponse,
    AgentResourcesResponse,
    AgentResponse,
    AgentStatusBatchResponse,
    AgentStatusResponse,
    AgentUpdateRequest,
)
from app.schemas.agent import SessionRunSettingsRequest, SessionRunSettingsResponse
from app.schemas.assistant_type import SimpleAgentCreateRequest
from app.schemas.runtime_profile import parse_runtime_profile_config_json
from app.services.agent_busy import profile_restart_pending
from app.services.agent_startup_status import startup_view
from app.services.k8s_service import K8sService
from app.services.inference_settings_service import resolve_agent_inference_profile
from app.services.model_catalog_service import current_catalog, ensure_catalog
from app.services.session_run_settings_service import load_session_run_settings, save_session_run_settings
from app.services.proxy_service import ProxyService
from app.services.runtime_profile_secret_service import RuntimeProfileSecretService
from app.services.runtime_status_cache import resource_reading_cache, runtime_status_cache
from app.services.runtime_profile_service import RuntimeProfileService
from app.repositories.session_share_repo import SessionShareRepository
from app.services.share_transcripts import invalidate_share_transcript, sync_agent_share_copies_before_stop
from app.utils.git_urls import normalize_git_repo_url
from app.utils.agent_responses import build_agent_response
from app.utils.naming import runtime_names
from app.utils.state_machine import can_transition, is_valid_status

router = APIRouter(prefix="/api/agents", tags=["agents"])
settings = get_settings()
logger = logging.getLogger(__name__)
DEFAULT_NATIVE_RUNTIME_TYPE = "native"
DEFAULT_RUNTIME_WORKSPACE_PATH = "/workspace"


@router.get("/defaults")
def get_agent_defaults(user=Depends(get_current_user)):
    """Get default configuration for agent creation."""
    enabled_runtime_types = _enabled_runtime_types()
    return {
        "image_repo": _native_runtime_image_repo(),
        "image_tag": _native_runtime_image_tag(),
        "git_image": settings.default_agent_git_image,
        "default_agent_settings_repo_url": normalize_git_repo_url(settings.default_agent_settings_repo_url),
        "default_agent_settings_branch": settings.default_agent_settings_branch,
        "default_agent_settings_repo_subdir": settings.default_agent_settings_repo_subdir,
        "default_skill_repo_url": normalize_git_repo_url(settings.default_skill_repo_url),
        "default_skill_branch": settings.default_skill_branch,
        "default_repo_url": normalize_git_repo_url(settings.default_skill_repo_url),
        "default_branch": settings.default_skill_branch,
        "disk_size_gi": settings.default_agent_disk_size_gi,
        "cpu": settings.default_agent_cpu,
        "memory": settings.default_agent_memory,
        "mount_path": DEFAULT_RUNTIME_WORKSPACE_PATH,
        "default_runtime_type": _default_runtime_type_for_defaults(),
        # Every supported marker stays in the matrix so an existing assistant
        # on a runtime this Portal no longer offers still displays correctly;
        # the create wizard only renders the ``enabled`` ones.
        "enabled_runtime_types": list(enabled_runtime_types),
        "runtime_types": [
            {
                "value": "native",
                "label": RUNTIME_TYPE_LABELS["native"],
                "image_repo": _native_runtime_image_repo(),
                "image_tag": _native_runtime_image_tag(),
                "default_mount_path": DEFAULT_RUNTIME_WORKSPACE_PATH,
                "enabled": "native" in enabled_runtime_types,
            },
            {
                "value": "opencode",
                "label": RUNTIME_TYPE_LABELS["opencode"],
                "image_repo": _opencode_runtime_image_repo(),
                "image_tag": _opencode_runtime_image_tag(),
                "default_mount_path": DEFAULT_RUNTIME_WORKSPACE_PATH,
                "enabled": "opencode" in enabled_runtime_types,
            },
        ],
    }


k8s_service = K8sService()
proxy_service = ProxyService()
runtime_profile_secret_service = RuntimeProfileSecretService(k8s_service=k8s_service)


def _can_read(agent, user) -> bool:
    return can_see(agent, user)


def _can_write(agent, user) -> bool:
    return user.role == "admin" or agent.owner_user_id == user.id


def _load_writable_agent(agent_id: str, user, db: Session):
    repo = AgentRepository(db)
    agent = repo.get_by_id(agent_id)
    if not agent:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("Agent not found"))
    if not _can_write(agent, user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=N_("Forbidden"))
    return repo, agent


def _record_assistant_failure(db: Session, agent, runtime, *, action: str) -> None:
    """A runtime status of failed goes to Administration > Errors with the assistant and its owner, committed with the agent row."""
    if getattr(runtime, "status", None) != "failed":
        return
    record_error(
        db,
        source="assistant",
        code=action,
        message=getattr(runtime, "message", None) or "Assistant runtime %s failed" % action,
        agent_id=agent.id,
        agent_name=getattr(agent, "name", None),
        user_id=getattr(agent, "owner_user_id", None),
        runtime_type=getattr(agent, "runtime_type", None),
        dedup_window_seconds=ERROR_DEDUP_WINDOW_SECONDS,
    )


def _forget_cached_readings(agent_id: str) -> None:
    """Drop what was read about an assistant before a lifecycle action.

    A refresh right after Stop must not report the "running" read a few seconds
    earlier, nor the memory in use of a pod that is going away.
    """
    runtime_status_cache.invalidate(agent_id)
    resource_reading_cache.invalidate(agent_id)


def _delete_agent(repo: AgentRepository, agent, user, db: Session):
    agent.status = "deleting"
    repo.save(agent)
    _forget_cached_readings(agent.id)

    runtime = k8s_service.delete_agent_runtime(agent)
    if runtime.status == "failed":
        agent.status = "failed"
        agent.last_error = runtime.message
        _record_assistant_failure(db, agent, runtime, action="delete")
        repo.save(agent)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=runtime.message or "Delete failed")

    # Share links die with the assistant (the row references it), and a viewer
    # who refreshes must not get the cached transcript back.
    for token in SessionShareRepository(db).delete_for_agent(agent.id):
        invalidate_share_transcript(token)
    repo.delete(agent)
    AuditRepository(db).create(
        action="delete_agent",
        target_type="agent",
        target_id=agent.id,
        user_id=user.id,
    )
    return {"ok": True}


def _validate_agent_type_or_422(agent_type: str | None) -> None:
    if agent_type is None:
        return
    if agent_type not in ALLOWED_AGENT_TYPES:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=N_("agent_type must be one of: workspace, specialist, task"))


def _default_agent_image() -> str:
    return _default_agent_image_for_runtime(DEFAULT_NATIVE_RUNTIME_TYPE)


def _normalize_runtime_type(value: str | None, *, allow_default: bool = False) -> str:
    try:
        if allow_default:
            return normalize_runtime_type_or_default(value)
        return normalize_runtime_type(value)
    except InvalidRuntimeType as exc:
        raise ValueError(str(exc)) from exc


def _enabled_runtime_types() -> tuple[str, ...]:
    return normalize_enabled_runtime_types(settings.enabled_runtime_types)


def _require_runtime_type_enabled_or_422(runtime_type: str | None) -> str:
    try:
        return require_enabled_runtime_type(runtime_type, _enabled_runtime_types())
    except InvalidRuntimeType as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


def _default_runtime_type_from_settings() -> str:
    """Runtime for a new agent that names none: DEFAULT_RUNTIME_TYPE when it is
    enabled, otherwise the first enabled marker. An invalid value still raises
    so create can report the misconfiguration."""
    raw = (settings.default_runtime_type or "").strip()
    preferred = _normalize_runtime_type(raw) if raw else DEFAULT_NATIVE_RUNTIME_TYPE
    return pick_enabled_runtime_type(preferred, _enabled_runtime_types())


def _default_runtime_type_for_defaults() -> str:
    try:
        return _default_runtime_type_from_settings()
    except ValueError:
        return pick_enabled_runtime_type(DEFAULT_NATIVE_RUNTIME_TYPE, _enabled_runtime_types())


def _native_runtime_image_repo() -> str:
    return (settings.default_agent_image_repo or "").strip()


def _native_runtime_image_tag() -> str:
    return (settings.default_agent_image_tag or "latest").strip() or "latest"


def _opencode_runtime_image_repo() -> str:
    return (settings.default_opencode_runtime_image_repo or "ghcr.io/dvnuo/efp-opencode-runtime").strip()


def _opencode_runtime_image_tag() -> str:
    return (settings.default_opencode_runtime_image_tag or "1.14.39").strip() or "1.14.39"


def _ensure_agent_profile_secrets(db: Session, agent) -> int | None:
    """Best-effort: make sure the Secret the pod env references exists before the
    pod (re)starts, so the EFP_PROFILE_CONFIG secretKeyRef always resolves.

    Returns the settings revision the pod will start with (None when unknown),
    for ``agent.profile_revision_applied``.
    """
    revision = None
    try:
        runtime_profile_secret_service.ensure_none_secret()
        if getattr(agent, "runtime_profile_id", None):
            profile = RuntimeProfileRepository(db).get_by_id(agent.runtime_profile_id)
            if profile:
                revision = profile.revision
                runtime_profile_secret_service.sync_profile_secret(profile, db)
    except Exception:
        logger.exception("failed to ensure runtime profile secret agent_id=%s", getattr(agent, "id", "-"))
    return revision


def _runtime_image_parts(runtime_type: str) -> tuple[str, str]:
    runtime_type = _normalize_runtime_type(runtime_type)
    if runtime_type == "opencode":
        return _opencode_runtime_image_repo(), _opencode_runtime_image_tag()
    return _native_runtime_image_repo(), _native_runtime_image_tag()


def _default_agent_image_for_runtime(runtime_type: str) -> str:
    repo, tag = _runtime_image_parts(runtime_type)
    return f"{repo}:{tag}"


def _resolve_create_skill_repo_url(payload: AgentCreateRequest) -> str | None:
    if "skill_repo_url" in payload.model_fields_set:
        return payload.skill_repo_url
    return normalize_git_repo_url(settings.default_skill_repo_url)


def _resolve_create_skill_branch(payload: AgentCreateRequest) -> str:
    branch = (payload.skill_branch or "").strip()
    return branch or settings.default_skill_branch or "master"


def _resolve_create_agent_settings_repo_url(payload: AgentCreateRequest) -> str | None:
    if "agent_settings_repo_url" in payload.model_fields_set:
        return payload.agent_settings_repo_url
    return normalize_git_repo_url(settings.default_agent_settings_repo_url)


def _resolve_create_agent_settings_branch(payload: AgentCreateRequest) -> str:
    branch = (payload.agent_settings_branch or "").strip()
    return branch or settings.default_agent_settings_branch or "master"


def _resolve_create_agent_settings_subdir(payload: AgentCreateRequest) -> str | None:
    if "agent_settings_subdir" in payload.model_fields_set:
        return payload.agent_settings_subdir
    subdir = (settings.default_agent_settings_repo_subdir or "").strip().strip("/")
    return subdir or None


def _resolve_create_runtime_type(payload: AgentCreateRequest) -> str:
    if "runtime_type" not in payload.model_fields_set:
        return _default_runtime_type_from_settings()
    return _normalize_runtime_type(payload.runtime_type)


def _resolve_create_image(payload: AgentCreateRequest, runtime_type: str) -> str:
    image = (payload.image or "").strip()
    return image or _default_agent_image_for_runtime(runtime_type)


def _default_mount_path_for_runtime(runtime_type: str) -> str:
    _normalize_runtime_type(runtime_type)
    return DEFAULT_RUNTIME_WORKSPACE_PATH


def _resolve_create_mount_path(payload: AgentCreateRequest, runtime_type: str) -> str:
    if "mount_path" in payload.model_fields_set and (payload.mount_path or "").strip():
        return payload.mount_path
    return _default_mount_path_for_runtime(runtime_type)


# An explicit "" carries the same meaning here as it does in the settings: no
# request for that resource. Only an omitted (or null) field takes the default.
def _resolve_create_cpu(payload: AgentCreateRequest) -> str | None:
    if payload.cpu is not None:
        return payload.cpu.strip() or None
    return (settings.default_agent_cpu or "").strip() or None


def _resolve_create_memory(payload: AgentCreateRequest) -> str | None:
    if payload.memory is not None:
        return payload.memory.strip() or None
    return (settings.default_agent_memory or "").strip() or None


def _normalize_runtime_type_update_change(agent, changes: dict) -> bool:
    if "runtime_type" not in changes:
        return False
    if changes["runtime_type"] is None:
        raise ValueError("runtime_type cannot be null")
    old_runtime_type = _normalize_runtime_type(getattr(agent, "runtime_type", None), allow_default=True)
    new_runtime_type = _normalize_runtime_type(changes["runtime_type"])
    if new_runtime_type == old_runtime_type:
        changes.pop("runtime_type", None)
        return False
    changes["runtime_type"] = new_runtime_type
    return True


def _maybe_add_mount_path_switch_for_runtime_change(agent, changes: dict) -> None:
    if "runtime_type" not in changes:
        return
    old_runtime_type = _normalize_runtime_type(getattr(agent, "runtime_type", None), allow_default=True)
    new_runtime_type = _normalize_runtime_type(changes.get("runtime_type"))
    if old_runtime_type == new_runtime_type:
        return
    current_mount = (getattr(agent, "mount_path", None) or "").strip()
    old_default_mounts = {_default_mount_path_for_runtime(old_runtime_type), ""}
    if old_runtime_type == "native":
        old_default_mounts.add("/root/.efp")
    if current_mount in old_default_mounts:
        changes["mount_path"] = _default_mount_path_for_runtime(new_runtime_type)



def _validate_runtime_type_or_422(runtime_type: str | None) -> None:
    if runtime_type is None:
        return
    try:
        _normalize_runtime_type(runtime_type)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@router.get("/mine", response_model=list[AgentResponse])
def list_mine(user=Depends(get_current_user), db: Session = Depends(get_db)):
    agents = AgentRepository(db).list_by_owner(user.id)
    return [build_agent_response(r) for r in agents]


@router.get("/public", response_model=list[AgentResponse])
def list_public(user=Depends(get_current_user), db: Session = Depends(get_db)):
    """The assistants shared with the caller: their group's public ones and the platform's."""
    agents = AgentRepository(db).list_public(user)
    return [build_agent_response(r) for r in agents]


def _refresh_agent_runtime_status(repo: AgentRepository, agent, *, use_cache: bool):
    """Read the runtime status, persist a change, and return the reading.

    The single-agent endpoint always goes live (a member is watching it start);
    the batch endpoint reads through the cache so a sidebar refresh across many
    open tabs does not turn into that many Kubernetes calls.
    """
    runtime = runtime_status_cache.get(agent.id) if use_cache else None
    if runtime is None:
        runtime = k8s_service.get_agent_runtime_status(agent)
        runtime_status_cache.put(agent.id, runtime)

    next_status = runtime.status if is_valid_status(runtime.status) else "failed"
    if agent.status != next_status or agent.last_error != runtime.message:
        agent.status = next_status
        agent.last_error = runtime.message
        _record_assistant_failure(repo.db, agent, runtime, action="status")
        repo.save(agent)
    return runtime


@router.get("/status", response_model=AgentStatusBatchResponse)
def list_agent_statuses(user=Depends(get_current_user), db: Session = Depends(get_db)):
    """Runtime status of every assistant the caller can see.

    Backs the sidebar's periodic refresh. Without it the sidebar only learned
    about idle auto-stop, evictions and crash loops on the next page load.
    """
    repo = AgentRepository(db)
    seen: dict[str, object] = {}
    for agent in [*repo.list_by_owner(user.id), *repo.list_public(user)]:
        seen.setdefault(agent.id, agent)

    profile_revisions: dict[str, int | None] = {}
    profile_repo = RuntimeProfileRepository(db)
    statuses = []
    for agent in seen.values():
        runtime = _refresh_agent_runtime_status(repo, agent, use_cache=True)
        restart_pending = False
        if _can_write(agent, user) and agent.runtime_profile_id:
            if agent.runtime_profile_id not in profile_revisions:
                profile = profile_repo.get_by_id(agent.runtime_profile_id)
                profile_revisions[agent.runtime_profile_id] = getattr(profile, "revision", None)
            restart_pending = profile_restart_pending(agent, profile_revisions[agent.runtime_profile_id])
        statuses.append(
            AgentStatusResponse(
                id=agent.id,
                status=agent.status,
                cpu_usage=runtime.cpu_usage,
                memory_usage=runtime.memory_usage,
                last_error=agent.last_error,
                startup=startup_view(agent.status, agent.last_error),
                settings_restart_pending=restart_pending,
            )
        )
    return AgentStatusBatchResponse(statuses=statuses)


@router.post("/simple", response_model=AgentResponse)
async def create_agent_simple(
    payload: SimpleAgentCreateRequest,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Create an assistant from an admin-curated type.

    Simple mode asks for a name and a type; everything the runtime needs comes
    from the type (engine, behavior branch, skill branch) or from Portal
    configuration (repository URLs) or from the member's own default profile.
    That is the whole point: someone who has never seen a branch name can still
    end up with a working assistant.
    """
    assistant_type = AssistantTypeRepository(db).get_by_id(payload.assistant_type_id)
    if not assistant_type or not assistant_type.is_active:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=N_("Assistant type not found or no longer offered"),
        )

    try:
        require_enabled_runtime_type(assistant_type.runtime_type, _enabled_runtime_types())
    except InvalidRuntimeType as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"Assistant type '{assistant_type.name}' uses the '{assistant_type.runtime_type}' engine, "
                "which this Portal does not currently offer for new assistants."
            ),
        ) from exc

    create_payload = AgentCreateRequest(
        name=payload.name,
        description=assistant_type.description,
        runtime_type=assistant_type.runtime_type,
        # Branch-only from the type; leaving the URLs unset makes the existing
        # resolvers fall back to the configured defaults.
        agent_settings_branch=assistant_type.agent_settings_branch,
        skill_branch=assistant_type.skill_branch,
    )
    return await create_agent(create_payload, user=user, db=db)


@router.post("", response_model=AgentResponse)
async def create_agent(payload: AgentCreateRequest, user=Depends(get_current_user), db: Session = Depends(get_db)):
    _validate_agent_type_or_422(payload.agent_type)
    # Every assistant uses its owner's connector settings.
    runtime_profile_id = RuntimeProfileService(db).get_or_create_for_user(user).id

    try:
        effective_runtime_type = _resolve_create_runtime_type(payload)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Invalid DEFAULT_RUNTIME_TYPE: {exc}",
        ) from exc
    if "runtime_type" in payload.model_fields_set:
        # An explicit choice must be one this Portal offers; an omitted one was
        # already resolved to an enabled marker above.
        _require_runtime_type_enabled_or_422(effective_runtime_type)
    effective_image = _resolve_create_image(payload, effective_runtime_type)
    effective_mount_path = _resolve_create_mount_path(payload, effective_runtime_type)
    effective_agent_settings_repo_url = _resolve_create_agent_settings_repo_url(payload)
    effective_agent_settings_branch = _resolve_create_agent_settings_branch(payload)
    effective_agent_settings_subdir = _resolve_create_agent_settings_subdir(payload)
    effective_skill_repo_url = _resolve_create_skill_repo_url(payload)
    effective_skill_branch = _resolve_create_skill_branch(payload)

    repo = AgentRepository(db)
    agent = repo.create(
        name=payload.name,
        description=payload.description,
        owner_user_id=user.id,
        visibility="private",
        status="creating",
        image=effective_image,
        runtime_type=effective_runtime_type,
        repo_url=None,
        branch=None,
        agent_settings_repo_url=effective_agent_settings_repo_url,
        agent_settings_branch=effective_agent_settings_branch,
        agent_settings_subdir=effective_agent_settings_subdir,
        skill_repo_url=effective_skill_repo_url,
        skill_branch=effective_skill_branch,
        cpu=_resolve_create_cpu(payload),
        memory=_resolve_create_memory(payload),
        agent_type=payload.agent_type,
        runtime_profile_id=runtime_profile_id,
        disk_size_gi=payload.disk_size_gi,
        mount_path=effective_mount_path,
        namespace=settings.agents_namespace,
        deployment_name="",
        service_name="",
        pvc_name="",
        endpoint_path="",
    )

    agent.deployment_name, agent.service_name, agent.pvc_name, agent.endpoint_path = runtime_names(agent.id)
    repo.save(agent)

    # The profile Secret must exist before the Deployment so the pod's
    # EFP_PROFILE_CONFIG secretKeyRef resolves on first start.
    applied_revision = _ensure_agent_profile_secrets(db, agent)
    runtime = k8s_service.create_agent_runtime(agent)
    agent.status = runtime.status
    agent.last_error = runtime.message
    _record_assistant_failure(db, agent, runtime, action="create")
    agent.profile_revision_applied = applied_revision
    repo.save(agent)

    AuditRepository(db).create(
        action="create_agent",
        target_type="agent",
        target_id=agent.id,
        user_id=user.id,
        details={
            "name": agent.name,
            "image": effective_image,
            "status": agent.status,
            "agent_settings_repo_url": effective_agent_settings_repo_url,
            "agent_settings_branch": effective_agent_settings_branch,
            "agent_settings_subdir": effective_agent_settings_subdir,
            "skill_repo_url": effective_skill_repo_url,
            "skill_branch": effective_skill_branch,
            "runtime_type": effective_runtime_type,
        },
    )

    return build_agent_response(agent)


@router.patch("/{agent_id}", response_model=AgentResponse)
async def update_agent(agent_id: str, payload: AgentUpdateRequest, user=Depends(get_current_user), db: Session = Depends(get_db)):
    repo, agent = _load_writable_agent(agent_id, user, db)

    changes = payload.model_dump(exclude_unset=True)
    changes.pop("repo_url", None)
    changes.pop("branch", None)

    if "disk_size_gi" in changes and changes["disk_size_gi"] is not None and changes["disk_size_gi"] < 1:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=N_("disk_size_gi must be >= 1"))
    if "agent_type" in changes:
        if changes["agent_type"] is None:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=N_("agent_type cannot be null"))
        _validate_agent_type_or_422(changes["agent_type"])
    if "runtime_type" in changes:
        if changes["runtime_type"] is None:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=N_("runtime_type cannot be null"))
        _validate_runtime_type_or_422(changes["runtime_type"])
        runtime_type_changed = _normalize_runtime_type_update_change(agent, changes)
        if runtime_type_changed:
            # Moving an assistant onto a runtime is the same policy question as
            # creating one there; keeping the current runtime is always allowed.
            _require_runtime_type_enabled_or_422(changes["runtime_type"])
        if runtime_type_changed and "image" not in changes:
            changes["image"] = _default_agent_image_for_runtime(changes["runtime_type"])
    _maybe_add_mount_path_switch_for_runtime_change(agent, changes)

    for field, value in changes.items():
        setattr(agent, field, value)

    repo.save(agent)

    skill_runtime_fields = {"skill_repo_url", "skill_branch"}
    if any(field in changes for field in skill_runtime_fields):
        # Skill assets are materialized by Kubernetes initContainers at Pod start.
        # Saving the same repo/branch after new commits land would otherwise leave
        # the Deployment Pod template unchanged, so the Pod would not restart and
        # skills-git-clone would not re-run. K8sService already maps this transient
        # attribute to the efp/skill-asset-version Pod template annotation.
        setattr(agent, "skill_asset_version", f"agent-skill-save-{uuid4()}")

    agent_settings_runtime_fields = {
        "agent_settings_repo_url",
        "agent_settings_branch",
        "agent_settings_subdir",
    }
    if any(field in changes for field in agent_settings_runtime_fields):
        setattr(agent, "agent_settings_asset_version", f"agent-settings-save-{uuid4()}")

    k8s_reprovision_fields = {
        "runtime_type",
        "image",
        "agent_settings_repo_url",
        "agent_settings_branch",
        "agent_settings_subdir",
        "skill_repo_url",
        "skill_branch",
        "mount_path",
        "cpu",
        "memory",
    }
    if any(field in changes for field in k8s_reprovision_fields):
        # The re-rendered pod template references the owner's settings Secret,
        # which may never have been written for a row created at startup.
        applied_revision = _ensure_agent_profile_secrets(db, agent)
        runtime = k8s_service.update_agent_runtime(agent)
        if runtime.status == "failed":
            agent.last_error = runtime.message
            _record_assistant_failure(db, agent, runtime, action="update")
            repo.save(agent)
        else:
            agent.last_error = None
            if (agent.status or "").lower() == "running":
                agent.profile_revision_applied = applied_revision
            repo.save(agent)

    AuditRepository(db).create(
        action="update_agent",
        target_type="agent",
        target_id=agent.id,
        user_id=user.id,
        details=changes,
    )
    return build_agent_response(agent)


@router.get("/{agent_id}", response_model=AgentResponse)
def get_agent(agent_id: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    agent = AgentRepository(db).get_by_id(agent_id)
    if not agent:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("Agent not found"))
    if not _can_read(agent, user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=N_("Forbidden"))
    return build_agent_response(agent)


@router.get("/{agent_id}/chat-model-profile", response_model=AgentChatModelProfileResponse)
async def get_agent_chat_model_profile(agent_id: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    agent = AgentRepository(db).get_by_id(agent_id)
    if not agent:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("Agent not found"))
    if not _can_read(agent, user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=N_("Forbidden"))

    profile = resolve_agent_inference_profile(db, agent)
    # One model list for everyone: the Portal-wide Copilot catalog (filled by
    # the first running Copilot assistant asked, kept across restarts), the
    # static table until a runtime has answered. Never per member or assistant.
    catalog = None
    if profile.provider == COPILOT_PROVIDER:
        before = current_catalog(db)
        catalog = await ensure_catalog(db, user=user, agent=agent, provider=profile.provider)
        if (catalog.source, catalog.fetched_at) != (before.source, before.fetched_at):
            # The list just arrived or was refreshed: the default context size
            # follows the model's window, so read the profile against it.
            profile = resolve_agent_inference_profile(db, agent)
    from_catalog = catalog is not None and catalog.source == "catalog"
    return AgentChatModelProfileResponse(
        runtime_profile_id=profile.runtime_profile_id or None,
        revision=profile.revision,
        runtime_type=profile.runtime_type,
        provider=profile.provider,
        current_model=profile.current_model,
        current_reasoning_effort=profile.current_reasoning_effort,
        current_max_context_tokens=profile.current_max_context_tokens,
        available_models=list(catalog.ids()) if from_catalog else list(profile.available_models),
        reasoning_efforts=list(profile.reasoning_efforts) if profile.supports_reasoning_effort else [],
        context_sizes=list(profile.context_sizes) if profile.supports_context_size else [],
        supports_reasoning_effort=profile.supports_reasoning_effort,
        supports_context_size=profile.supports_context_size,
        model_labels=catalog.labels() if from_catalog else {},
        model_context_windows=catalog.context_windows() if from_catalog else {},
        model_reasoning_efforts=catalog.reasoning_efforts() if from_catalog else {},
        models_source=catalog.source if catalog is not None else "static",
        models_fetched_at=catalog.fetched_at if from_catalog else None,
    )


@router.get("/{agent_id}/sessions/{session_id}/run-settings", response_model=SessionRunSettingsResponse)
def get_session_run_settings(agent_id: str, session_id: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    """The Run settings saved for one chat session (None = the assistant's default)."""

    agent = AgentRepository(db).get_by_id(agent_id)
    if not agent:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("Agent not found"))
    if not _can_read(agent, user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=N_("Forbidden"))
    stored = load_session_run_settings(db, agent_id, session_id)
    return SessionRunSettingsResponse(agent_id=agent_id, session_id=session_id, **stored)


@router.put("/{agent_id}/sessions/{session_id}/run-settings", response_model=SessionRunSettingsResponse)
def put_session_run_settings(
    agent_id: str,
    session_id: str,
    payload: SessionRunSettingsRequest,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Save the Run settings for one chat session.

    Anyone who may chat with the agent (its reader) may set them, since they
    are the same values a chat request carries; they are validated against
    the agent's current profile the same way.
    """

    agent = AgentRepository(db).get_by_id(agent_id)
    if not agent:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("Agent not found"))
    if not _can_read(agent, user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=N_("Forbidden"))
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id or len(normalized_session_id) > 255:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=N_("session_id is invalid"))
    try:
        stored = save_session_run_settings(db, agent, normalized_session_id, payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    return SessionRunSettingsResponse(agent_id=agent_id, session_id=normalized_session_id, **stored)


@router.post("/{agent_id}/start", response_model=AgentResponse)
async def start_agent(agent_id: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    repo, agent = _load_writable_agent(agent_id, user, db)

    if not can_transition(agent.status, "running"):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Cannot start agent from status '{agent.status}'")

    applied_revision = _ensure_agent_profile_secrets(db, agent)
    runtime = k8s_service.start_agent(agent)
    agent.status = runtime.status
    agent.last_error = runtime.message
    _record_assistant_failure(db, agent, runtime, action="start")
    agent.last_activity_at = datetime.utcnow()
    if runtime.status != "failed":
        agent.profile_revision_applied = applied_revision
    repo.save(agent)
    _forget_cached_readings(agent.id)
    AuditRepository(db).create("start_agent", "agent", agent.id, user.id)
    return build_agent_response(agent)


@router.post("/{agent_id}/stop", response_model=AgentResponse)
def stop_agent(agent_id: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    repo, agent = _load_writable_agent(agent_id, user, db)

    if not can_transition(agent.status, "stopped"):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Cannot stop agent from status '{agent.status}'")

    # Share links keep working while the assistant is stopped: store what its
    # shared sessions look like now, while the pod can still be asked.
    sync_agent_share_copies_before_stop(agent)
    runtime = k8s_service.stop_agent(agent)
    agent.status = runtime.status
    agent.last_error = runtime.message
    _record_assistant_failure(db, agent, runtime, action="stop")
    repo.save(agent)
    _forget_cached_readings(agent.id)
    AuditRepository(db).create("stop_agent", "agent", agent.id, user.id)
    return build_agent_response(agent)


@router.post("/{agent_id}/restart", response_model=AgentResponse)
async def restart_agent(agent_id: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    repo, agent = _load_writable_agent(agent_id, user, db)

    if not k8s_service.enabled:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=N_("Kubernetes integration is disabled; restart is unsupported in noop mode."),
        )

    restartable_statuses = {"running", "stopped", "failed"}
    if agent.status not in restartable_statuses:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot restart agent from status '{agent.status}'",
        )

    applied_revision = _ensure_agent_profile_secrets(db, agent)
    runtime = k8s_service.restart_agent(agent)
    if runtime.status == "failed":
        agent.last_error = runtime.message
        _record_assistant_failure(db, agent, runtime, action="restart")
        repo.save(agent)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=runtime.message or "Failed to restart agent runtime",
        )

    agent.status = "restarting"
    agent.last_error = runtime.message
    _record_assistant_failure(db, agent, runtime, action="restart")
    agent.last_activity_at = datetime.utcnow()
    agent.profile_revision_applied = applied_revision
    repo.save(agent)
    _forget_cached_readings(agent.id)
    AuditRepository(db).create("restart_agent", "agent", agent.id, user.id)
    return build_agent_response(agent)


@router.post("/{agent_id}/share", response_model=AgentResponse)
def share_agent(
    agent_id: str,
    scope: str = Query(default="group", pattern="^(group|platform)$"),
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Share the assistant with its owner's group, or (a system administrator) with every member."""
    repo, agent = _load_writable_agent(agent_id, user, db)
    if scope == "platform" and user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=N_("Only a system administrator can share an assistant with every group"))
    agent.visibility = VISIBILITY_PLATFORM if scope == "platform" else VISIBILITY_PUBLIC
    repo.save(agent)
    AuditRepository(db).create("share_agent", "agent", agent.id, user.id, {"visibility": agent.visibility})
    return build_agent_response(agent)


@router.post("/{agent_id}/unshare", response_model=AgentResponse)
def unshare_agent(agent_id: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    repo, agent = _load_writable_agent(agent_id, user, db)
    agent.visibility = "private"
    repo.save(agent)
    AuditRepository(db).create("unshare_agent", "agent", agent.id, user.id)
    return build_agent_response(agent)


@router.delete("/{agent_id}", response_model=AgentDeleteResponse)
def delete_agent(agent_id: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    repo, agent = _load_writable_agent(agent_id, user, db)
    return _delete_agent(repo, agent, user, db)


@router.post("/{agent_id}/delete-runtime", response_model=AgentDeleteResponse)
def delete_agent_runtime(agent_id: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    repo, agent = _load_writable_agent(agent_id, user, db)
    return _delete_agent(repo, agent, user, db)


async def _fetch_applied_profile_revision(agent) -> int | None:
    """Best-effort read of the revision the runtime actually booted with.

    Revisions only compare within one settings row: a pod that booted from
    another row (an assistant the single-settings migration moved) reports 0,
    so it still reads as "restart to apply".
    """
    try:
        status_code, content, _ = await asyncio.wait_for(
            proxy_service.forward(
                agent=agent,
                method="GET",
                subpath="ready",
                query_items=[],
                body=None,
                headers={},
            ),
            timeout=2.0,
        )
        if status_code != 200:
            return None
        data = json.loads(content.decode("utf-8"))
        booted_profile_id = data.get("runtime_profile_id")
        if booted_profile_id and str(booted_profile_id) != str(getattr(agent, "runtime_profile_id", "") or ""):
            return 0
        revision = data.get("revision")
        return int(revision) if revision is not None else None
    except Exception:
        return None


@router.get("/{agent_id}/status", response_model=AgentStatusResponse)
async def agent_status(agent_id: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    repo = AgentRepository(db)
    agent = repo.get_by_id(agent_id)
    if not agent:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("Agent not found"))
    if not _can_read(agent, user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=N_("Forbidden"))

    runtime = _refresh_agent_runtime_status(repo, agent, use_cache=False)

    desired_profile_revision = None
    if agent.runtime_profile_id:
        profile = RuntimeProfileRepository(db).get_by_id(agent.runtime_profile_id)
        desired_profile_revision = getattr(profile, "revision", None) if profile else None

    applied_profile_revision = None
    if agent.status == "running":
        applied_profile_revision = await _fetch_applied_profile_revision(agent)
        if applied_profile_revision is not None and agent.profile_revision_applied != applied_profile_revision:
            # The pod itself says what it booted with; trust it over the
            # Portal's record (a crash restart re-reads the Secret too).
            agent.profile_revision_applied = applied_profile_revision
            repo.save(agent)

    return AgentStatusResponse(
        id=agent.id,
        status=agent.status,
        cpu_usage=runtime.cpu_usage,
        memory_usage=runtime.memory_usage,
        last_error=agent.last_error,
        startup=startup_view(agent.status, agent.last_error),
        desired_profile_revision=desired_profile_revision,
        applied_profile_revision=applied_profile_revision,
        settings_restart_pending=_can_write(agent, user)
        and profile_restart_pending(agent, desired_profile_revision),
    )


@router.get("/{agent_id}/resources", response_model=AgentResourcesResponse)
def agent_resources(agent_id: str, user=Depends(get_current_user), db: Session = Depends(get_db)):
    """What the assistant's pod is allowed, what it is using, and why it last stopped.

    The panel's own request, made when a member opens an assistant's details,
    so the sidebar's status polling stays as cheap as it was. Read-only: it
    never changes the assistant's status, and a cluster that cannot answer
    (no metrics API, no pod) still returns what is known.
    """
    repo = AgentRepository(db)
    agent = repo.get_by_id(agent_id)
    if not agent:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("Agent not found"))
    if not _can_read(agent, user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=N_("Forbidden"))

    reading = resource_reading_cache.get(agent.id)
    if reading is None:
        reading = k8s_service.get_agent_resource_reading(agent)
        resource_reading_cache.put(agent.id, reading)
    return AgentResourcesResponse(id=agent.id, **reading)
