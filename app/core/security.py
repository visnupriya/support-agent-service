import hashlib
import hmac
import secrets

from fastapi import Header, HTTPException, Depends, status
from sqlalchemy.orm import Session

from app.db import get_db
from app.models.db_models import Client


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode()).hexdigest()


def generate_api_key() -> str:
    return secrets.token_urlsafe(32)


def verify_api_key(raw_key: str, stored_hash: str) -> bool:
    return hmac.compare_digest(hash_api_key(raw_key), stored_hash)


async def get_current_client(
    x_client_id: str = Header(..., alias="X-Client-Id"),
    x_api_key: str = Header(..., alias="X-Api-Key"),
    db: Session = Depends(get_db),
) -> Client:
    """
    Every request from a web/mobile app must carry:
      X-Client-Id: the client_id issued when the app was registered
      X-Api-Key:   the matching secret key
    This is what lets many different frontends plug into one shared service
    while keeping each one's conversations, prompt, and rate limits separate.
    """
    client = db.query(Client).filter(Client.client_id == x_client_id, Client.is_active.is_(True)).first()
    if not client or not verify_api_key(x_api_key, client.api_key_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid client credentials")
    return client


async def require_admin(x_admin_key: str = Header(..., alias="X-Admin-Key")):
    from app.config import get_settings

    settings = get_settings()
    if not hmac.compare_digest(x_admin_key, settings.jwt_secret):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid admin key")
