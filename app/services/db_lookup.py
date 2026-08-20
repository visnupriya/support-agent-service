import json
import re
import logging

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from app.models.db_models import Client

logger = logging.getLogger(__name__)

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# One cached engine per client so we're not reconnecting on every message.
# Keyed by client.id (not the connection string) so a credential rotation
# picks up cleanly on next admin update (see routes_admin.set_database_config).
_engine_cache: dict[str, Engine] = {}


class LookupError(Exception):
    pass


def _validate_identifier(name: str, what: str) -> str:
    if not _IDENTIFIER_RE.match(name):
        raise LookupError(f"Invalid {what} name in lookup config: {name!r}")
    return name


def get_engine(client: Client) -> Engine:
    if client.id not in _engine_cache:
        if not client.db_connection_url:
            raise LookupError("No database connection configured for this client")
        # pool_pre_ping avoids handing back a dead connection after the remote DB restarts;
        # small pool since this is a side lookup, not the primary app traffic.
        _engine_cache[client.id] = create_engine(
            client.db_connection_url, pool_pre_ping=True, pool_recycle=280, pool_size=3, max_overflow=2
        )
    return _engine_cache[client.id]


def invalidate_engine(client_id: str) -> None:
    engine = _engine_cache.pop(client_id, None)
    if engine:
        engine.dispose()


def get_table_configs(client: Client) -> list[dict]:
    if not client.db_lookup_config:
        return []
    return json.loads(client.db_lookup_config)


def build_tool_definition(client: Client) -> dict | None:
    """Anthropic tool-use schema for fetch_record, scoped to this client's allowlisted tables."""
    tables = get_table_configs(client)
    if not client.db_enabled or not tables:
        return None

    lookup_names = [t["name"] for t in tables]
    lines = []
    for t in tables:
        desc = t.get("description") or f"looks up a row from {t['table']}"
        lines.append(f"- {t['name']}: {desc}")
    descriptions = "\n".join(lines)

    return {
        "name": "fetch_record",
        "description": (
            "Look up a single real record from the customer's account/order data. "
            f"Available lookups:\n{descriptions}\n"
            "Only use this when the user references something specific (an order, an account) "
            "that you'd otherwise have to guess at."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "lookup": {"type": "string", "enum": lookup_names, "description": "Which lookup to use"},
                "id": {"type": "string", "description": "The record's identifier, as given by the user"},
            },
            "required": ["lookup", "id"],
        },
    }


def fetch_record(client: Client, lookup_name: str, record_id: str) -> dict | str:
    """
    Executes an allowlisted, read-only, single-row lookup:
      SELECT <allowed columns> FROM <table> WHERE <key_column> = :id LIMIT 1
    Table/column/key names come only from the client's stored config, never
    from the model or the end user — the user-supplied value is only ever
    bound as a parameter, never interpolated into the query string.
    """
    tables = get_table_configs(client)
    config = next((t for t in tables if t["name"] == lookup_name), None)
    if not config:
        return f"Unknown lookup '{lookup_name}'"

    table = _validate_identifier(config["table"], "table")
    key_column = _validate_identifier(config["key_column"], "key_column")
    columns = [_validate_identifier(c, "column") for c in config["columns"]]

    select_cols = ", ".join(f"`{c}`" for c in columns)
    query = text(f"SELECT {select_cols} FROM `{table}` WHERE `{key_column}` = :record_id LIMIT 1")

    try:
        engine = get_engine(client)
        with engine.connect() as conn:
            row = conn.execute(query, {"record_id": record_id}).mappings().first()
    except LookupError:
        raise
    except Exception as exc:  # connection errors, bad config, etc. — never leak internals to the model
        logger.exception("fetch_record failed for client=%s lookup=%s", client.client_id, lookup_name)
        return "Lookup temporarily unavailable — please continue without it or offer to escalate."

    if not row:
        return f"No {lookup_name} found for id '{record_id}'"

    return dict(row)
