from datetime import datetime
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.agent import Agent


class AgentRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def create(self, **kwargs) -> Agent:
        agent = Agent(**kwargs)
        self.db.add(agent)
        self.db.commit()
        self.db.refresh(agent)
        return agent

    def list_by_owner(self, owner_user_id: int) -> list[Agent]:
        return list(
            self.db.scalars(select(Agent).where(Agent.owner_user_id == owner_user_id).order_by(Agent.created_at.desc())).all()
        )

    def list_public(self, user=None) -> list[Agent]:
        """The shared assistants ``user`` may use: their group's public ones and the platform's.

        Without a user, every shared assistant (system work that sees all).
        """
        from app.services.work_visibility import SHARED_VISIBILITIES, visibility_clause

        stmt = select(Agent).where(Agent.visibility.in_(SHARED_VISIBILITIES))
        if user is not None:
            visible = visibility_clause(Agent, user)
            if visible is not None:
                stmt = stmt.where(visible)
        return list(self.db.scalars(stmt.order_by(Agent.created_at.desc())).all())

    def list_all(self) -> list[Agent]:
        return list(self.db.scalars(select(Agent).order_by(Agent.created_at.desc())).all())

    def list_by_status(self, status: str, *, limit: Optional[int] = None) -> list[Agent]:
        stmt = select(Agent).where(Agent.status == status).order_by(Agent.created_at.asc())
        if limit is not None:
            stmt = stmt.limit(limit)
        return list(self.db.scalars(stmt).all())

    def list_idle_running(self, cutoff: datetime) -> list[Agent]:
        """Running assistants not used since ``cutoff``, the ones idle for longest first."""
        last_used = func.coalesce(Agent.last_activity_at, Agent.created_at)
        stmt = (
            select(Agent)
            .where(Agent.status == "running", last_used <= cutoff)
            .order_by(last_used.asc(), Agent.id.asc())
        )
        return list(self.db.scalars(stmt).all())

    def get_by_id(self, agent_id: str) -> Optional[Agent]:
        return self.db.get(Agent, agent_id)

    def save(self, agent: Agent) -> Agent:
        self.db.add(agent)
        self.db.commit()
        self.db.refresh(agent)
        return agent

    def delete(self, agent: Agent) -> None:
        self.db.delete(agent)
        self.db.commit()
