import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import Agent, AgentTask, AuditLog, User
from app.models.delegation_rule import DelegationRule
from app.repositories.agent_repo import AgentRepository
from app.services import idle_agent_stop_worker as worker_module
from app.services.idle_agent_stop_worker import IdleAgentStopWorker


def _session_factory():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, class_=Session)
    Base.metadata.create_all(bind=engine)
    return TestingSessionLocal


def _make_user(db):
    user = User(username="owner", password_hash="x", role="admin", is_active=True)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _make_agent(db, owner_id, *, name, status="running", last_activity_at=None, created_at=None):
    agent = Agent(
        name=name,
        owner_user_id=owner_id,
        visibility="private",
        status=status,
        image="example/image:latest",
        deployment_name=f"dep-{name}",
        service_name=f"svc-{name}",
        pvc_name=f"pvc-{name}",
        agent_type="workspace",
    )
    if created_at is not None:
        agent.created_at = created_at
    agent.last_activity_at = last_activity_at
    db.add(agent)
    db.commit()
    db.refresh(agent)
    return agent


class FakeK8s:
    enabled = True

    def __init__(self):
        self.stopped = []

    def stop_agent(self, agent):
        self.stopped.append(agent.id)
        return SimpleNamespace(status="stopped", message=None)


def _worker(TestingSessionLocal, monkeypatch, *, idle_after=259200, unverified_after=259200, batch_size=100, runtime=None):
    """A worker whose runtimes answer from ``runtime`` (assistant name -> activity payload).

    An assistant that is not in it has a runtime that cannot say, as one on an
    image from before the question existed.
    """
    worker = IdleAgentStopWorker()
    worker.settings = SimpleNamespace(
        agent_idle_stop_after_seconds=idle_after,
        agent_idle_stop_unverified_after_seconds=unverified_after,
        idle_agent_stop_worker_batch_size=batch_size,
    )
    worker.k8s = FakeK8s()
    worker.asked = []
    answers = runtime or {}

    def ask(agent):
        worker.asked.append(agent.name)
        return answers.get(agent.name)

    worker._ask_runtime = ask
    monkeypatch.setattr("app.services.idle_agent_stop_worker.SessionLocal", TestingSessionLocal)
    monkeypatch.setattr("app.services.idle_agent_stop_worker.sync_agent_share_copies_before_stop", lambda _agent: 0)
    return worker


def _seed(TestingSessionLocal, *agents, rules=()):
    """Create the assistants (keyword sets for ``_make_agent``) and rules; return ids by name."""
    db = TestingSessionLocal()
    try:
        user = _make_user(db)
        ids = {spec["name"]: _make_agent(db, user.id, **spec).id for spec in agents}
        for target, enabled, state in rules:
            db.add(DelegationRule(
                name=f"rule-{target}", enabled=enabled, source_type="github", trigger_type="pull_request",
                target_agent_id=ids[target], task_type="agent_async_task", state_json=json.dumps(state),
            ))
        db.commit()
        return ids
    finally:
        db.close()


def _agent_row(TestingSessionLocal, agent_id):
    db = TestingSessionLocal()
    try:
        agent = db.get(Agent, agent_id)
        return SimpleNamespace(status=agent.status, last_activity_at=agent.last_activity_at)
    finally:
        db.close()


def test_stops_idle_running_agent_but_not_recent_or_stopped(monkeypatch):
    TestingSessionLocal = _session_factory()
    db = TestingSessionLocal()
    now = datetime.utcnow()
    try:
        user = _make_user(db)
        idle = _make_agent(db, user.id, name="idle", last_activity_at=now - timedelta(days=5))
        recent = _make_agent(db, user.id, name="recent", last_activity_at=now - timedelta(hours=1))
        already = _make_agent(db, user.id, name="already", status="stopped",
                              last_activity_at=now - timedelta(days=10))
        idle_id, recent_id, already_id = idle.id, recent.id, already.id
    finally:
        db.close()

    worker = _worker(TestingSessionLocal, monkeypatch)
    stopped = worker.run_once()

    assert stopped == 1
    assert worker.k8s.stopped == [idle_id]
    db = TestingSessionLocal()
    try:
        assert db.get(Agent, idle_id).status == "stopped"
        assert db.get(Agent, recent_id).status == "running"
        assert db.get(Agent, already_id).status == "stopped"  # untouched
    finally:
        db.close()


def test_does_not_stop_idle_agent_with_active_task(monkeypatch):
    TestingSessionLocal = _session_factory()
    db = TestingSessionLocal()
    now = datetime.utcnow()
    try:
        user = _make_user(db)
        busy = _make_agent(db, user.id, name="busy", last_activity_at=now - timedelta(days=5))
        db.add(AgentTask(
            assignee_agent_id=busy.id, owner_user_id=user.id, source="portal",
            task_type="agent_async_task", input_payload_json="{}", status="running", retry_count=0,
        ))
        db.commit()
        busy_id = busy.id
    finally:
        db.close()

    worker = _worker(TestingSessionLocal, monkeypatch)
    stopped = worker.run_once()

    assert stopped == 0
    assert worker.k8s.stopped == []
    db = TestingSessionLocal()
    try:
        assert db.get(Agent, busy_id).status == "running"
    finally:
        db.close()


def test_null_last_activity_falls_back_to_created_at(monkeypatch):
    TestingSessionLocal = _session_factory()
    db = TestingSessionLocal()
    now = datetime.utcnow()
    try:
        user = _make_user(db)
        old = _make_agent(db, user.id, name="old", last_activity_at=None,
                          created_at=now - timedelta(days=5))
        fresh = _make_agent(db, user.id, name="fresh", last_activity_at=None,
                            created_at=now - timedelta(minutes=1))
        old_id, fresh_id = old.id, fresh.id
    finally:
        db.close()

    worker = _worker(TestingSessionLocal, monkeypatch)
    worker.run_once()

    assert worker.k8s.stopped == [old_id]
    db = TestingSessionLocal()
    try:
        assert db.get(Agent, old_id).status == "stopped"
        assert db.get(Agent, fresh_id).status == "running"
    finally:
        db.close()


def test_noop_when_k8s_disabled_or_threshold_nonpositive(monkeypatch):
    TestingSessionLocal = _session_factory()
    db = TestingSessionLocal()
    try:
        user = _make_user(db)
        _make_agent(db, user.id, name="idle", last_activity_at=datetime.utcnow() - timedelta(days=9))
    finally:
        db.close()

    # k8s disabled -> no-op
    worker = _worker(TestingSessionLocal, monkeypatch)
    worker.k8s.enabled = False
    assert worker.run_once() == 0
    assert worker.k8s.stopped == []

    # threshold <= 0 -> no-op (feature effectively off)
    worker2 = _worker(TestingSessionLocal, monkeypatch, idle_after=0)
    assert worker2.run_once() == 0
    assert worker2.k8s.stopped == []


def test_worker_uses_safe_defaults_for_missing_settings():
    worker = IdleAgentStopWorker()
    worker.settings = SimpleNamespace()
    assert worker._interval_seconds() == 600
    assert worker._batch_size() == 100
    assert worker._idle_after_seconds() == 3600
    assert worker._unverified_idle_after_seconds() == 259200


def test_the_unverified_threshold_is_never_the_shorter_one():
    worker = IdleAgentStopWorker()
    worker.settings = SimpleNamespace(agent_idle_stop_after_seconds=7200, agent_idle_stop_unverified_after_seconds=600)
    assert worker._unverified_idle_after_seconds() == 7200


# --- the runtime's own account ---------------------------------------------------


def test_an_assistant_whose_runtime_is_busy_is_left_running_and_its_idle_time_restarts(monkeypatch):
    TestingSessionLocal = _session_factory()
    now = datetime.utcnow()
    # No traffic for five hours: the member closed the browser and the turn runs on.
    ids = _seed(TestingSessionLocal, {"name": "working", "last_activity_at": now - timedelta(hours=5)})
    worker = _worker(
        TestingSessionLocal, monkeypatch, idle_after=3600,
        runtime={"working": {"busy": True, "chat_runs": 1, "tasks": 0, "idle_seconds": 0}},
    )

    assert worker.run_once() == 0
    assert worker.k8s.stopped == []
    row = _agent_row(TestingSessionLocal, ids["working"])
    assert row.status == "running"
    assert now - timedelta(seconds=5) <= row.last_activity_at <= datetime.utcnow()
    # It is not a candidate again until the threshold has passed since then.
    assert worker.run_once() == 0
    assert worker.asked == ["working"]


def test_an_assistant_whose_runtime_has_had_nothing_to_do_is_stopped(monkeypatch):
    TestingSessionLocal = _session_factory()
    now = datetime.utcnow()
    ids = _seed(TestingSessionLocal, {"name": "quiet", "last_activity_at": now - timedelta(hours=2)})
    worker = _worker(
        TestingSessionLocal, monkeypatch, idle_after=3600,
        runtime={"quiet": {"busy": False, "chat_runs": 0, "tasks": 0, "idle_seconds": 7100.0}},
    )

    assert worker.run_once() == 1
    assert worker.k8s.stopped == [ids["quiet"]]
    assert _agent_row(TestingSessionLocal, ids["quiet"]).status == "stopped"
    db = TestingSessionLocal()
    try:
        audit = db.scalars(select(AuditLog).where(AuditLog.action == "auto_stop_agent")).one()
        assert json.loads(audit.details_json) == {"reason": "idle", "runtime_confirmed": True}
    finally:
        db.close()


def test_idle_time_counts_from_the_end_of_the_last_work_not_from_the_last_request(monkeypatch):
    TestingSessionLocal = _session_factory()
    now = datetime.utcnow()
    # Asked for three hours ago; the turn it started ended ten minutes ago.
    ids = _seed(TestingSessionLocal, {"name": "just-done", "last_activity_at": now - timedelta(hours=3)})
    worker = _worker(
        TestingSessionLocal, monkeypatch, idle_after=3600,
        runtime={"just-done": {"busy": False, "idle_seconds": 600}},
    )

    assert worker.run_once() == 0
    assert worker.k8s.stopped == []
    row = _agent_row(TestingSessionLocal, ids["just-done"])
    assert row.status == "running"
    assert abs((row.last_activity_at - (now - timedelta(seconds=600))).total_seconds()) < 5


def test_an_idle_answer_without_a_usable_idle_time_still_counts_as_not_busy(monkeypatch):
    TestingSessionLocal = _session_factory()
    now = datetime.utcnow()
    ids = _seed(
        TestingSessionLocal,
        {"name": "no-number", "last_activity_at": now - timedelta(hours=2)},
        {"name": "negative", "last_activity_at": now - timedelta(hours=2)},
    )
    worker = _worker(
        TestingSessionLocal, monkeypatch, idle_after=3600,
        runtime={"no-number": {"busy": False}, "negative": {"busy": False, "idle_seconds": -5}},
    )

    assert worker.run_once() == 2
    assert sorted(worker.k8s.stopped) == sorted(ids.values())


def test_a_runtime_that_cannot_say_is_only_stopped_after_the_long_threshold(monkeypatch):
    TestingSessionLocal = _session_factory()
    now = datetime.utcnow()
    ids = _seed(
        TestingSessionLocal,
        {"name": "old-image", "last_activity_at": now - timedelta(hours=5)},
        {"name": "old-image-days", "last_activity_at": now - timedelta(days=4)},
    )
    worker = _worker(TestingSessionLocal, monkeypatch, idle_after=3600, unverified_after=259200)

    assert worker.run_once() == 1
    assert worker.k8s.stopped == [ids["old-image-days"]]
    assert _agent_row(TestingSessionLocal, ids["old-image"]).status == "running"
    db = TestingSessionLocal()
    try:
        audit = db.scalars(select(AuditLog).where(AuditLog.action == "auto_stop_agent")).one()
        assert json.loads(audit.details_json) == {"reason": "idle", "runtime_confirmed": False}
    finally:
        db.close()

    # The one that could not say is not asked again on every pass.
    assert worker.asked == ["old-image-days", "old-image"]
    assert worker.run_once() == 0
    assert worker.asked == ["old-image-days", "old-image"]
    # ... and is asked again once that hour has passed.
    worker._unverified_until[ids["old-image"]] = 0.0
    assert worker.run_once() == 0
    assert worker.asked == ["old-image-days", "old-image", "old-image"]


def test_an_assistant_an_enabled_rule_dispatches_to_is_never_stopped_for_being_idle(monkeypatch):
    TestingSessionLocal = _session_factory()
    long_ago = datetime.utcnow() - timedelta(days=30)
    ids = _seed(
        TestingSessionLocal,
        {"name": "on-duty", "last_activity_at": long_ago},
        {"name": "rule-off", "last_activity_at": long_ago},
        {"name": "rule-deleted", "last_activity_at": long_ago},
        rules=[("on-duty", True, {}), ("rule-off", False, {}), ("rule-deleted", True, {"deleted": True})],
    )
    idle = {"busy": False, "idle_seconds": 30 * 86400}
    worker = _worker(
        TestingSessionLocal, monkeypatch, idle_after=3600,
        runtime={"on-duty": idle, "rule-off": idle, "rule-deleted": idle},
    )

    assert worker.run_once() == 2
    assert sorted(worker.k8s.stopped) == sorted([ids["rule-off"], ids["rule-deleted"]])
    assert _agent_row(TestingSessionLocal, ids["on-duty"]).status == "running"
    # A dispatch does not start a stopped assistant, so its runtime is not even asked.
    assert "on-duty" not in worker.asked


def test_an_assistant_with_an_active_portal_task_is_not_asked(monkeypatch):
    TestingSessionLocal = _session_factory()
    db = TestingSessionLocal()
    try:
        user = _make_user(db)
        busy = _make_agent(db, user.id, name="tasked", last_activity_at=datetime.utcnow() - timedelta(hours=9))
        db.add(AgentTask(
            assignee_agent_id=busy.id, owner_user_id=user.id, source="portal",
            task_type="agent_async_task", input_payload_json="{}", status="running", retry_count=0,
        ))
        db.commit()
    finally:
        db.close()
    worker = _worker(TestingSessionLocal, monkeypatch, idle_after=3600, runtime={"tasked": {"busy": False, "idle_seconds": 99999}})

    assert worker.run_once() == 0
    assert worker.asked == []


def test_one_pass_asks_a_bounded_number_of_runtimes_the_longest_idle_first(monkeypatch):
    TestingSessionLocal = _session_factory()
    now = datetime.utcnow()
    ids = _seed(
        TestingSessionLocal,
        {"name": "two-hours", "last_activity_at": now - timedelta(hours=2)},
        {"name": "two-days", "last_activity_at": now - timedelta(days=2)},
        {"name": "five-hours", "last_activity_at": now - timedelta(hours=5)},
    )
    idle = {"busy": False, "idle_seconds": 10 * 86400}
    worker = _worker(
        TestingSessionLocal, monkeypatch, idle_after=3600, batch_size=2,
        runtime={"two-hours": idle, "two-days": idle, "five-hours": idle},
    )

    assert worker.run_once() == 2
    assert worker.asked == ["two-days", "five-hours"]
    assert worker.k8s.stopped == [ids["two-days"], ids["five-hours"]]
    assert worker.run_once() == 1
    assert worker.k8s.stopped[-1] == ids["two-hours"]


def _change_while_asked(TestingSessionLocal, worker, changes):
    """Let ``changes`` (assistant name -> what to do with its row) happen while that runtime is asked."""
    answer = worker._ask_runtime

    def ask(agent):
        change = changes.get(agent.name)
        if change is not None:
            other = TestingSessionLocal()
            try:
                change(other, other.get(Agent, agent.id))
                other.commit()
            finally:
                other.close()
        return answer(agent)

    worker._ask_runtime = ask


def test_an_assistant_used_stopped_or_deleted_during_the_pass_is_left_alone(monkeypatch):
    TestingSessionLocal = _session_factory()
    now = datetime.utcnow()
    ids = _seed(
        TestingSessionLocal,
        {"name": "first", "last_activity_at": now - timedelta(days=5)},
        {"name": "used", "last_activity_at": now - timedelta(days=4)},
        {"name": "stopped-by-hand", "last_activity_at": now - timedelta(days=3)},
        {"name": "deleted", "last_activity_at": now - timedelta(days=2)},
        {"name": "used-while-asked", "last_activity_at": now - timedelta(days=1)},
        {"name": "last", "last_activity_at": now - timedelta(hours=5)},
    )
    idle = {"busy": False, "idle_seconds": 10 * 86400}
    answered = ["used", "stopped-by-hand", "deleted", "used-while-asked", "last"]
    # The first runtime cannot say and is not past the long threshold: nothing is written for it,
    # so nothing reloads the other rows by itself.
    worker = _worker(
        TestingSessionLocal, monkeypatch, idle_after=3600, unverified_after=30 * 86400,
        runtime={name: idle for name in answered},
    )

    def use(_db, agent):
        agent.last_activity_at = datetime.utcnow()

    def stop(_db, agent):
        agent.status = "stopped"

    def delete(db, agent):
        db.delete(agent)

    def everything_else(db, _agent):
        use(db, db.get(Agent, ids["used"]))
        stop(db, db.get(Agent, ids["stopped-by-hand"]))
        delete(db, db.get(Agent, ids["deleted"]))

    _change_while_asked(TestingSessionLocal, worker, {"first": everything_else, "used-while-asked": use})

    assert worker.run_once() == 1
    assert worker.asked == ["first", "used-while-asked", "last"]
    assert worker.k8s.stopped == [ids["last"]]
    assert _agent_row(TestingSessionLocal, ids["used"]).status == "running"
    assert _agent_row(TestingSessionLocal, ids["used-while-asked"]).status == "running"
    assert _agent_row(TestingSessionLocal, ids["first"]).status == "running"


def test_what_the_worker_remembers_about_silent_runtimes_does_not_pile_up(monkeypatch):
    TestingSessionLocal = _session_factory()
    now = datetime.utcnow()
    _seed(TestingSessionLocal, {"name": "silent", "last_activity_at": now - timedelta(hours=2)})
    worker = _worker(TestingSessionLocal, monkeypatch, idle_after=3600)
    worker._unverified_until = {"gone-1": 0.0, "gone-2": 0.0}

    assert worker.run_once() == 0

    assert "gone-1" not in worker._unverified_until and "gone-2" not in worker._unverified_until
    assert len(worker._unverified_until) == 1  # the one it could not ask this pass


def test_the_candidates_are_the_running_assistants_past_the_cutoff(monkeypatch):
    TestingSessionLocal = _session_factory()
    now = datetime.utcnow()
    ids = _seed(
        TestingSessionLocal,
        {"name": "recent", "last_activity_at": now - timedelta(minutes=5)},
        {"name": "old", "last_activity_at": now - timedelta(hours=3)},
        {"name": "never-used", "last_activity_at": None, "created_at": now - timedelta(hours=6)},
        {"name": "stopped", "status": "stopped", "last_activity_at": now - timedelta(days=9)},
    )
    db = TestingSessionLocal()
    try:
        found = [agent.id for agent in AgentRepository(db).list_idle_running(now - timedelta(hours=1))]
    finally:
        db.close()
    assert found == [ids["never-used"], ids["old"]]


# --- the question itself ---------------------------------------------------------


def _asking_worker(monkeypatch, respond):
    calls = []

    def fake_get(url, *, headers=None, timeout=None):
        calls.append({"url": url, "headers": dict(headers or {}), "timeout": timeout})
        return respond()

    worker = IdleAgentStopWorker()
    worker._proxy = SimpleNamespace(build_agent_base_url=lambda _agent: "http://10.0.0.9:30123/")
    monkeypatch.setattr(worker_module.httpx, "get", fake_get)
    monkeypatch.setattr(worker_module, "agent_trust_headers", lambda agent_id: {"X-Portal-Trust-Token": f"token-for-{agent_id}"})
    return worker, calls


def test_the_runtime_is_asked_with_the_assistants_trust_token_and_a_short_timeout(monkeypatch):
    payload = {"busy": False, "chat_runs": 0, "tasks": 0, "idle_seconds": 12.5}
    worker, calls = _asking_worker(monkeypatch, lambda: httpx.Response(200, json=payload))

    assert worker._ask_runtime(SimpleNamespace(id="agent-1")) == payload
    assert calls == [{
        "url": "http://10.0.0.9:30123/api/runtime/activity",
        "headers": {"X-Portal-Trust-Token": "token-for-agent-1"},
        "timeout": worker_module.RUNTIME_ACTIVITY_TIMEOUT,
    }]
    assert worker_module.RUNTIME_ACTIVITY_TIMEOUT.connect == 2.0
    assert worker_module.RUNTIME_ACTIVITY_TIMEOUT.read == 5.0


def test_an_answer_that_cannot_be_used_reads_as_cannot_say(monkeypatch):
    agent = SimpleNamespace(id="agent-1")
    now = datetime.utcnow()
    for response in (
        lambda: httpx.Response(404, json={"error": "Not found"}),  # an image from before the question
        lambda: httpx.Response(503, text="starting"),
        lambda: httpx.Response(200, text="<html>"),
        lambda: httpx.Response(200, json=["busy"]),
        lambda: httpx.Response(200, json={"busy": "no"}),
    ):
        worker, _calls = _asking_worker(monkeypatch, response)
        assert worker._ask_runtime(agent) is None
        assert worker._runtime_verdict(agent, now) == ("unknown", None)

    def refuse():
        raise httpx.ConnectError("connection refused")

    worker, _calls = _asking_worker(monkeypatch, refuse)
    assert worker._ask_runtime(agent) is None

    worker, _calls = _asking_worker(monkeypatch, lambda: httpx.Response(200, json={"busy": True}))
    assert worker._runtime_verdict(agent, now) == ("busy", now)
    worker, _calls = _asking_worker(monkeypatch, lambda: httpx.Response(200, json={"busy": False, "idle_seconds": 90}))
    assert worker._runtime_verdict(agent, now) == ("idle", now - timedelta(seconds=90))


def test_touch_agent_activity_updates_then_throttles(monkeypatch):
    from app.services import agent_activity

    TestingSessionLocal = _session_factory()
    db = TestingSessionLocal()
    try:
        user = _make_user(db)
        agent = _make_agent(db, user.id, name="a", last_activity_at=None)
        agent_id = agent.id
    finally:
        db.close()

    monkeypatch.setattr(agent_activity, "SessionLocal", TestingSessionLocal)
    agent_activity.reset_throttle_cache()

    # First call writes last_activity_at.
    agent_activity.touch_agent_activity(agent_id)
    db = TestingSessionLocal()
    try:
        assert db.get(Agent, agent_id).last_activity_at is not None
        # Reset the column, then a second immediate call is throttled (no write).
        db.get(Agent, agent_id).last_activity_at = None
        db.commit()
    finally:
        db.close()

    agent_activity.touch_agent_activity(agent_id)  # within 60s -> throttled
    db = TestingSessionLocal()
    try:
        assert db.get(Agent, agent_id).last_activity_at is None
    finally:
        db.close()
