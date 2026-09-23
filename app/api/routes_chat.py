from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.db import get_db
from app.core.security import get_current_client
from app.models.db_models import Client, Conversation, Message, SupportTicket, UsageRecord
from app.models.schemas import ChatRequest, ChatResponse, ConversationHistory, MessageOut
from app.services import session_store, claude_client, db_lookup, jev_triage
from app.services.tasks import notify_ticket_created

router = APIRouter(prefix="/v1/chat", tags=["chat"])


def _get_or_create_conversation(db: Session, client: Client, req: ChatRequest) -> Conversation:
    if req.conversation_id:
        conv = (
            db.query(Conversation)
            .filter(Conversation.id == req.conversation_id, Conversation.client_fk == client.id)
            .first()
        )
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")
        return conv

    conv = Conversation(client_fk=client.id, external_user_id=req.external_user_id, channel=req.channel)
    db.add(conv)
    db.commit()
    db.refresh(conv)
    return conv


def _record_turn(db, conv, user_message, reply, client, result=None):
    """Persists one turn to MySQL (durable) and Redis (the context window Claude sees next)."""
    db.add(Message(conversation_fk=conv.id, role="user", content=user_message))
    db.add(Message(conversation_fk=conv.id, role="assistant", content=reply))
    if result is not None:
        db.add(
            UsageRecord(
                client_fk=client.id,
                conversation_fk=conv.id,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
            )
        )
    session_store.append_message(conv.id, "user", user_message)
    session_store.append_message(conv.id, "assistant", reply)


def _escalate(db: Session, client: Client, conv: Conversation, reason: str) -> str:
    """Marks the conversation escalated, opens a ticket, and queues the human handoff."""
    conv.status = "escalated"
    ticket = SupportTicket(conversation_fk=conv.id, reason=reason)
    db.add(ticket)
    db.commit()
    db.refresh(ticket)

    transcript = "\n".join(f"{m['role']}: {m['content']}" for m in session_store.get_history(conv.id))
    notify_ticket_created.delay(ticket.id, conv.id, client.name, reason, transcript)
    return ticket.id


def _lookup_record(client: Client, decision: jev_triage.TriageDecision) -> str:
    """
    Pre-fetches the record the user referenced so Claude answers from it directly
    instead of spending a tool round asking for it. Best-effort: any problem here
    just means the model falls back to its own fetch_record tool.
    """
    tables = db_lookup.get_table_configs(client)
    if not client.db_enabled or not tables:
        return ""
    record = db_lookup.fetch_record(client, tables[0]["name"], decision.account_id)
    return f"\n\n[Customer record]: {record}" if isinstance(record, dict) else ""


async def _handle_turn(db: Session, client: Client, conv: Conversation, user_message: str) -> ChatResponse:
    decision = await jev_triage.triage_message(user_message, client.client_id)
    print(f"Triage decision: urgent={decision.is_urgent}, sentiment={decision.sentiment}, escalate={decision.should_escalate}, fetch_db={decision.should_fetch_db}")
    print("***********_handle_turn**********")
    # An urgent or angry user goes straight to a human — no point making them
    # talk to the agent first.
    if decision.should_escalate:
        reply = "I see this is urgent. Let me connect you with a team member who can help right away."
        _record_turn(db, conv, user_message, reply, client)
        ticket_id = _escalate(db, client, conv, f"Triage: urgent={decision.is_urgent}, sentiment={decision.sentiment}")
        return ChatResponse(conversation_id=conv.id, reply=reply, escalated=True, ticket_id=ticket_id)

    record_context = ""
    if decision.should_fetch_db:
        record_context = await run_in_threadpool(_lookup_record, client, decision)

    # get_reply blocks (Anthropic SDK + embedding search are sync), and this
    # handler is async for the triage call — keep it off the event loop.
    history = session_store.get_history(conv.id)
    result = await run_in_threadpool(
        claude_client.get_reply,
        history,
        user_message + record_context,
        system_prompt=client.system_prompt or None,
        client=client,
        db=db,
    )

    _record_turn(db, conv, user_message, result.reply, client, result)

    # Triage only sees the user's message; the reply can still reveal that this
    # needs a human (a refund, an account change), so keep the keyword check too.
    if claude_client.needs_escalation(user_message, result.reply):
        ticket_id = _escalate(db, client, conv, "Auto-detected escalation trigger")
        return ChatResponse(conversation_id=conv.id, reply=result.reply, escalated=True, ticket_id=ticket_id)

    db.commit()
    return ChatResponse(conversation_id=conv.id, reply=result.reply)


@router.post("/message", response_model=ChatResponse)
async def send_message(
    req: ChatRequest,
    db: Session = Depends(get_db),
    client: Client = Depends(get_current_client),
):
    """Single request/response turn — what a mobile app or a simple web form would call."""
    conv = _get_or_create_conversation(db, client, req)
    return await _handle_turn(db, client, conv, req.message)


@router.get("/conversations/{conversation_id}", response_model=ConversationHistory)
def get_conversation(
    conversation_id: str,
    db: Session = Depends(get_db),
    client: Client = Depends(get_current_client),
):
    conv = db.query(Conversation).filter(Conversation.id == conversation_id, Conversation.client_fk == client.id).first()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    return ConversationHistory(
        conversation_id=conv.id,
        status=conv.status,
        messages=[
            MessageOut(role=m.role, content=m.content, created_at=m.created_at.isoformat()) for m in conv.messages
        ],
    )


@router.websocket("/ws")
async def chat_websocket(websocket: WebSocket):
    """
    Streaming-style endpoint for web widgets that want a live chat feel.
    Auth is passed as query params since browsers can't set custom headers on WS handshakes:
      wss://.../v1/chat/ws?client_id=...&api_key=...&conversation_id=...
    """
    from app.core.security import verify_api_key
    from app.db import SessionLocal

    await websocket.accept()
    db = SessionLocal()
    try:
        params = websocket.query_params
        client_id = params.get("client_id")
        api_key = params.get("api_key")
        conversation_id = params.get("conversation_id")

        client = db.query(Client).filter(Client.client_id == client_id, Client.is_active.is_(True)).first()
        if not client or not api_key or not verify_api_key(api_key, client.api_key_hash):
            await websocket.send_json({"error": "unauthorized"})
            await websocket.close(code=4401)
            return

        if conversation_id:
            conv = db.query(Conversation).filter(Conversation.id == conversation_id, Conversation.client_fk == client.id).first()
            if not conv:
                await websocket.send_json({"error": "conversation not found"})
                await websocket.close(code=4404)
                return
        else:
            conv = Conversation(client_fk=client.id, channel="web")
            db.add(conv)
            db.commit()
            db.refresh(conv)

        await websocket.send_json({"type": "ready", "conversation_id": conv.id})

        while True:
            data = await websocket.receive_json()
            user_message = data.get("message", "").strip()
            if not user_message:
                continue
            result = await _handle_turn(db, client, conv, user_message)
            await websocket.send_json(result.model_dump())

    except WebSocketDisconnect:
        pass
    finally:
        db.close()
