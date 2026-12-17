"""Small local-workspace persistence; execution evidence remains in Modules 5–10."""
import uuid
from sqlalchemy import String, JSON, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column
from app.database.base import Base


class Conversation(Base):
    __tablename__ = "assistant_conversations"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    owner_id: Mapped[str] = mapped_column(String(128), index=True)
    application_id: Mapped[str] = mapped_column(ForeignKey("applications.id"))
    execution_id: Mapped[str] = mapped_column(ForeignKey("test_executions.id"))
    messages: Mapped[list] = mapped_column(JSON, default=list)


class ActionApproval(Base):
    __tablename__ = "workspace_action_approvals"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    owner_id: Mapped[str] = mapped_column(String(128), index=True)
    execution_id: Mapped[str] = mapped_column(ForeignKey("test_executions.id"))
    scope: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(32), default="pending")

