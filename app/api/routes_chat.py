from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from sqlalchemy.orm import Session

from app.db import get_db
from app.core.security import get_current_client
from app.models.db_models import Client, Conversation, Message, SupportTicket
from app.models.schemas import ChatRequest, ChatResponse, ConversationHistory, MessageOut
from app.services import session_store, claude_client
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


def _handle_turn(db: Session, client: Client, conv: Conversation, user_message: str) -> ChatResponse:
    history = session_store.get_history(conv.id)

    reply = claude_client.get_reply(
        history, user_message, system_prompt=client.system_prompt or None, client=client, db=db
    )
    escalate = claude_client.needs_escalation(user_message, reply)

    # persist to durable storage
    db.add(Message(conversation_fk=conv.id, role="user", content=user_message))
    db.add(Message(conversation_fk=conv.id, role="assistant", content=reply))

    # persist to fast session cache for context on the next turn
    session_store.append_message(conv.id, "user", user_message)
    session_store.append_message(conv.id, "assistant", reply)

    ticket_id = None
    if escalate:
        conv.status = "escalated"
        ticket = SupportTicket(conversation_fk=conv.id, reason="Auto-detected escalation trigger")
        db.add(ticket)
        db.commit()
        db.refresh(ticket)
        ticket_id = ticket.id

        transcript = "\n".join(f"{m['role']}: {m['content']}" for m in session_store.get_history(conv.id))
        notify_ticket_created.delay(ticket.id, conv.id, client.name, ticket.reason, transcript)
    else:
        db.commit()

    return ChatResponse(conversation_id=conv.id, reply=reply, escalated=escalate, ticket_id=ticket_id)


@router.post("/message", response_model=ChatResponse)
def send_message(
    req: ChatRequest,
    db: Session = Depends(get_db),
    client: Client = Depends(get_current_client),
):
    """Single request/response turn — what a mobile app or a simple web form would call."""
    print("*********************chat")
    conv = _get_or_create_conversation(db, client, req)
    return _handle_turn(db, client, conv, req.message)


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
            result = _handle_turn(db, client, conv, user_message)
            await websocket.send_json(result.model_dump())

    except WebSocketDisconnect:
        pass
    finally:
        db.close()
