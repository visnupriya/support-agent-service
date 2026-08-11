from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.db import Base, engine, SessionLocal
from app.api import routes_chat, routes_admin
from app.core.security import hash_api_key
from app.models.db_models import Client
from app.config import get_settings

settings = get_settings()

app = FastAPI(
    title="Support Agent Microservice",
    description="Drop-in AI customer support agent — call over REST/WebSocket from any web or mobile app.",
    version="1.0.0",
)

# Wide-open by default so any registered client's frontend can call this from the browser;
# per-client origin allowlisting happens at the application layer via Client.allowed_origin
# if you want to tighten this (see routes_chat / a CORS-per-client middleware).
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(routes_chat.router)
app.include_router(routes_admin.router)

# Serves widget/widget.js at GET /widget/widget.js so the <script src="..."> tag
# in the README/quickstart works straight out of this same deployment.
app.mount("/widget", StaticFiles(directory="widget"), name="widget")


@app.on_event("startup")
def on_startup():
    Base.metadata.create_all(bind=engine)
    _seed_clients()


def _seed_clients():
    """Convenience: create initial clients from SEED_CLIENTS env var on first boot."""
    if not settings.seed_clients:
        return
    db = SessionLocal()
    try:
        for entry in settings.seed_clients.split(","):
            entry = entry.strip()
            if not entry:
                continue
            client_id, api_key, origin = (entry.split("|") + ["*", "*"])[:3]
            if db.query(Client).filter(Client.client_id == client_id).first():
                continue
            db.add(
                Client(
                    client_id=client_id,
                    api_key_hash=hash_api_key(api_key),
                    name=client_id,
                    allowed_origin=origin,
                )
            )
        db.commit()
    finally:
        db.close()


@app.get("/health")
def health():
    return {"status": "ok"}
