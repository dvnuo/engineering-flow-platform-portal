"""Background worker that stops idle assistants to give their resources back to the cluster.

An assistant's deployment is scaled to 0 (``stop_agent``) once it has done
nothing for ``agent_idle_stop_after_seconds`` (default one hour). A message
sent to a stopped assistant starts it again, so the cost of a stop is one cold
start for whoever comes back.

"Nothing" is checked from both sides, because neither sees everything:

- The Portal sees traffic: ``agents.last_activity_at`` is bumped by the proxy
  on any use and by start/restart. It also knows the tasks it dispatched.
- The runtime sees work: a turn that keeps running after the member closed
  the browser, or a task nobody is polling. Before an assistant is stopped it
  is asked (``GET /api/runtime/activity``) whether it is busy and since when
  it has not been.

An assistant is left running when it is busy, when it was used or finished
its last work less than the threshold ago, when the Portal has an active task
for it, or when an enabled delegation rule targets it: a rule fires whenever
its source changes, and a dispatch does not start a stopped assistant.

A runtime that cannot answer (an image from before the question existed, or a
pod that does not respond) may be in the middle of something the Portal
cannot see. Such an assistant is only stopped after the longer
``agent_idle_stop_unverified_after_seconds`` (default three days, the
threshold every assistant had before).
"""

import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Optional

import httpx
from sqlalchemy import select
from sqlalchemy.exc import InvalidRequestError

from app.config import get_settings
from app.db import SessionLocal
from app.models.delegation_rule import DelegationRule
from app.repositories.agent_repo import AgentRepository
from app.repositories.agent_task_repo import AgentTaskRepository
from app.repositories.audit_repo import AuditRepository
from app.repositories.delegation_rule_repo import DelegationRuleRepository
from app.services.agent_trust import agent_trust_headers
from app.services.k8s_service import K8sService
from app.services.share_transcripts import sync_agent_share_copies_before_stop

logger = logging.getLogger(__name__)

DEFAULT_IDLE_AFTER_SECONDS = 3600
DEFAULT_UNVERIFIED_IDLE_AFTER_SECONDS = 259200
RUNTIME_ACTIVITY_PATH = "/api/runtime/activity"
# The question is asked from a worker thread while nobody waits for it; a pod
# that does not answer this quickly is treated as one that cannot say.
RUNTIME_ACTIVITY_TIMEOUT = httpx.Timeout(5.0, connect=2.0)
# A runtime that could not say is not asked again for this long: an assistant
# on an older image answers the same way every time.
UNVERIFIED_ASK_AGAIN_SECONDS = 3600.0

VERDICT_BUSY = "busy"
VERDICT_IDLE = "idle"
VERDICT_UNKNOWN = "unknown"


def _coerce_non_negative_int(value, *, default: int) -> int:
    try:
        normalized = int(value)
    except (TypeError, ValueError):
        normalized = default
    return max(0, normalized)


class IdleAgentStopWorker:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.k8s = K8sService()
        self._proxy = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        # Assistant id -> monotonic time before which its runtime is not asked again.
        self._unverified_until: dict[str, float] = {}

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=5)

    def _run_loop(self) -> None:
        initial_delay = _coerce_non_negative_int(
            getattr(self.settings, "idle_agent_stop_worker_initial_delay_seconds", 120),
            default=120,
        )
        if initial_delay and self._stop_event.wait(initial_delay):
            return
        interval = self._interval_seconds()
        while not self._stop_event.is_set():
            try:
                self.run_once()
            except Exception:
                logger.exception("idle agent stop worker iteration failed")
            self._stop_event.wait(interval)

    def _interval_seconds(self) -> int:
        return _coerce_non_negative_int(
            getattr(self.settings, "idle_agent_stop_worker_interval_seconds", 600),
            default=600,
        ) or 600

    def _batch_size(self) -> int:
        return _coerce_non_negative_int(
            getattr(self.settings, "idle_agent_stop_worker_batch_size", 100),
            default=100,
        ) or 100

    def _idle_after_seconds(self) -> int:
        return _coerce_non_negative_int(
            getattr(self.settings, "agent_idle_stop_after_seconds", DEFAULT_IDLE_AFTER_SECONDS),
            default=DEFAULT_IDLE_AFTER_SECONDS,
        )

    def _unverified_idle_after_seconds(self) -> int:
        """The threshold for an assistant whose runtime cannot say whether it is busy; never the shorter one."""
        configured = _coerce_non_negative_int(
            getattr(self.settings, "agent_idle_stop_unverified_after_seconds", DEFAULT_UNVERIFIED_IDLE_AFTER_SECONDS),
            default=DEFAULT_UNVERIFIED_IDLE_AFTER_SECONDS,
        )
        return max(configured, self._idle_after_seconds())

    def run_once(self) -> int:
        """Stop idle running agents. Returns the number stopped.

        One pass asks at most ``idle_agent_stop_worker_batch_size`` runtimes;
        the assistants idle for longest are looked at first and the rest wait
        for the next pass.

        The candidates are read once, and a pass that waits on many runtimes
        takes minutes. Each row is therefore read again before its runtime is
        asked and again before anything is done to it: an assistant used,
        stopped or deleted while the pass ran is left alone.
        """
        if not self.k8s.enabled:
            return 0
        idle_after = self._idle_after_seconds()
        if idle_after <= 0:
            return 0
        now = datetime.utcnow()
        cutoff = now - timedelta(seconds=idle_after)
        unverified_cutoff = now - timedelta(seconds=self._unverified_idle_after_seconds())

        mark = time.monotonic()
        self._unverified_until = {key: until for key, until in self._unverified_until.items() if until > mark}

        db = SessionLocal()
        stopped = 0
        asked = 0
        try:
            agent_repo = AgentRepository(db)
            task_repo = AgentTaskRepository(db)
            on_duty = self._agents_with_enabled_rules(db)
            for agent in agent_repo.list_idle_running(cutoff):
                last_activity = self._idle_since(db, agent, cutoff)
                if last_activity is None:
                    continue  # used, stopped or deleted since the candidates were read
                if task_repo.has_active_task(agent.id):
                    continue  # busy running a task
                if str(agent.id) in on_duty:
                    continue  # a delegation rule may dispatch to it at any time

                if self._recently_unverified(agent.id):
                    verdict, last_active = VERDICT_UNKNOWN, None
                else:
                    if asked >= self._batch_size():
                        continue
                    asked += 1
                    verdict, last_active = self._runtime_verdict(agent, now)
                    # The answer can take seconds to come.
                    last_activity = self._idle_since(db, agent, cutoff)
                    if last_activity is None:
                        continue

                if verdict == VERDICT_BUSY:
                    # Idle time starts when the work ends, not when it was asked for.
                    self._record_activity(agent_repo, agent, now)
                    continue
                if verdict == VERDICT_IDLE:
                    if last_active is not None and last_active > cutoff:
                        # It finished its last work less than the threshold
                        # ago: looked at again when that has run out.
                        self._record_activity(agent_repo, agent, last_active)
                        continue
                    if self._stop_idle_agent(db, agent_repo, agent, verified=True):
                        stopped += 1
                    continue
                # The runtime could not say. Only the long threshold stops it.
                self._unverified_until[agent.id] = time.monotonic() + UNVERIFIED_ASK_AGAIN_SECONDS
                if last_activity > unverified_cutoff:
                    continue
                if self._stop_idle_agent(db, agent_repo, agent, verified=False):
                    stopped += 1
        finally:
            db.close()
        if stopped:
            logger.info("idle agent stop worker: stopped %d idle agent(s)", stopped)
        return stopped

    # --- what the Portal knows -------------------------------------------------

    @staticmethod
    def _idle_since(db, agent, cutoff: datetime) -> Optional[datetime]:
        """When the assistant was last used, read from the database now; ``None`` when it is no candidate any more."""
        try:
            db.refresh(agent)
        except InvalidRequestError:
            return None  # deleted in the meantime
        if agent.status != "running":
            return None
        last_activity = agent.last_activity_at or agent.created_at
        if last_activity is None or last_activity > cutoff:
            return None  # recently used or just started
        return last_activity

    @staticmethod
    def _agents_with_enabled_rules(db) -> set[str]:
        """Assistants an enabled delegation rule dispatches to."""
        rows = db.execute(
            select(DelegationRule.target_agent_id, DelegationRule.state_json).where(DelegationRule.enabled.is_(True))
        ).all()
        return {
            str(agent_id)
            for agent_id, state_json in rows
            if agent_id and not DelegationRuleRepository.is_deleted_state(state_json)
        }

    @staticmethod
    def _record_activity(agent_repo: AgentRepository, agent, when: datetime) -> None:
        agent.last_activity_at = when
        agent_repo.save(agent)

    # --- what the runtime knows ------------------------------------------------

    def _recently_unverified(self, agent_id: str) -> bool:
        until = self._unverified_until.get(agent_id)
        if until is None:
            return False
        if time.monotonic() >= until:
            self._unverified_until.pop(agent_id, None)
            return False
        return True

    def _runtime_verdict(self, agent, now: datetime) -> tuple[str, Optional[datetime]]:
        """``(busy | idle | unknown, when the runtime last did anything)`` for one assistant."""
        activity = self._ask_runtime(agent)
        if activity is None:
            return VERDICT_UNKNOWN, None
        if activity["busy"]:
            return VERDICT_BUSY, now
        try:
            idle_seconds = float(activity.get("idle_seconds"))
        except (TypeError, ValueError):
            return VERDICT_IDLE, None
        if idle_seconds != idle_seconds or idle_seconds < 0:  # NaN or a clock gone wrong
            return VERDICT_IDLE, None
        return VERDICT_IDLE, now - timedelta(seconds=idle_seconds)

    def _ask_runtime(self, agent) -> Optional[dict]:
        """The runtime's own account of its work, or None when it gave none that can be used."""
        try:
            if self._proxy is None:
                # Imported here: the proxy service loads the Kubernetes client.
                from app.services.proxy_service import ProxyService

                self._proxy = ProxyService()
            url = self._proxy.build_agent_base_url(agent).rstrip("/") + RUNTIME_ACTIVITY_PATH
            response = httpx.get(url, headers=agent_trust_headers(agent.id), timeout=RUNTIME_ACTIVITY_TIMEOUT)
        except Exception as exc:  # noqa: BLE001 - a pod that cannot be reached is one that cannot say
            logger.debug("idle auto-stop: runtime of agent %s did not answer: %s", agent.id, exc)
            return None
        if response.status_code != 200:
            logger.debug("idle auto-stop: runtime of agent %s answered %s", agent.id, response.status_code)
            return None
        try:
            payload = response.json()
        except ValueError:
            return None
        if not isinstance(payload, dict) or not isinstance(payload.get("busy"), bool):
            return None
        return payload

    # --- the stop --------------------------------------------------------------

    def _stop_idle_agent(self, db, agent_repo: AgentRepository, agent, *, verified: bool = False) -> bool:
        # Its share links outlive the stop: store the shared sessions first.
        sync_agent_share_copies_before_stop(agent)
        try:
            runtime = self.k8s.stop_agent(agent)
        except Exception:
            logger.exception("idle auto-stop: failed to stop agent %s", agent.id)
            return False
        if getattr(runtime, "status", None) == "failed":
            logger.warning(
                "idle auto-stop: stop returned failed for agent %s: %s",
                agent.id,
                getattr(runtime, "message", None),
            )
            return False
        agent.status = "stopped"
        agent_repo.save(agent)
        self._unverified_until.pop(agent.id, None)
        try:
            AuditRepository(db).create(
                "auto_stop_agent",
                "agent",
                agent.id,
                None,
                # runtime_confirmed: the runtime itself said it had nothing in flight.
                details={"reason": "idle", "runtime_confirmed": verified},
            )
        except Exception:
            db.rollback()
            logger.debug("idle auto-stop: audit write failed for %s", agent.id, exc_info=True)
        return True


idle_agent_stop_worker_singleton = IdleAgentStopWorker()
