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

This starts: `api` (port 8001), `worker` (Celery), `db` (MySQL), `redis`.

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
  - TLS termination (put this behind nginx/ALB — the containers here speak
    plain HTTP).
