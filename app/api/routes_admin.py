from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
import json

from app.db import get_db
from app.core.security import require_admin, generate_api_key, hash_api_key
from app.models.db_models import Client
from app.models.schemas import ClientCreate, ClientCreated, DatabaseConfigIn, DatabaseConfigOut, TableLookupConfig
from app.services import db_lookup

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
