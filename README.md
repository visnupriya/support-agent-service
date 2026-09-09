# Support Agent Microservice

A standalone AI customer-support agent you run once and plug into any number of
web or mobile apps. Each consuming app registers as a **client**, gets an API
key, and talks to the service over REST (or WebSocket, for live chat feel).
The service owns the conversation history, escalation logic, and human-handoff
notifications — the frontend just renders messages.

## Architecture

```
                 ┌─────────────────────┐
 Web app  ─────▶ │                     │
 (widget.js)     │                     │      ┌──────────┐
                 │   FastAPI service   │─────▶│  Claude  │
 Mobile app ───▶ │  (this repo)        │      └──────────┘
 (REST calls)    │                     │
                 │  ┌────────┐┌──────┐ │
                 │  │ MySQL  ││Redis │ │
                 │  └────────┘└──────┘ │
                 └──────────┬──────────┘
                            │ escalations
                            ▼
                    Celery worker ──▶ Slack / ticket webhook
```

- **MySQL** — durable record of clients, conversations, messages, tickets.
- **Redis** — fast rolling context window per conversation (last N turns), so
  each Claude call doesn't have to hit the DB.
- **Celery + Redis broker** — async, retried delivery of escalation
  notifications (Slack, a ticketing webhook, etc.) so the chat response
  doesn't wait on them.
- **Client isolation** — every consuming app has its own `client_id` /
  `api_key`, its own system prompt, and its own conversation history. One
  deployment can serve many products.

## Running it

```bash
cp .env.example .env
# fill in ANTHROPIC_API_KEY, JWT_SECRET, etc.
docker compose up --build
```

This starts: `api` (port 8000), `worker` (Celery), `db` (MySQL), `redis`.

Check it's alive: `curl http://localhost:8001/health`

## Registering a client app

Every web or mobile app that wants to use the agent needs credentials.
Create one via the admin endpoint (protected by `JWT_SECRET` as `X-Admin-Key`):

```bash
curl -X POST http://localhost:8001/v1/admin/clients \
  -H "X-Admin-Key: $JWT_SECRET" \
  -H "Content-Type: application/json" \
  -d '{
        "client_id": "acme-web",
        "name": "Acme Website",
        "allowed_origin": "https://acme.com",
        "system_prompt": "You support Acme Inc customers. Be concise and friendly."
      }'
```

Response (shown once — store it):
```json
{ "client_id": "acme-web", "api_key": "AbC123..." }
```

Alternatively, set `SEED_CLIENTS` in `.env` to auto-create clients on boot
(handy for local dev — see `.env.example`).

## Integrating a web app

Drop the widget script tag in, pointed at your deployment:

```html
<script src="https://your-service.example.com/widget/widget.js"
        data-api-base="https://your-service.example.com"
        data-client-id="acme-web"
        data-api-key="AbC123..."></script>
```

That's it — a chat bubble appears, and it calls `POST /v1/chat/message`
under the hood. `widget/widget.js` is plain JS with no build step; copy it
onto your own CDN/static host, or serve it directly from this service.

For a more "live" feel, the widget could instead open
`wss://your-service.example.com/v1/chat/ws?client_id=...&api_key=...` — the
WebSocket route is already implemented (`app/api/routes_chat.py`), the
bundled widget just uses plain REST for simplicity.

## Integrating a mobile app (iOS / Android / React Native / Flutter)

No SDK needed — call the REST API directly:

```
POST https://your-service.example.com/v1/chat/message
Headers:
  X-Client-Id: acme-mobile
  X-Api-Key: <key>
  Content-Type: application/json
Body:
  {
    "message": "Where's my order?",
    "conversation_id": null,          // omit/null on first message
    "external_user_id": "user_9231",  // your own user id, optional — useful for ticket routing
    "channel": "mobile"
  }
```

Response:
```json
{
  "conversation_id": "b6b6...",
  "reply": "Could you share your order number so I can look into it?",
  "escalated": false,
  "ticket_id": null
}
```

Store `conversation_id` locally (e.g. in app storage) and send it on every
subsequent message so the agent keeps context. Register a separate
`client_id` per platform (e.g. `acme-ios`, `acme-android`) if you want
separate rate limits or system prompts, or share one `client_id` across
both — your call.

Fetching past history for a conversation:
```
GET /v1/chat/conversations/{conversation_id}
Headers: X-Client-Id / X-Api-Key
```

## How escalation works

`app/services/claude_client.py` checks the user's message and the model's
reply against a configurable keyword list (`ESCALATION_KEYWORDS` in `.env`)
— things like "refund", "speak to a human", "cancel my account". You'll
likely want to replace/extend this with something smarter (e.g. asking
Claude to classify intent, or checking sentiment) — the hook point is
`needs_escalation()`, called once per turn in `routes_chat.py`.

When it fires:
1. The conversation is marked `escalated` and a `SupportTicket` row is created.
2. `notify_ticket_created` is queued on Celery (non-blocking) and posts to
   `SUPPORT_TICKET_WEBHOOK_URL` and/or `SLACK_WEBHOOK_URL` with the full
   transcript. Swap in Zendesk/Freshdesk/Ritten.io calls there as needed.
3. The API response includes `"escalated": true` and a `ticket_id` so the
   frontend can show a "we've looped in a human" message.

## Knowledge base (RAG) — recommended for FAQs, policies, docs

This is the easier and safer path for most support content: ingest text once,
and the agent searches it via embeddings instead of needing live access to
your app's database. No DB credentials, no cross-container networking, no
read-only user to provision — just text in, searchable answers out.

**Ingest content:**

```bash
curl -X POST http://localhost:8001/v1/admin/clients/acme-web/knowledge \
  -H "X-Admin-Key: $JWT_SECRET" \
  -H "Content-Type: application/json" \
  -d '{
        "source": "shipping-faq",
        "content": "Standard shipping takes 5-7 business days. Express shipping takes 1-2 business days and costs $15. We ship to all 50 US states..."
      }'
```

Call this once per document/FAQ/policy page. Longer content is automatically
chunked (~800 characters per chunk, paragraph-aware) and embedded locally —
no external embedding API, no API key needed for this part; it runs a small
ONNX model (`BAAI/bge-small-en-v1.5`) inside the container.

**Check what's ingested:** `GET http://localhost:8001/v1/admin/clients/acme-web/knowledge` →
`{"total_chunks": 12}`

**Replace/remove content:** `DELETE /v1/admin/clients/acme-web/knowledge?source=shipping-faq`
(omit `source` to wipe everything for that client).

**How it's used:** the model gets a `search_knowledge_base` tool automatically
once a client has any ingested content — same tool-use pattern as the DB
lookup below, just backed by cosine similarity over stored embeddings
instead of SQL. It decides on its own when a question warrants a search.

This and the database lookup aren't mutually exclusive — a client can have
either, both, or neither. Use the knowledge base for anything that doesn't
change per-user (policies, how-tos, product info); reach for the database
lookup only when you actually need live, per-customer data (a specific
order's current status) that a static doc can't capture.

**Scaling note:** retrieval is brute-force cosine similarity over MySQL rows,
computed in Python at query time. That's fine up to a few thousand chunks;
past that, swap `app/services/rag.py`'s `retrieve()` for a real vector index
(pgvector, a hosted vector DB) — the ingestion/tool-use interface around it
wouldn't need to change.

## Connecting a client's own database (record lookups)

By default the agent only knows what's in the conversation. If you want it
to answer "where's my order #4471" with a real answer, point it at a
**read-only** slice of your app's database:

```bash
curl -X PUT http://localhost:8001/v1/admin/clients/acme-web/database \
  -H "X-Admin-Key: $JWT_SECRET" \
  -H "Content-Type: application/json" \
  -d '{
        "enabled": true,
        "connection_url": "mysql+pymysql://readonly_user:pw@acme-db-host:3306/acme_app",
        "tables": [
          {
            "name": "order",
            "table": "orders",
            "key_column": "order_id",
            "columns": ["order_id", "status", "eta", "total"],
            "description": "Look up an order by its order ID"
          }
        ]
      }'
```

What this gets you:
- The model is given a `fetch_record` tool scoped only to the `name`s you
  listed (here, just `order`). It decides on its own when a user's question
  warrants a lookup.
- Table/column/key names come **only** from this config — never from the
  user's message or the model's output — so there's no SQL injection surface
  from either side. The user-supplied value (e.g. the order ID) is only ever
  bound as a query parameter.
- Only `SELECT <allowed columns> FROM <table> WHERE <key_column> = :id LIMIT 1`
  is possible. No joins, no arbitrary SQL, no writes.

**Security notes — please actually do these:**
- `connection_url` should be a **read-only** database user with `SELECT`
  grants on only the tables you're listing here — not your app's main
  credentials. If that user is compromised via this service, it should be
  able to read a handful of columns and nothing else.
- Use `mysql+pymysql://...?ssl=true` (or your driver's TLS option) if the
  database isn't on a private network the API container already trusts.
- The connection string is stored in this service's own MySQL database as
  plaintext right now — fine for a private VPC, not fine for a public
  deployment. Swap `Client.db_connection_url` for a secrets-manager
  reference (AWS Secrets Manager, etc.) before going to production with
  untrusted operators.
- `GET /v1/admin/clients/{id}/database` never returns the connection string,
  only the table config, so it's safe to call from tooling/dashboards.

To turn it off: `DELETE /v1/admin/clients/{client_id}/database`.

## What's stubbed vs. production-ready

- **Ready**: auth per client, conversation persistence, Redis context window,
  async escalation notifications, CORS, Docker Compose stack.
- **You'll want to add before production**:
  - Per-client rate limiting (e.g. via `slowapi` or a Redis token bucket).
  - Per-origin CORS enforcement (currently wide-open at the FastAPI layer;
    `Client.allowed_origin` is stored but not yet enforced — check it in a
    middleware keyed off `X-Client-Id`).
  - Alembic migrations instead of `create_all` (there's an empty `alembic/`
    dir ready for `alembic init`).
  - A real knowledge-base/RAG lookup if you want the agent grounded in your
    docs rather than just system-prompt instructions.
  - Store `db_connection_url` in a secrets manager rather than in this
    service's own database (see the database-lookup section above).
  - TLS termination (put this behind nginx/ALB — the containers here speak
    plain HTTP).
