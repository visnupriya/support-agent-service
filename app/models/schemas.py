from typing import Literal
from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    conversation_id: str | None = None  # omit to start a new conversation
    external_user_id: str | None = None  # the host app's own user id, for ticket routing
    channel: Literal["web", "mobile"] = "web"


class ChatResponse(BaseModel):
    conversation_id: str
    reply: str
    escalated: bool = False
    ticket_id: str | None = None


class MessageOut(BaseModel):
    role: str
    content: str
    created_at: str


class ConversationHistory(BaseModel):
    conversation_id: str
    status: str
    messages: list[MessageOut]


class ClientCreate(BaseModel):
    client_id: str
    name: str
    allowed_origin: str = "*"
    system_prompt: str = ""


class ClientCreated(BaseModel):
    client_id: str
    api_key: str  # returned once, plaintext, never stored
