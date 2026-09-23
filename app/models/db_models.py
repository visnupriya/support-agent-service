import uuid
from datetime import datetime

from sqlalchemy import String, Text, DateTime, ForeignKey, Boolean, Enum, Integer, case
from sqlalchemy.dialects.mysql import DATETIME as MySQLDateTime
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def gen_uuid() -> str:
    return str(uuid.uuid4())


# MySQL DATETIME truncates to whole seconds, so the two messages of a single turn
# tie and come back in arbitrary order. Messages are the one table ordered by this
# column, so it needs sub-second precision; .with_variant keeps SQLite etc. working.
PreciseDateTime = DateTime().with_variant(MySQLDateTime(fsp=6), "mysql")


class Client(Base):
    """A registered web/mobile application allowed to use the support agent."""

    __tablename__ = "clients"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=gen_uuid)
    client_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    api_key_hash: Mapped[str] = mapped_column(String(128))
    name: Mapped[str] = mapped_column(String(128))
    allowed_origin: Mapped[str] = mapped_column(String(256), default="*")
    system_prompt: Mapped[str] = mapped_column(Text, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    # Optional: lets the agent look up real records (orders, accounts, etc.) from
    # the client app's own database instead of answering from general knowledge.
    # Read-only, allowlisted lookups only — see app/services/db_lookup.py.
    db_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    db_connection_url: Mapped[str] = mapped_column(Text, nullable=True)
    db_lookup_config: Mapped[str] = mapped_column(Text, nullable=True)  # JSON: list of table configs

    conversations: Mapped[list["Conversation"]] = relationship(back_populates="client")
    knowledge_chunks: Mapped[list["KnowledgeChunk"]] = relationship(back_populates="client")


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=gen_uuid)
    client_fk: Mapped[str] = mapped_column(ForeignKey("clients.id"))
    external_user_id: Mapped[str] = mapped_column(String(128), nullable=True)  # the app's own user id, optional
    channel: Mapped[str] = mapped_column(String(16), default="web")  # web | mobile
    status: Mapped[str] = mapped_column(
        Enum("open", "escalated", "closed", name="conversation_status"), default="open"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    client: Mapped["Client"] = relationship(back_populates="conversations")
    # The CASE breaks ties by putting the user's message before the reply it produced.
    # Only rows written before created_at gained sub-second precision can tie at all,
    # so this is a no-op for everything written since. Ordering on `role` directly
    # would not work: it is a MySQL ENUM, which sorts by declaration index rather
    # than alphabetically, so the direction would differ per backend.
    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation",
        order_by=lambda: (Message.created_at, case((Message.role == "user", 0), else_=1)),
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=gen_uuid)
    conversation_fk: Mapped[str] = mapped_column(ForeignKey("conversations.id"))
    role: Mapped[str] = mapped_column(Enum("user", "assistant", "system", name="message_role"))
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(PreciseDateTime, default=datetime.utcnow)

    conversation: Mapped["Conversation"] = relationship(back_populates="messages")


class SupportTicket(Base):
    """Created when the agent escalates a conversation to a human."""

    __tablename__ = "support_tickets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=gen_uuid)
    conversation_fk: Mapped[str] = mapped_column(ForeignKey("conversations.id"))
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(
        Enum("pending", "acknowledged", "resolved", name="ticket_status"), default="pending"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class UsageRecord(Base):
    """Per-turn Anthropic token usage, so a client's spend can be attributed and billed back."""

    __tablename__ = "usage_records"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=gen_uuid)
    client_fk: Mapped[str] = mapped_column(ForeignKey("clients.id"), index=True)
    conversation_fk: Mapped[str] = mapped_column(ForeignKey("conversations.id"), index=True)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class KnowledgeChunk(Base):
    """
    One embedded chunk of ingested knowledge-base content (FAQ, docs, policies)
    for a given client. Retrieved by cosine similarity at query time — see
    app/services/rag.py. Replaces/complements live DB lookups for content that
    doesn't change per-request (policies, how-tos, product info).
    """

    __tablename__ = "knowledge_chunks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=gen_uuid)
    client_fk: Mapped[str] = mapped_column(ForeignKey("clients.id"), index=True)
    source: Mapped[str] = mapped_column(String(256), default="")  # e.g. filename or doc title, for citing back
    content: Mapped[str] = mapped_column(Text)
    embedding: Mapped[str] = mapped_column(Text)  # JSON-encoded list[float]
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    client: Mapped["Client"] = relationship(back_populates="knowledge_chunks")
