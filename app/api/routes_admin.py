from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.db import get_db
from app.core.security import require_admin, generate_api_key, hash_api_key
from app.models.db_models import Client
from app.models.schemas import ClientCreate, ClientCreated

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
