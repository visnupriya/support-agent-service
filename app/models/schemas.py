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


class ClientUpdate(BaseModel):
    name: str
    allowed_origin: str = "*"
    system_prompt: str = ""


class AdminClientOut(BaseModel):
    client_id: str
    name: str
    allowed_origin: str
    system_prompt: str
    is_active: bool
    conversation_count: int
    conversation_types: list[str]
    uploaded_files: list[str]


class AdminOverview(BaseModel):
    total_clients: int
    active_clients: int
    total_conversations: int
    conversation_types: dict[str, int]
    total_files: int
    clients: list[AdminClientOut]


class TableLookupConfig(BaseModel):
    """
    One allowlisted table the agent may read from. `name` is what the agent
    refers to it as; `table`/`key_column`/`columns` are the actual identifiers
    used to build the query — never taken from user or model input directly.
    """

    name: str = Field(..., description="Short label the agent uses to refer to this lookup, e.g. 'order'")
    table: str = Field(..., description="Actual table name in the client's database")
    key_column: str = Field(..., description="Column used to look up a single record, e.g. 'order_id'")
    columns: list[str] = Field(..., min_length=1, description="Columns the agent is allowed to see")
    description: str = Field("", description="Shown to the model so it knows when to use this lookup")


class DatabaseConfigIn(BaseModel):
    enabled: bool = True
    connection_url: str = Field(..., description="Read-only DB user's connection string, e.g. mysql+pymysql://ro_user:pw@host:3306/appdb")
    tables: list[TableLookupConfig] = Field(..., min_length=1)


class DatabaseConfigOut(BaseModel):
    enabled: bool
    tables: list[TableLookupConfig]
    # connection_url intentionally omitted from responses


class IngestRequest(BaseModel):
    source: str = Field("", description="Label for this content, e.g. a filename or doc title — shown back in citations")
    content: str = Field(..., min_length=1, description="Raw text to chunk, embed, and store")


class IngestResponse(BaseModel):
    source: str
    chunks_created: int
    total_chunks_for_client: int


class KnowledgeStatus(BaseModel):
    total_chunks: int


class UploadedFileResult(BaseModel):
    filename: str
    chunks_created: int
    error: str | None = None


class UploadResponse(BaseModel):
    results: list[UploadedFileResult]
    total_chunks_for_client: int
