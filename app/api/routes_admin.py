from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from sqlalchemy import func
from sqlalchemy.orm import Session
import json

from app.db import get_db
from app.core.security import require_admin, generate_api_key, hash_api_key
from app.models.db_models import Client, Conversation
from app.models.schemas import (
    ClientCreate,
    ClientCreated,
    ClientUpdate,
    AdminClientOut,
    AdminOverview,
    DatabaseConfigIn,
    DatabaseConfigOut,
    TableLookupConfig,
    IngestRequest,
    IngestResponse,
    KnowledgeStatus,
    UploadedFileResult,
    UploadResponse,
)
from app.services import db_lookup, rag

router = APIRouter(prefix="/v1/admin", tags=["admin"], dependencies=[Depends(require_admin)])


@router.post("/clients", response_model=ClientCreated)
def create_client(payload: ClientCreate, db: Session = Depends(get_db)):
    """
    Register a new consuming app (a web site or a mobile app) and get back
    the credentials it should send as X-Client-Id / X-Api-Key on every request.
    The API key is shown once — store it in the consuming app's secrets/config.
    """
    if db.query(Client).filter(Client.client_id == payload.client_id).first():
        raise HTTPException(status_code=409, detail="client_id already exists")

    raw_key = generate_api_key()
    client = Client(
        client_id=payload.client_id,
        api_key_hash=hash_api_key(raw_key),
        name=payload.name,
        allowed_origin=payload.allowed_origin,
        system_prompt=payload.system_prompt,
    )
    db.add(client)
    db.commit()

    return ClientCreated(client_id=payload.client_id, api_key=raw_key)


@router.get("/overview", response_model=AdminOverview)
def admin_overview(db: Session = Depends(get_db)):
    clients = db.query(Client).order_by(Client.created_at.desc()).all()
    conversation_counts = dict(
        db.query(Conversation.channel, func.count(Conversation.id)).group_by(Conversation.channel).all()
    )
    rows = []
    for client in clients:
        types = sorted({conversation.channel for conversation in client.conversations})
        files = sorted({chunk.source for chunk in client.knowledge_chunks if chunk.source})
        rows.append(AdminClientOut(client_id=client.client_id, name=client.name, allowed_origin=client.allowed_origin,
            system_prompt=client.system_prompt, is_active=client.is_active, conversation_count=len(client.conversations),
            conversation_types=types, uploaded_files=files))
    return AdminOverview(total_clients=len(clients), active_clients=sum(client.is_active for client in clients),
        total_conversations=sum(conversation_counts.values()), conversation_types=conversation_counts,
        total_files=sum(len(row.uploaded_files) for row in rows), clients=rows)


@router.put("/clients/{client_id}", response_model=AdminClientOut)
def update_client(client_id: str, payload: ClientUpdate, db: Session = Depends(get_db)):
    client = db.query(Client).filter(Client.client_id == client_id).first()
    if not client:
        raise HTTPException(status_code=404, detail="not found")
    client.name, client.allowed_origin, client.system_prompt = payload.name, payload.allowed_origin, payload.system_prompt
    db.commit()
    db.refresh(client)
    types = sorted({conversation.channel for conversation in client.conversations})
    files = sorted({chunk.source for chunk in client.knowledge_chunks if chunk.source})
    return AdminClientOut(client_id=client.client_id, name=client.name, allowed_origin=client.allowed_origin,
        system_prompt=client.system_prompt, is_active=client.is_active, conversation_count=len(client.conversations),
        conversation_types=types, uploaded_files=files)


@router.delete("/clients/{client_id}")
def deactivate_client(client_id: str, db: Session = Depends(get_db)):
    client = db.query(Client).filter(Client.client_id == client_id).first()
    if not client:
        raise HTTPException(status_code=404, detail="not found")
    client.is_active = False
    db.commit()
    return {"status": "deactivated"}


@router.put("/clients/{client_id}/database", response_model=DatabaseConfigOut)
def set_database_config(client_id: str, payload: DatabaseConfigIn, db: Session = Depends(get_db)):
    """
    Point this client's agent at a read-only slice of its app database, so it
    can answer "where's my order" with a real record instead of a guess.

    Use a database user that only has SELECT on the tables you're listing —
    the connection string is stored as given, and whatever that user can do,
    the agent's fetch_record tool can do. Table/column names are validated
    against an identifier allowlist, but that's defense against typos and
    injection, not a substitute for least-privilege DB credentials.
    """
    client = db.query(Client).filter(Client.client_id == client_id).first()
    if not client:
        raise HTTPException(status_code=404, detail="not found")

    client.db_enabled = payload.enabled
    client.db_connection_url = payload.connection_url
    client.db_lookup_config = json.dumps([t.model_dump() for t in payload.tables])
    db.commit()

    db_lookup.invalidate_engine(client.id)  # drop any cached connection using the old credentials

    return DatabaseConfigOut(enabled=client.db_enabled, tables=payload.tables)


@router.delete("/clients/{client_id}/database")
def disable_database(client_id: str, db: Session = Depends(get_db)):
    client = db.query(Client).filter(Client.client_id == client_id).first()
    if not client:
        raise HTTPException(status_code=404, detail="not found")
    client.db_enabled = False
    client.db_connection_url = None
    client.db_lookup_config = None
    db.commit()
    db_lookup.invalidate_engine(client.id)
    return {"status": "disabled"}


@router.get("/clients/{client_id}/database", response_model=DatabaseConfigOut)
def get_database_config(client_id: str, db: Session = Depends(get_db)):
    client = db.query(Client).filter(Client.client_id == client_id).first()
    if not client:
        raise HTTPException(status_code=404, detail="not found")
    tables = [TableLookupConfig(**t) for t in db_lookup.get_table_configs(client)]
    return DatabaseConfigOut(enabled=client.db_enabled, tables=tables)


@router.post("/clients/{client_id}/knowledge", response_model=IngestResponse)
def ingest_knowledge(client_id: str, payload: IngestRequest, db: Session = Depends(get_db)):
    """
    Chunks, embeds, and stores a document for this client's knowledge base.
    Call this once per FAQ/policy/doc — re-ingesting the same source doesn't
    overwrite the old chunks, so clear it first (DELETE .../knowledge?source=...)
    if you're replacing content rather than adding to it.
    """
    client = db.query(Client).filter(Client.client_id == client_id).first()
    if not client:
        raise HTTPException(status_code=404, detail="not found")

    created = rag.ingest_document(db, client, payload.content, source=payload.source)
    total = rag.knowledge_base_size(db, client)
    return IngestResponse(source=payload.source, chunks_created=created, total_chunks_for_client=total)


@router.get("/clients/{client_id}/knowledge", response_model=KnowledgeStatus)
def knowledge_status(client_id: str, db: Session = Depends(get_db)):
    client = db.query(Client).filter(Client.client_id == client_id).first()
    if not client:
        raise HTTPException(status_code=404, detail="not found")
    return KnowledgeStatus(total_chunks=rag.knowledge_base_size(db, client))


@router.delete("/clients/{client_id}/knowledge")
def clear_knowledge(client_id: str, source: str | None = None, db: Session = Depends(get_db)):
    """Clears all knowledge chunks for this client, or just one `source` if given as a query param."""
    client = db.query(Client).filter(Client.client_id == client_id).first()
    if not client:
        raise HTTPException(status_code=404, detail="not found")
    deleted = rag.clear_knowledge(db, client, source=source)
    return {"deleted_chunks": deleted}


@router.post("/clients/{client_id}/knowledge/upload", response_model=UploadResponse)
async def upload_knowledge_files(
    client_id: str, files: list[UploadFile] = File(...), db: Session = Depends(get_db)
):
    """
    Ingests one or more PDFs directly — extracts text per file and chunks/embeds
    it the same way as the plain-text endpoint, using each file's name as its
    `source`. A failure on one file doesn't stop the others; check `error` on
    each result.
    """
    print("**********************")
    client = db.query(Client).filter(Client.client_id == client_id).first()
    print(f"Uploading {len(files)} files for client {client_id}")
    if not client:
        raise HTTPException(status_code=404, detail="not found")

    results: list[UploadedFileResult] = []
    for upload in files:
        filename = upload.filename or "untitled.pdf"
        if not filename.lower().endswith(".pdf"):
            results.append(UploadedFileResult(filename=filename, chunks_created=0, error="Only PDF files are supported"))
            continue
        try:
            raw = await upload.read()
            text = rag.extract_pdf_text(raw)
            if not text.strip():
                results.append(
                    UploadedFileResult(filename=filename, chunks_created=0, error="No extractable text found (scanned image PDF?)")
                )
                continue
            created = rag.ingest_document(db, client, text, source=filename)
            results.append(UploadedFileResult(filename=filename, chunks_created=created))
        except Exception as exc:
            results.append(UploadedFileResult(filename=filename, chunks_created=0, error=str(exc)))

    return UploadResponse(results=results, total_chunks_for_client=rag.knowledge_base_size(db, client))
