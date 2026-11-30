import json

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.i18n import N_
from app.db import get_db
from app.repositories.agent_repo import AgentRepository
from app.repositories.agent_session_metadata_repo import AgentSessionMetadataRepository
from app.schemas.agent_session_metadata import (
    AgentSessionMetadataResponse,
    AgentSessionMetadataUpsertRequest,
    SessionTitleUpdateRequest,
)
from app.security.internal_api import require_agent_trust_token
from app.services.session_context_preview import parse_metadata_json, serialize_agent_session_metadata_with_preview
from app.services.share_transcripts import share_id_for_session, sync_share_copy_after_publish

# Every route here is /api/internal/agents/{agent_id}/...: the caller has to be
# that assistant's runtime (app/security/internal_api.py).
router = APIRouter(tags=["internal-session-metadata"], dependencies=[Depends(require_agent_trust_token)])

def _metadata_json_keeping_the_title(repo: AgentSessionMetadataRepository, agent_id: str, session_id: str, metadata_json: str | None) -> str | None:
    """The metadata a full publish stores, with the session's published name carried over.

    A publish replaces the whole ``metadata_json`` column. The runtime sends
    ``session_title`` with it once the session is named, but the name can
    also arrive on its own (the title PATCH below) between two publishes, and
    a publish without the key means "unchanged", not "unnamed": the stored
    name stays until a publish carries another.
    """

    incoming = parse_metadata_json(metadata_json) if metadata_json else {}
    if not isinstance(incoming, dict):
        incoming = {}
    if isinstance(incoming.get("session_title"), str) and incoming["session_title"].strip():
        return metadata_json
    record = repo.get_by_agent_and_session(agent_id=agent_id, session_id=session_id, include_deleted=True)
    stored = parse_metadata_json(getattr(record, "metadata_json", None)) if record else {}
    title = stored.get("session_title") if isinstance(stored, dict) else None
    if not (isinstance(title, str) and title.strip()):
        return metadata_json
    incoming["session_title"] = title
    return json.dumps(incoming, ensure_ascii=False)


def _refresh_share_copy(background_tasks: BackgroundTasks, db: Session, agent_id: str, session_id: str) -> None:
    """A report about a shared session means it just changed: read it once the report is answered.

    The runtime reports when a turn starts, when it ends and when the
    session is named, which is every moment the transcript a share page
    shows can differ from the Portal's copy of it.
    """

    share_id = share_id_for_session(db, agent_id, session_id)
    if share_id is not None:
        background_tasks.add_task(sync_share_copy_after_publish, share_id)


@router.put("/api/internal/agents/{agent_id}/sessions/{session_id}/metadata", response_model=AgentSessionMetadataResponse)
def upsert_session_metadata(
    agent_id: str,
    session_id: str,
    payload: AgentSessionMetadataUpsertRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    agent = AgentRepository(db).get_by_id(agent_id)
    if not agent:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("Agent not found"))
    repo = AgentSessionMetadataRepository(db)
    fields = payload.model_dump()
    fields["metadata_json"] = _metadata_json_keeping_the_title(repo, agent_id, session_id, fields.get("metadata_json"))
    record = repo.upsert(agent_id=agent_id, session_id=session_id, **fields)
    _refresh_share_copy(background_tasks, db, agent_id, session_id)
    return AgentSessionMetadataResponse.model_validate(serialize_agent_session_metadata_with_preview(record))


@router.patch("/api/internal/agents/{agent_id}/sessions/{session_id}/title")
def update_session_title(
    agent_id: str,
    session_id: str,
    payload: SessionTitleUpdateRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """The runtime named (or renamed) a session: keep only ``session_title`` in the row's metadata.

    A full metadata publish replaces every column of the row, and the title
    arrives in the background with no run state to send alongside it, so the
    runtime sends it on its own. The Portal shows it where the live name cannot
    be read (a stopped pod): the sessions panel's metadata-only rows and the
    share page.
    """
    agent = AgentRepository(db).get_by_id(agent_id)
    if not agent:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("Agent not found"))
    title = str(payload.title or "").strip()
    if not title:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=N_("title required"))
    repo = AgentSessionMetadataRepository(db)
    record = repo.get_by_agent_and_session(agent_id=agent_id, session_id=session_id)
    metadata = parse_metadata_json(getattr(record, "metadata_json", None)) if record else {}
    metadata["session_title"] = title
    repo.upsert(agent_id=agent_id, session_id=session_id, metadata_json=json.dumps(metadata, ensure_ascii=False))
    _refresh_share_copy(background_tasks, db, agent_id, session_id)
    return {"success": True, "agent_id": agent_id, "session_id": session_id, "title": title}

@router.get("/api/internal/agents/{agent_id}/sessions/{session_id}/metadata", response_model=AgentSessionMetadataResponse)
def get_session_metadata(agent_id: str, session_id: str, include_deleted: bool = False, db: Session = Depends(get_db)):
    agent = AgentRepository(db).get_by_id(agent_id)
    if not agent:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("Agent not found"))
    record = AgentSessionMetadataRepository(db).get_by_agent_and_session(agent_id=agent_id, session_id=session_id, include_deleted=include_deleted)
    if not record:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("Session metadata not found"))
    return AgentSessionMetadataResponse.model_validate(serialize_agent_session_metadata_with_preview(record))

@router.get("/api/internal/agents/{agent_id}/sessions/metadata", response_model=list[AgentSessionMetadataResponse])
def list_session_metadata(agent_id: str, latest_event_state: str | None = None, current_task_id: str | None = None, include_deleted: bool = False, db: Session = Depends(get_db)):
    agent = AgentRepository(db).get_by_id(agent_id)
    if not agent:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("Agent not found"))
    records = AgentSessionMetadataRepository(db).list_by_agent(agent_id, latest_event_state=latest_event_state, current_task_id=current_task_id, include_deleted=include_deleted)
    return [AgentSessionMetadataResponse.model_validate(serialize_agent_session_metadata_with_preview(item)) for item in records]

@router.delete("/api/internal/agents/{agent_id}/sessions/{session_id}/metadata")
def delete_session_metadata(agent_id: str, session_id: str, db: Session = Depends(get_db)):
    agent = AgentRepository(db).get_by_id(agent_id)
    if not agent:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("Agent not found"))
    record, already_deleted = AgentSessionMetadataRepository(db).mark_deleted(agent_id=agent_id, session_id=session_id)
    return {
        "success": True,
        "agent_id": agent_id,
        "session_id": session_id,
        "deleted_at": record.deleted_at.isoformat() if record.deleted_at else None,
        "already_deleted": already_deleted,
    }
