"""A share link keeps working while its assistant is stopped: the Portal's copy of the shared session.

The copy is not a snapshot of the moment the session was shared. It is
rewritten whenever the Portal reads the session from the runtime: when the
share is made, when the runtime reports a turn, on every live view and
before the Portal stops the pod.
"""

import asyncio
from datetime import datetime, timedelta
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base, get_db
from app.deps import get_current_user
from app.models import Agent, SessionShare, SessionShareFile, SessionShareTranscript, User
from app.repositories.agent_repo import AgentRepository
from app.repositories.session_share_repo import SessionShareRepository
from app.services import share_transcript_store as store
from app.services.auth_service import hash_password

ROOT = Path(__file__).resolve().parents[1]

IMAGES = [
    {"file_id": "f-img", "name": "error.png", "content_type": "image/png", "type": "image"},
    {"file_id": "f-svg", "name": "diagram.svg", "content_type": "image/svg+xml", "type": "image"},
]


def _session(*turns, name="Release pipeline permissions", status="completed", attachments=None):
    """A runtime ``GET /api/sessions/{id}`` payload with one user/assistant pair per turn."""

    messages = []
    for index, (question, answer) in enumerate(turns):
        asked = {"id": f"u-{index}", "role": "user", "content": question}
        if index == 0 and attachments:
            asked["attachments"] = attachments
        messages.append(asked)
        messages.append({"id": f"a-{index}", "role": "assistant", "content": answer})
    return {"session_id": "chat-1", "name": name, "messages": messages, "metadata": {"last_runtime_status": status, "system_prompt": "hidden"}}


ONE_TURN = _session(("Why does the deploy stage fail?", "The jenkins user lacks the deploy role."))
TWO_TURNS = _session(
    ("Why does the deploy stage fail?", "The jenkins user lacks the deploy role."),
    ("How do I grant it?", "Add the role in the pipeline's permission matrix."),
)


def _agent(owner_id, status="running"):
    return Agent(
        name="Deploy helper",
        description="d",
        owner_user_id=owner_id,
        visibility="private",
        status=status,
        image="example/image:latest",
        cpu="500m",
        memory="1Gi",
        disk_size_gi=20,
        mount_path="/root/.efp",
        namespace="efp-agents",
        deployment_name="dep-1",
        service_name="svc-1",
        pvc_name="pvc-1",
        endpoint_path="/",
        agent_type="workspace",
    )


class FakeK8s:
    enabled = True

    def __init__(self, events):
        self.events = events

    def stop_agent(self, agent):
        self.events.append(("k8s", "stop"))
        return SimpleNamespace(status="stopped", message=None)


@pytest.fixture
def harness(monkeypatch):
    from app.main import app
    import app.api.agents as agents_api
    import app.api.session_shares as shares_api
    import app.share_pages as pages
    import app.services.session_share_service as service
    import app.services.share_transcripts as transcripts
    import app.web as web_module

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, class_=Session)
    Base.metadata.create_all(bind=engine)
    db = TestingSessionLocal()
    owner = User(username="owner", nickname="Jin", password_hash=hash_password("pw"), role="user", is_active=True)
    db.add(owner)
    db.commit()
    db.refresh(owner)
    agent = _agent(owner.id)
    db.add(agent)
    db.commit()
    db.refresh(agent)
    share = SessionShare(token="tok_anyone_123456789012345678901", agent_id=agent.id, session_id="chat-1", owner_user_id=owner.id, scope="anyone", title="Shared at share time")
    db.add(share)
    db.commit()
    db.refresh(share)

    monkeypatch.setattr(pages, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(transcripts, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(transcripts, "SYNC_AFTER_PUBLISH_DELAY_SECONDS", 0)
    # A live view copies missing images in a task of its own; the tests run
    # that copy themselves, so nothing is left racing the next request.
    wanted_images = []
    monkeypatch.setattr(transcripts, "_copy_images_in_background", wanted_images.append)
    transcripts.clear_share_transcripts()
    monkeypatch.setattr(web_module, "_session_user_access", lambda _request: (None, "missing_session"))
    settings = SimpleNamespace(base_uri="https://portal.example.com", session_share_anyone_enabled=True)
    monkeypatch.setattr(service, "get_settings", lambda: settings)
    monkeypatch.setattr(shares_api, "get_settings", lambda: settings)

    events = []
    runtime = {"status": 200, "payload": ONE_TURN, "raise": None, "files": {"f-img": (200, b"PNGDATA", "image/png", {})}}

    async def fake_forward(*, user, agent, method, subpath, query_items, body, headers=None, return_response_headers=False):
        events.append(("runtime", subpath))
        if runtime["raise"] is not None:
            raise runtime["raise"]
        if subpath.startswith("api/files/"):
            return runtime["files"].get(subpath.rsplit("/", 1)[1], (404, b"", "text/plain", {}))
        return runtime["status"], json.dumps(runtime["payload"]).encode("utf-8"), "application/json"

    monkeypatch.setattr(web_module, "_forward_runtime", fake_forward)
    monkeypatch.setattr(agents_api, "k8s_service", FakeK8s(events))

    def override_db():
        session = TestingSessionLocal()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: owner
    client = TestClient(app)
    try:
        yield SimpleNamespace(
            client=client, db=db, owner=owner, agent=agent, share=share, runtime=runtime, events=events,
            transcripts=transcripts, wanted_images=wanted_images, session_factory=TestingSessionLocal,
        )
    finally:
        app.dependency_overrides.clear()
        transcripts.clear_share_transcripts()
        db.close()


def _data(harness, share=None):
    response = harness.client.get(f"/share/{(share or harness.share).token}/data.json")
    assert response.status_code == 200, response.text
    return response.json()


def _stop(harness):
    harness.agent.status = "stopped"
    harness.db.commit()


def _next_read(harness, payload=None):
    """The session changed on the runtime and the 5 s read cache has run out."""

    if payload is not None:
        harness.runtime["payload"] = payload
    harness.transcripts._cache.clear()


def _runtime_calls(harness):
    return [subpath for kind, subpath in harness.events if kind == "runtime"]


def _count(harness, model, share=None):
    harness.db.expire_all()
    return harness.db.scalar(select(func.count()).select_from(model).where(model.share_id == (share or harness.share).id))


# --- the page while the assistant is stopped --------------------------------------


def test_a_live_view_stores_the_copy_and_a_stopped_assistant_serves_it(harness):
    live = _data(harness)
    assert live["status"] == "ok"
    assert live["stored"] is False
    assert live["stored_reason"] is None
    assert live["synced_at"] is None
    assert _count(harness, SessionShareTranscript) == 1

    _stop(harness)
    calls = len(harness.events)
    stored = _data(harness)
    assert stored["status"] == "ok"
    assert stored["stored"] is True
    assert stored["stored_reason"] == "assistant_stopped"
    assert stored["running"] is False
    assert stored["messages"] == live["messages"]
    assert stored["message_count"] == 2
    assert stored["title"] == "Release pipeline permissions"
    # Naive UTC in the database, an offset on the wire.
    assert datetime.fromisoformat(stored["synced_at"]).utcoffset() == timedelta(0)
    # The pod is not asked, and nothing starts it.
    assert len(harness.events) == calls
    # Only what viewers get is kept: no system prompt, no runtime metadata.
    harness.db.expire_all()
    row = harness.db.get(SessionShareTranscript, harness.share.id)
    assert "system_prompt" not in row.content_json
    assert "last_runtime_status" not in row.content_json
    assert row.message_count == 2


def test_the_copy_follows_the_session_it_is_not_a_snapshot(harness):
    assert _data(harness)["message_count"] == 2
    _next_read(harness, TWO_TURNS)
    assert _data(harness)["message_count"] == 4

    _stop(harness)
    stored = _data(harness)
    assert stored["stored"] is True
    assert [message["markdown"] for message in stored["messages"]][-1] == "Add the role in the pipeline's permission matrix."
    assert stored["message_count"] == 4

    # Started again, the page is live again and the copy follows the next turn.
    harness.agent.status = "running"
    harness.db.commit()
    three = _session(*[(m["content"], n["content"]) for m, n in zip(TWO_TURNS["messages"][::2], TWO_TURNS["messages"][1::2])], ("Thanks", "You are welcome."))
    _next_read(harness, three)
    live = _data(harness)
    assert live["stored"] is False
    assert live["message_count"] == 6
    _stop(harness)
    assert _data(harness)["message_count"] == 6


def test_without_a_copy_a_stopped_assistant_is_reported_as_before(harness):
    _stop(harness)
    data = _data(harness)
    assert data["status"] == "assistant_stopped"
    assert data["stored"] is False
    assert data["messages"] == []
    assert data["title"] == "Shared at share time"
    assert harness.events == []


def test_a_silent_runtime_falls_back_to_the_copy(harness):
    harness.runtime["raise"] = RuntimeError("connection refused to 10.0.0.12:8000")
    nothing = _data(harness)
    assert nothing["status"] == "runtime_unreachable"
    assert nothing["stored"] is False
    assert nothing["error"] == "The assistant did not answer."

    harness.runtime["raise"] = None
    _next_read(harness)
    assert _data(harness)["stored"] is False

    harness.runtime["raise"] = RuntimeError("connection refused to 10.0.0.12:8000")
    _next_read(harness)
    kept = _data(harness)
    assert kept["status"] == "ok"
    assert kept["stored"] is True
    assert kept["stored_reason"] == "runtime_unreachable"
    assert kept["message_count"] == 2
    assert kept["error"] is None

    # A pod that answers with an error is the same to the viewer.
    harness.runtime["raise"] = None
    harness.runtime["status"] = 500
    _next_read(harness)
    assert _data(harness)["stored_reason"] == "runtime_unreachable"


def test_a_pod_that_never_answers_does_not_hang_the_page(harness, monkeypatch):
    import app.web as web_module

    _data(harness)
    monkeypatch.setattr(harness.transcripts, "LIVE_READ_TIMEOUT_SECONDS", 0.05)

    async def hanging(**_kwargs):
        await asyncio.sleep(30)

    monkeypatch.setattr(web_module, "_forward_runtime", hanging)
    _next_read(harness)
    kept = _data(harness)
    assert kept["stored"] is True
    assert kept["stored_reason"] == "runtime_unreachable"
    assert kept["message_count"] == 2


def test_a_session_deleted_on_the_assistant_takes_its_copy_along(harness):
    _data(harness)
    assert _count(harness, SessionShareTranscript) == 1

    harness.runtime["status"] = 404
    _next_read(harness)
    gone = _data(harness)
    assert gone["status"] == "session_missing"
    assert gone["stored"] is False
    assert _count(harness, SessionShareTranscript) == 0

    # The copy does not bring a deleted session back once the pod stops.
    _stop(harness)
    assert _data(harness)["status"] == "assistant_stopped"


def test_revoking_a_share_or_deleting_its_assistant_removes_the_copy(harness):
    harness.runtime["payload"] = _session(("See the screenshot", "Got it."), attachments=IMAGES)
    assert asyncio.run(harness.transcripts.sync_share_copy(harness.share.id)) is True
    assert _count(harness, SessionShareTranscript) == 1
    assert _count(harness, SessionShareFile) == 1

    other = SessionShare(token="tok_other_1234567890123456789012", agent_id=harness.agent.id, session_id="chat-2", owner_user_id=harness.owner.id, scope="anyone")
    harness.db.add(other)
    harness.db.commit()
    harness.db.refresh(other)
    assert asyncio.run(harness.transcripts.sync_share_copy(other.id)) is True
    assert _count(harness, SessionShareTranscript, other) == 1

    share_id = harness.share.id
    assert harness.client.delete(f"/api/agents/{harness.agent.id}/sessions/chat-1/share").status_code == 204
    harness.db.expire_all()
    assert harness.db.scalar(select(func.count()).select_from(SessionShareTranscript).where(SessionShareTranscript.share_id == share_id)) == 0
    assert harness.db.scalar(select(func.count()).select_from(SessionShareFile).where(SessionShareFile.share_id == share_id)) == 0
    assert _count(harness, SessionShareTranscript, other) == 1

    harness.db.expire_all()
    assert len(SessionShareRepository(harness.db).delete_for_agent(harness.agent.id)) == 1
    assert harness.db.scalar(select(func.count()).select_from(SessionShareTranscript)) == 0
    assert harness.db.scalar(select(func.count()).select_from(SessionShareFile)) == 0


# --- images ------------------------------------------------------------------------


def test_images_are_copied_and_served_while_the_assistant_is_stopped(harness):
    harness.runtime["payload"] = _session(("See the screenshot", "Got it."), attachments=IMAGES)
    harness.runtime["files"]["f-svg"] = (200, b"<svg/>", "image/svg+xml", {})
    assert asyncio.run(harness.transcripts.sync_share_copy(harness.share.id)) is True
    harness.db.expire_all()
    # The raster image is kept; active markup is not even asked for, whatever
    # the session called it.
    assert store.stored_file_ids(harness.db, harness.share.id) == {"f-img"}
    assert "api/files/f-svg" not in _runtime_calls(harness)

    _stop(harness)
    calls = len(harness.events)
    image = harness.client.get(f"/share/{harness.share.token}/files/f-img")
    assert image.status_code == 200
    assert image.content == b"PNGDATA"
    assert image.headers["content-type"].startswith("image/png")
    assert image.headers["x-content-type-options"] == "nosniff"
    assert harness.client.get(f"/share/{harness.share.token}/files/f-svg").status_code == 404
    assert harness.client.get(f"/share/{harness.share.token}/files/not-in-transcript").status_code == 404
    assert len(harness.events) == calls


def test_a_kept_image_is_served_without_asking_the_pod(harness):
    harness.runtime["payload"] = _session(("See the screenshot", "Got it."), attachments=IMAGES)
    assert asyncio.run(harness.transcripts.sync_share_copy(harness.share.id)) is True
    _next_read(harness)
    before = _runtime_calls(harness).count("api/files/f-img")
    assert harness.client.get(f"/share/{harness.share.token}/files/f-img").content == b"PNGDATA"
    assert _runtime_calls(harness).count("api/files/f-img") == before


def test_a_live_view_asks_for_the_images_the_portal_does_not_hold(harness):
    harness.runtime["payload"] = _session(("See the screenshot", "Got it."), attachments=IMAGES)
    _data(harness)
    assert harness.wanted_images == [harness.share.id]
    assert asyncio.run(harness.transcripts.copy_share_images(harness.share.id)) == 1

    # Held now: the next view has nothing to ask for.
    harness.wanted_images.clear()
    _next_read(harness)
    _data(harness)
    assert harness.wanted_images == []
    assert _runtime_calls(harness).count("api/files/f-img") == 1


def test_what_the_runtime_serves_must_be_an_image_and_a_refusal_is_remembered(harness):
    harness.runtime["payload"] = _session(("See the screenshot", "Got it."), attachments=IMAGES)

    # A pod that is unwell is asked again with the next read.
    harness.runtime["files"]["f-img"] = (503, b"", "text/plain", {})
    _data(harness)
    assert asyncio.run(harness.transcripts.copy_share_images(harness.share.id)) == 0
    harness.wanted_images.clear()
    _next_read(harness)
    _data(harness)
    assert harness.wanted_images == [harness.share.id]

    # Markup served under an image's id is never kept, and not asked for twice.
    harness.runtime["files"]["f-img"] = (200, b"<html>", "text/html", {})
    assert asyncio.run(harness.transcripts.copy_share_images(harness.share.id)) == 0
    assert _count(harness, SessionShareFile) == 0
    asked = _runtime_calls(harness).count("api/files/f-img")
    harness.wanted_images.clear()
    _next_read(harness)
    _data(harness)
    assert harness.wanted_images == []
    assert asyncio.run(harness.transcripts.copy_share_images(harness.share.id)) == 0
    assert _runtime_calls(harness).count("api/files/f-img") == asked

    # Stopped, the page has the transcript and no picture for it.
    _stop(harness)
    assert _data(harness)["stored"] is True
    assert harness.client.get(f"/share/{harness.share.token}/files/f-img").status_code == 404


def test_an_image_the_session_no_longer_shows_is_removed(harness):
    harness.runtime["payload"] = _session(("See the screenshot", "Got it."), attachments=IMAGES)
    assert asyncio.run(harness.transcripts.sync_share_copy(harness.share.id)) is True
    assert _count(harness, SessionShareFile) == 1

    _next_read(harness, ONE_TURN)
    _data(harness)
    assert _count(harness, SessionShareFile) == 0


def test_image_limits(harness, monkeypatch):
    db = harness.db
    share_id = harness.share.id
    assert store.save_file(db, share_id, "empty", content_type="image/png", content=b"") is False
    monkeypatch.setattr(store, "MAX_IMAGE_BYTES", 8)
    assert store.save_file(db, share_id, "big", content_type="image/png", content=b"123456789") is False
    monkeypatch.setattr(store, "MAX_SHARE_IMAGE_BYTES", 12)
    assert store.save_file(db, share_id, "a", content_type="image/png", content=b"12345678") is True
    assert store.save_file(db, share_id, "b", content_type="image/png", content=b"12345678") is False
    assert store.save_file(db, share_id, "a", content_type="image/png", content=b"12345678") is True  # already held
    assert store.stored_file_ids(db, share_id) == {"a"}
    assert store.stored_file_bytes(db, share_id) == 8
    assert store.load_file(db, share_id, "a") == (b"12345678", "image/png")
    assert store.load_file(db, share_id, "b") is None
    # Nothing is kept for a share that is gone.
    assert store.save_file(db, "no-such-share", "a", content_type="image/png", content=b"1") is False


# --- the store ----------------------------------------------------------------------


def test_an_unchanged_copy_is_not_rewritten(harness):
    db = harness.db
    share_id = harness.share.id
    start = datetime(2026, 11, 29, 10, 0, 0)
    messages = [{"id": "u", "role": "user", "markdown": "hi"}]
    assert store.save_transcript(db, share_id, name="N", messages=messages, now=start) is True
    assert store.has_transcript(db, share_id) is True

    # The same content a few seconds later: no write at all.
    assert store.save_transcript(db, share_id, name="N", messages=messages, now=start + timedelta(seconds=30)) is False
    assert store.load_transcript(db, share_id)["synced_at"] == start
    # Still the same a while later: only the time it was last checked moves.
    later = start + timedelta(seconds=store.SYNC_TOUCH_SECONDS + 1)
    assert store.save_transcript(db, share_id, name="N", messages=messages, now=later) is False
    assert store.load_transcript(db, share_id)["synced_at"] == later

    # A new name or a new message replaces it.
    assert store.save_transcript(db, share_id, name="Renamed", messages=messages, now=later) is True
    assert store.load_transcript(db, share_id)["name"] == "Renamed"
    longer = messages + [{"id": "a", "role": "assistant", "markdown": "hello"}]
    assert store.save_transcript(db, share_id, name="Renamed", messages=longer, now=later) is True
    copy = store.load_transcript(db, share_id)
    assert copy["messages"] == longer
    assert db.get(SessionShareTranscript, share_id).message_count == 2

    assert store.save_transcript(db, "no-such-share", name="N", messages=messages) is False
    assert store.load_transcript(db, "no-such-share") is None
    store.drop_copy(db, share_id)
    assert store.has_transcript(db, share_id) is False
    assert store.load_transcript(db, share_id) is None


# --- when the copy is written -------------------------------------------------------


def test_sharing_a_session_stores_it_before_the_link_is_handed_out(harness):
    harness.runtime["payload"] = _session(("See the screenshot", "Got it."), attachments=IMAGES)
    created = harness.client.post(f"/api/agents/{harness.agent.id}/sessions/chat-9/share", json={"scope": "anyone"})
    assert created.status_code == 200, created.text
    assert _runtime_calls(harness) == ["api/sessions/chat-9", "api/files/f-img"]

    harness.db.expire_all()
    share = SessionShareRepository(harness.db).get_by_token(created.json()["token"])
    assert _count(harness, SessionShareTranscript, share) == 1
    assert store.stored_file_ids(harness.db, share.id) == {"f-img"}

    # Stopped a moment later, without anyone having opened the link: it opens.
    _stop(harness)
    stored = _data(harness, share)
    assert stored["stored"] is True
    assert stored["message_count"] == 2
    assert harness.client.get(f"/share/{share.token}/files/f-img").status_code == 200


def test_sharing_a_session_of_a_stopped_assistant_starts_nothing(harness):
    _stop(harness)
    created = harness.client.post(f"/api/agents/{harness.agent.id}/sessions/chat-9/share", json={"scope": "anyone"})
    assert created.status_code == 200, created.text
    assert harness.events == []
    harness.db.expire_all()
    share = SessionShareRepository(harness.db).get_by_token(created.json()["token"])
    assert _count(harness, SessionShareTranscript, share) == 0


def test_a_silent_assistant_does_not_fail_the_share(harness):
    harness.runtime["raise"] = RuntimeError("connection refused")
    created = harness.client.post(f"/api/agents/{harness.agent.id}/sessions/chat-9/share", json={"scope": "anyone"})
    assert created.status_code == 200, created.text
    assert created.json()["url"].startswith("https://portal.example.com/share/")


def test_a_share_from_before_the_copies_gets_one_when_it_is_saved_again(harness):
    assert _count(harness, SessionShareTranscript) == 0
    url = f"/api/agents/{harness.agent.id}/sessions/chat-1/share"
    assert harness.client.post(url, json={"scope": "members"}).status_code == 200
    assert _runtime_calls(harness) == ["api/sessions/chat-1"]
    assert _count(harness, SessionShareTranscript) == 1

    # It has its copy now: an audience change is not a reason to read the pod.
    assert harness.client.post(url, json={"scope": "anyone"}).status_code == 200
    assert _runtime_calls(harness) == ["api/sessions/chat-1"]


def test_a_runtime_report_about_a_shared_session_refreshes_its_copy(harness):
    base = f"/api/internal/agents/{harness.agent.id}/sessions"
    report = {"latest_event_type": "chat.completed", "latest_event_state": "success"}

    # A session nobody shared is not read.
    assert harness.client.put(f"{base}/chat-unshared/metadata", json=report).status_code == 200
    assert harness.events == []

    assert harness.client.put(f"{base}/chat-1/metadata", json=report).status_code == 200
    assert _runtime_calls(harness) == ["api/sessions/chat-1"]
    assert _count(harness, SessionShareTranscript) == 1

    # The next turn ends: the copy has it without anyone opening the link.
    harness.runtime["payload"] = TWO_TURNS
    assert harness.client.put(f"{base}/chat-1/metadata", json=report).status_code == 200
    _stop(harness)
    assert _data(harness)["message_count"] == 4


def test_a_new_session_name_refreshes_the_copy(harness):
    _data(harness)
    _next_read(harness, _session(("Why does the deploy stage fail?", "The jenkins user lacks the deploy role."), name="Deploy role for Jenkins"))
    response = harness.client.patch(f"/api/internal/agents/{harness.agent.id}/sessions/chat-1/title", json={"title": "Deploy role for Jenkins"})
    assert response.status_code == 200
    _stop(harness)
    assert _data(harness)["title"] == "Deploy role for Jenkins"


def test_stopping_an_assistant_stores_its_shared_sessions_first(harness):
    other = SessionShare(token="tok_other_1234567890123456789012", agent_id=harness.agent.id, session_id="chat-2", owner_user_id=harness.owner.id, scope="anyone")
    harness.db.add(other)
    harness.db.commit()
    harness.db.refresh(other)
    harness.runtime["payload"] = TWO_TURNS

    response = harness.client.post(f"/api/agents/{harness.agent.id}/stop")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "stopped"
    assert harness.events[-1] == ("k8s", "stop")
    assert sorted(_runtime_calls(harness)) == ["api/sessions/chat-1", "api/sessions/chat-2"]

    # Never opened while it ran, and still readable now.
    calls = len(harness.events)
    for share in (harness.share, other):
        stored = _data(harness, share)
        assert stored["stored"] is True
        assert stored["message_count"] == 4
    assert len(harness.events) == calls


def test_a_silent_pod_does_not_hold_up_the_stop(harness):
    _data(harness)
    harness.runtime["raise"] = RuntimeError("connection refused")
    response = harness.client.post(f"/api/agents/{harness.agent.id}/stop")
    assert response.status_code == 200, response.text
    assert harness.events[-1] == ("k8s", "stop")
    # What the last read left is still served.
    assert _data(harness)["message_count"] == 2


def test_the_idle_worker_stores_shared_sessions_before_it_stops_an_assistant(harness):
    from app.services.idle_agent_stop_worker import IdleAgentStopWorker

    worker = IdleAgentStopWorker()
    worker.k8s = FakeK8s(harness.events)
    assert worker._stop_idle_agent(harness.db, AgentRepository(harness.db), harness.agent) is True
    assert harness.events == [("runtime", "api/sessions/chat-1"), ("k8s", "stop")]
    assert _data(harness)["stored"] is True


def test_an_assistant_without_shares_is_stopped_without_being_asked(harness):
    SessionShareRepository(harness.db).delete_for_agent(harness.agent.id)
    assert harness.transcripts.sync_agent_share_copies_before_stop(harness.agent) == 0
    assert harness.events == []
    # Nor is one that is not running, shares or not.
    harness.db.add(SessionShare(token="tok_again_1234567890123456789012", agent_id=harness.agent.id, session_id="chat-1", owner_user_id=harness.owner.id, scope="anyone"))
    _stop(harness)
    assert harness.transcripts.sync_agent_share_copies_before_stop(harness.agent) == 0
    assert harness.events == []


def test_a_sync_asked_for_on_the_event_loop_is_skipped_not_run(harness):
    # The blocking helpers are for threads without a loop; on the loop they
    # would deadlock the server, so they decline.
    async def on_the_loop():
        return harness.transcripts.sync_share_copy_blocking(harness.share.id)

    assert asyncio.run(on_the_loop()) is False
    assert harness.events == []


# --- the page and the schema --------------------------------------------------------


def test_the_page_says_when_it_shows_the_saved_copy():
    html = (ROOT / "app" / "templates" / "share.html").read_text(encoding="utf-8")
    assert 'id="share-stored-notice"' in html
    assert html.index('id="share-stored-notice"') < html.index('id="share-transcript"')
    js = (ROOT / "app" / "static" / "js" / "share_view.js").read_text(encoding="utf-8")
    assert "function renderStoredNotice(data)" in js
    assert 't("Saved {time}", { time: formatTime(data.synced_at) })' in js
    assert 't("The assistant is not running.")' in js
    assert 't("The assistant is not answering right now.")' in js
    # The page keeps asking while it shows the copy, so it follows the session
    # again once the assistant runs.
    assert "state.data.running || state.data.stored" in js
    # An image the Portal holds no copy of shows as its name, not as a broken picture.
    assert 'image.addEventListener("error"' in js
    assert all(ord(ch) < 128 for ch in js)
    css = (ROOT / "app" / "static" / "css" / "share.css").read_text(encoding="utf-8")
    assert ".share-stored-notice {" in css


def test_the_migration_creates_both_tables(tmp_path, monkeypatch):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect

    from app.config import get_settings
    from app.services.schema_guard import REQUIRED_PORTAL_TABLES

    database_url = f"sqlite:///{tmp_path / 'copies.db'}"
    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    try:
        config = Config(str(ROOT / "alembic.ini"))
        config.set_main_option("sqlalchemy.url", database_url)
        command.upgrade(config, "head")
        engine = create_engine(database_url)
        try:
            inspector = inspect(engine)
            assert {"share_id", "content_hash", "content_json", "message_count", "synced_at"} == {c["name"] for c in inspector.get_columns("session_share_transcripts")}
            assert {"share_id", "file_id", "content_type", "size_bytes", "content", "created_at"} == {c["name"] for c in inspector.get_columns("session_share_files")}
            assert inspector.get_pk_constraint("session_share_files")["constrained_columns"] == ["share_id", "file_id"]
        finally:
            engine.dispose()
    finally:
        get_settings.cache_clear()
    assert "session_share_transcripts" in REQUIRED_PORTAL_TABLES
    assert "session_share_files" in REQUIRED_PORTAL_TABLES
    source = (ROOT / "alembic" / "versions" / "20261129_0050_session_share_stored_copies.py").read_text(encoding="utf-8")
    assert 'down_revision = "20261122_0049"' in source
