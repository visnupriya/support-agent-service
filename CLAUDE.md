# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
docker compose up --build        # api (:8001), celery worker, mysql (:3306), redis (:6379)
docker compose logs -f api       # app logs
docker compose restart api       # code is bind-mounted (./:/app), so restart is enough for most edits
curl http://localhost:8001/health

# Celery worker only
celery -A app.services.celery_app worker -l info

# Seed the knowledge base from the toxicology scope doc
JWT_SECRET=... CLIENT_ID=vtoxportal-web ./ingest_scope.sh
```

There is no test suite, linter, or formatter configured. Schema changes apply via
`Base.metadata.create_all` on startup (`app/main.py`) — `alembic/` is an empty placeholder,
so **adding a column requires dropping/altering the table manually**; `create_all` will not
migrate an existing table.

Port note: the Dockerfile `CMD`/`EXPOSE` uses 8000, but `docker-compose.yml` overrides the
command to 8001 and that's the port everything (README, `ingest_scope.sh`) assumes locally.

## Architecture

Multi-tenant FastAPI service: one deployment serves many consuming apps ("clients"), each with
its own API key, system prompt, knowledge base, and conversation history.

**One turn, end to end** (`_handle_turn`, `app/api/routes_chat.py`):

```
  widget.js / mobile app
        │  POST /v1/chat/message   (X-Client-Id + X-Api-Key)
        ▼
 ┌───────────────────────────────────────────────────────────────────┐
 │ FastAPI — _handle_turn()  [async]                                 │
 │                                                                   │
 │  1. jev_triage.triage_message() ────────► api.typesafe.ai         │
 │     await, 5s timeout, FAIL-OPEN                 /v1/systemone    │
 │         │                                                         │
 │         ├─ should_escalate? ─yes─► ticket ─► Celery ─► Slack/webhook
 │         │                          └─► return canned reply (no Claude call)
 │         │ no                                                      │
 │         └─ should_fetch_db? ─yes─► db_lookup.fetch_record ─► client's
 │                 (threadpool)          read-only DB                │
 │         ▼                                                         │
 │  2. session_store.get_history()  ◄──────► Redis (last N turns)    │
 │         ▼                                                         │
 │  3. claude_client.get_reply()  ◄────────► Anthropic API           │
 │         │   (threadpool — SDK is sync)      ▲                     │
 │         │   tool rounds, max 3: ────────────┤                     │
 │         │     search_knowledge_base ─► rag.py (local embeddings)  │
 │         │     fetch_record ──────────► client's read-only DB      │
 │         ▼                                                         │
 │  4. _record_turn(): messages + usage_records ─► MySQL             │
 │                     append_message ──────────► Redis              │
 │         ▼                                                         │
 │  5. needs_escalation(reply)? ─yes─► ticket ─► Celery ─► Slack     │
 └───────────────────────────────────────────────────────────────────┘
```

Two escalation triggers, deliberately: Jev sees only the user's message (step 1), the keyword
check sees the generated reply (step 5). Neither alone is sufficient.

`WS /v1/chat/ws` runs the same `_handle_turn`; it takes credentials as query params because
browsers cannot set headers on a WS handshake. Auth for both:
`get_current_client` (`app/core/security.py`) resolves `X-Client-Id` + `X-Api-Key` against the
sha256 hash in `clients`; admin routes instead compare `X-Admin-Key` to `JWT_SECRET`.

**Two storage layers, deliberately.** MySQL (`messages`) is the durable transcript; Redis
(`app/services/session_store.py`, key `conv:{id}:history`) is the bounded context window fed to
Claude — last `MAX_HISTORY_MESSAGES` turns, TTL `SESSION_TTL_SECONDS`. Both must be written on
every turn or the next turn loses context.

**Tool use** (`app/services/claude_client.py`) is where the agent's capabilities come from.
`_build_tools` decides per-client, per-request which tools exist:
- `search_knowledge_base` — attached only if the client has ≥1 ingested chunk. Backed by
  `app/services/rag.py`: brute-force cosine similarity in Python over every `knowledge_chunks`
  row for that client. Embeddings are local (fastembed / `BAAI/bge-small-en-v1.5`, 384-dim,
  pre-downloaded at image build) — no external embedding API.
- `fetch_record` — attached only if `client.db_enabled` and table configs exist.

The tool loop runs at most `MAX_TOOL_ROUNDS` (3) rounds, then makes one final tool-less call.

**`fetch_record` security model** (`app/services/db_lookup.py`) — this is the sensitive part.
Table, key column, and column names come *only* from the client's stored `db_lookup_config`
JSON, are regex-validated as identifiers, and produce exactly
`SELECT <cols> FROM <table> WHERE <key> = :id LIMIT 1`. The model and the end user can only
supply the bound parameter value. Never widen this to accept model-supplied SQL, joins, or
table names. Engines are cached per `client.id`; call `db_lookup.invalidate_engine()` after
any credential change (see `routes_admin.set_database_config`).

**Knowledge ingestion** is admin-only: `POST .../knowledge` (raw text) or
`.../knowledge/upload` (PDFs via pypdf). Re-ingesting a source *appends* — delete by `source`
first when replacing content.

## Triage (uncommitted)

`app/services/jev_triage.py` pre-classifies each inbound message via the TypeSafe "Jev" API
(`POST https://api.typesafe.ai/v1/systemone`) before Claude is called, driving two shortcuts in
`_handle_turn`:

- `should_escalate` (urgent or angry) hands off to a human immediately, without a model call.
- `should_fetch_db` pre-fetches the referenced record and appends it to the prompt, saving a
  `fetch_record` tool round.

**The API contract is not obvious — read `GET https://api.typesafe.ai/openapi.json` before
changing `QUESTIONS`.** Question types are `noul` (yes/no), `choice` (one of `criteria`) and
`score` (ordered rubric); `boolean`/`enum`/`string` are rejected with an unhelpful
`400 {"error_type":"api_usage_error","message":"Invalid request."}`. Gotchas:

- A `noul` answer is a **probability**, not a boolean — compare against the module's
  thresholds, never `bool(...)`, which is `True` for 0.04.
- A `choice` answer's `confidence` can be low while the winning option's probability is
  decisive, so escalation reads `probabilities["angry"]`, not `confidence`.
- There is **no free-text answer type**, so the account id is extracted locally by `_ID_RE`.
- `should_fetch_db` is deliberately *not* gated on `topic`: Jev classifies "where is my order
  ORD-4471" as `other`, which is exactly the case the lookup exists for.

Triage is **advisory and fail-open**: an empty `JEV_API_KEY`, a timeout, or a bad response
degrades to a neutral decision and the normal Claude path runs. The post-reply keyword check
(`claude_client.needs_escalation`) is still the second escalation trigger, since triage only
sees the user's message.

**Checking whether triage is actually live** (fail-open hides outages — an empty
`JEV_API_KEY` and a calm message both produce an all-`False` decision):

```bash
docker compose exec -T api python -c "
import asyncio, httpx
from app.config import get_settings
from app.services import jev_triage as t
s = get_settings()
print('key configured :', bool(s.jev_api_key))
r = httpx.get('https://api.typesafe.ai/v1/models', headers={'Authorization': f'Bearer {s.jev_api_key}'}, timeout=15)
print('auth check     :', r.status_code, '(200 = key valid)')
d = asyncio.run(t.triage_message('This is outrageous, I demand a refund NOW!', 'probe'))
d2 = asyncio.run(t.triage_message('hi, what are your shipping options?', 'probe'))
print('VERDICT:', 'working' if d.should_escalate and not d2.should_escalate else 'NOT discriminating')
"
```

End-to-end, use a message with no word from `ESCALATION_KEYWORDS` in it (otherwise the keyword
trigger fires and you learn nothing about Jev) and expect `escalated: true` with a ticket id.

`_handle_turn` is `async` for the triage HTTP call, so the blocking work inside it
(`get_reply`, the cross-database `fetch_record`) goes through `run_in_threadpool` — keep it
that way when adding to this path.

## Jev: what it is good and bad at

Rule of thumb: **Jev decides *whether*, Claude decides *what*.** If you can enumerate every
possible answer before seeing the message, it is a Jev question; otherwise it is Claude's.

**Good at**

- **Numbers you can threshold and audit.** Every answer is a probability, so decisions are
  tunable in one place (`URGENT_THRESHOLD` et al.) rather than buried in prose.
- **Cannot invent a category.** A `choice` answer is always one of your `criteria` keys, so no
  output parsing, no JSON repair, no hallucinated label.
- **Several questions per call.** The four questions in `QUESTIONS` cost one HTTP round trip.
- **Can skip the Claude call entirely.** The escalation path returns without touching
  Anthropic — the angriest user gets the fastest response.
- **Cheap per call** — ~600 input / ~135 output tokens observed, since no conversation history
  is sent, only the single message.

**Bad at / watch out for**

- **No free-text extraction.** There is no string answer type, so pulling an order id out of a
  message falls to `_ID_RE`, a local regex — the most fragile part of this path.
- **No conversation context.** `state` is one message. Jev cannot judge a reply, spot a
  multi-turn escalation, or use anything from Redis — hence the second keyword trigger.
- **The taxonomy must be right up front.** Observed misfit: "where is my order ORD-4471"
  classifies as `topic: other` at 0.99, which is why `should_fetch_db` ignores `topic`.
- **On the critical path of every turn.** It only pays for itself on the escalation and
  prefetch paths; for an ordinary question it is added latency and tokens. Options if that
  bites: run it only on a conversation's first message, or `asyncio.gather` it with the Claude
  call and discard the reply when it says escalate.
- **Opaque failures.** Any schema mistake returns
  `400 {"error_type":"api_usage_error","message":"Invalid request."}` with no field pointer.
  Pydantic-level errors (422) are specific; semantic ones are not.
- **Thresholds are uncalibrated.** 0.70 / 0.60 were chosen so escalation needs a clear signal,
  not tuned against real traffic. Revisit them with logged probabilities before trusting them.
- **A third-party dependency in the request path**, mitigated only by fail-open — which also
  means an outage is silent: a dead Jev and a calm message both yield an all-`False` decision.
  Verify with the probe in the Triage section, not by the absence of errors.

## Message ordering

`messages.created_at` is `DATETIME(6)`, not plain `DATETIME`. Both messages of a turn insert
within the same second, and whole-second MySQL `DATETIME` made them tie, so
`GET /v1/chat/conversations/{id}` returned the assistant's reply before the user's question.
The `Conversation.messages` relationship additionally breaks ties with a CASE putting `user`
first, which repairs rows written before the precision change. Do not order on `role`
directly — it is a MySQL `ENUM` and sorts by declaration index (`user`=1, `assistant`=2)
rather than alphabetically, so the direction differs between MySQL and SQLite.

The column was widened with `ALTER TABLE messages MODIFY created_at DATETIME(6) NOT NULL`;
`create_all` does not apply it, so a fresh deployment against an existing database needs that
statement run by hand.

## Conventions

- Settings are a single pydantic `Settings` (`app/config.py`) read from `.env` via
  `get_settings()` (lru_cached). Add new config there rather than reading `os.environ`.
- Services in `app/services/` are plain modules taking an explicit `Session` — no DI container,
  no repository layer. Routes own the transaction (`db.commit()`).
- CORS is wide open at the FastAPI layer; `Client.allowed_origin` is stored but not enforced.
