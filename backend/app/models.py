"""Database models. UUID PKs, UTC timestamps, no plaintext secrets."""

import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ProjectState(str, enum.Enum):
    IDEA = "IDEA"
    DISCOVERY = "DISCOVERY"
    AWAITING_INPUT = "AWAITING_INPUT"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    PLANNING = "PLANNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class ApprovalDecision(str, enum.Enum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    REVISION_REQUESTED = "REVISION_REQUESTED"


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class Project(TimestampMixin, Base):
    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    idea: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[ProjectState] = mapped_column(
        Enum(ProjectState, native_enum=False, length=30),
        default=ProjectState.IDEA,
        nullable=False,
    )
    discovery_round: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    iteration: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # change-request cycles
    user_facing: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    messages: Mapped[list["AgentMessage"]] = relationship(
        back_populates="project", cascade="all, delete-orphan", order_by="AgentMessage.seq"
    )
    artifacts: Mapped[list["Artifact"]] = relationship(
        back_populates="project", cascade="all, delete-orphan", order_by="Artifact.slug"
    )
    tasks: Mapped[list["Task"]] = relationship(
        back_populates="project", cascade="all, delete-orphan", order_by="Task.number"
    )
    events: Mapped[list["WorkflowEvent"]] = relationship(
        back_populates="project", cascade="all, delete-orphan", order_by="WorkflowEvent.id"
    )
    approvals: Mapped[list["Approval"]] = relationship(
        back_populates="project", cascade="all, delete-orphan", order_by="Approval.created_at"
    )
    completed_steps: Mapped[list["CompletedStep"]] = relationship(cascade="all, delete-orphan")


class CompletedStep(TimestampMixin, Base):
    """A build step the operator has ticked off (D-048). Steps are derived, not
    stored, so this refers to one by its key (see bundle.Step)."""

    __tablename__ = "completed_steps"

    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    step_key: Mapped[str] = mapped_column(String(80), primary_key=True)


class AgentMessage(TimestampMixin, Base):
    """One turn of agent (or user) conversation, persisted for replay."""

    __tablename__ = "agent_messages"
    __table_args__ = (Index("ix_agent_messages_project_seq", "project_id", "seq"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    agent: Mapped[str] = mapped_column(String(60), nullable=False)  # role name or "user"
    kind: Mapped[str] = mapped_column(
        String(30), nullable=False, default="message"
    )  # message | question | answer | system
    content: Mapped[str] = mapped_column(Text, nullable=False)
    round: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    answered: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    iteration: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # D-028: structured detail on kind="question" messages (why_it_matters,
    # options, recommended_option). NULL on older questions — they render as
    # plain text. Also carried on PM candidate questions (kind
    # "question_candidate"), which are recorded but never operator-facing.
    meta: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    project: Mapped[Project] = relationship(back_populates="messages")


class Artifact(TimestampMixin, Base):
    __tablename__ = "artifacts"
    __table_args__ = (UniqueConstraint("project_id", "slug", name="uq_artifact_project_slug"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    slug: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    current_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    project: Mapped[Project] = relationship(back_populates="artifacts")
    versions: Mapped[list["ArtifactVersion"]] = relationship(
        back_populates="artifact", cascade="all, delete-orphan", order_by="ArtifactVersion.version"
    )


class ArtifactVersion(TimestampMixin, Base):
    __tablename__ = "artifact_versions"
    __table_args__ = (UniqueConstraint("artifact_id", "version", name="uq_artifact_version"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    artifact_id: Mapped[str] = mapped_column(
        ForeignKey("artifacts.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[str] = mapped_column(String(60), nullable=False)  # agent role or "user"

    artifact: Mapped[Artifact] = relationship(back_populates="versions")


class Approval(TimestampMixin, Base):
    __tablename__ = "approvals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    decision: Mapped[ApprovalDecision] = mapped_column(
        Enum(ApprovalDecision, native_enum=False, length=30), nullable=False
    )
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    iteration: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # cycle it decided
    # D-023: the exact artifact versions frozen at approval (slug -> version).
    # Planning, the handoff, and every retry read THIS snapshot, never whatever
    # the artifact heads happen to be later. None on legacy rows and on
    # non-approval decisions (they froze nothing).
    artifact_versions: Mapped[dict[str, int] | None] = mapped_column(JSON, nullable=True)

    project: Mapped[Project] = relationship(back_populates="approvals")


class Task(TimestampMixin, Base):
    """One unit of the Dev Manager's task plan. The build itself is delegated
    to an external agent via the handoff prompt, so tasks carry no execution
    state — just the plan."""

    __tablename__ = "tasks"
    __table_args__ = (
        UniqueConstraint("project_id", "number", name="uq_task_project_number"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    iteration: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # cycle that planned it
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    acceptance_criteria: Mapped[str] = mapped_column(Text, nullable=False, default="")
    category: Mapped[str] = mapped_column(String(20), nullable=False, default="feature")
    dependencies: Mapped[list[int]] = mapped_column(
        JSON, nullable=False, default=list
    )  # task numbers that must be done first
    supersedes: Mapped[list[int]] = mapped_column(
        JSON, nullable=False, default=list
    )  # D-024: earlier-iteration task numbers this task's change replaces

    project: Mapped[Project] = relationship(back_populates="tasks")


class WorkflowEvent(TimestampMixin, Base):
    """Append-only activity feed; also replayed to WebSocket subscribers."""

    __tablename__ = "workflow_events"
    __table_args__ = (Index("ix_workflow_events_project", "project_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    type: Mapped[str] = mapped_column(String(60), nullable=False)
    payload: Mapped[str] = mapped_column(Text, nullable=False, default="{}")  # JSON

    project: Mapped[Project] = relationship(back_populates="events")
