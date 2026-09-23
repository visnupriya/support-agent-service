from dataclasses import dataclass

from anthropic import Anthropic
from sqlalchemy.orm import Session
from tenacity import retry, stop_after_attempt, wait_exponential

from app.config import get_settings
from app.models.db_models import Client
from app.services import db_lookup, rag

settings = get_settings()
_client = Anthropic(api_key=settings.anthropic_api_key)

DEFAULT_SYSTEM_PROMPT = """You are a helpful, concise customer support agent embedded in a web or mobile app.
- Answer using only what you can reasonably infer from the conversation, the knowledge base, or a record \
lookup; do not invent order numbers, account details, or policies you were not given.
- When you have a knowledge base available, search it before answering questions about policies, \
how-tos, or product info — don't rely on general knowledge for anything client-specific.
- If the user's request needs account access, a refund, or anything you cannot safely resolve yourself, \
say so plainly and let them know you're connecting them with a human.
- Keep replies short and plain — this is a chat widget, not an essay.
"""

MAX_TOOL_ROUNDS = 3  # guards against a runaway tool-call loop

FALLBACK_REPLY = "Sorry, I wasn't able to generate a response — please try again."


@dataclass
class ReplyResult:
    """The assistant's answer plus what the turn cost, summed over every tool round."""

    reply: str
    input_tokens: int = 0
    output_tokens: int = 0


def _text_of(response) -> str:
    parts = [block.text for block in response.content if block.type == "text"]
    return "\n".join(parts).strip()

SEARCH_KB_TOOL = {
    "name": "search_knowledge_base",
    "description": (
        "Search this client's knowledge base (FAQs, policies, product docs) for content relevant "
        "to the user's question. Use this before answering anything that isn't purely conversational."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "What to search for, in the user's own terms"},
        },
        "required": ["query"],
    },
}


def _keywords() -> list[str]:
    return [k.strip().lower() for k in settings.escalation_keywords.split(",") if k.strip()]


def needs_escalation(user_message: str, assistant_reply: str) -> bool:
    text = f"{user_message} {assistant_reply}".lower()
    return any(kw in text for kw in _keywords())


def _build_tools(db: Session | None, client: Client | None) -> list[dict]:
    tools = []
    if db is not None and client is not None and rag.knowledge_base_size(db, client) > 0:
        tools.append(SEARCH_KB_TOOL)
    if client is not None:
        db_tool = db_lookup.build_tool_definition(client)
        if db_tool:
            tools.append(db_tool)
    return tools


def _run_tool(db: Session | None, client: Client, name: str, tool_input: dict) -> str:
    if name == "search_knowledge_base":
        if db is None:
            return "Knowledge base unavailable."
        results = rag.retrieve(db, client, tool_input.get("query", ""))
        if not results:
            return "No relevant knowledge base entries found."
        return "\n\n".join(f"[{r['source'] or 'kb'}] {r['content']}" for r in results)

    if name == "fetch_record":
        return str(db_lookup.fetch_record(client, tool_input.get("lookup", ""), tool_input.get("id", "")))

    return f"Unknown tool: {name}"


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=1, max=8))
def get_reply(
    history: list[dict],
    user_message: str,
    system_prompt: str | None = None,
    client: Client | None = None,
    db: Session | None = None,
) -> ReplyResult:
    """
    history: list of {"role": "user"|"assistant", "content": str}, oldest first.
    Calls the Anthropic API and returns the assistant's plain-text reply along
    with the turn's token usage. The model may call search_knowledge_base (if
    this client has ingested content) and/or fetch_record (if this client has a
    DB lookup configured) one or more times before giving its final answer.
    """
    messages = history + [{"role": "user", "content": user_message}]
    tools = _build_tools(db, client)
    input_tokens = output_tokens = 0

    for _ in range(MAX_TOOL_ROUNDS):
        create_kwargs = dict(
            model=settings.anthropic_model,
            max_tokens=1024,
            system=system_prompt or DEFAULT_SYSTEM_PROMPT,
            messages=messages,
        )
        if tools:
            create_kwargs["tools"] = tools
        response = _client.messages.create(**create_kwargs)
        input_tokens += response.usage.input_tokens
        output_tokens += response.usage.output_tokens

        if response.stop_reason != "tool_use":
            return ReplyResult(_text_of(response) or FALLBACK_REPLY, input_tokens, output_tokens)

        messages.append({"role": "assistant", "content": response.content})
        tool_results = []
        for block in response.content:
            if block.type != "tool_use":
                continue
            result = _run_tool(db, client, block.name, block.input)
            tool_results.append({"type": "tool_result", "tool_use_id": block.id, "content": result})
        messages.append({"role": "user", "content": tool_results})

    # Ran out of tool-call rounds — ask once more for a plain answer without further tool use.
    final = _client.messages.create(
        model=settings.anthropic_model,
        max_tokens=1024,
        system=system_prompt or DEFAULT_SYSTEM_PROMPT,
        messages=messages,
    )
    input_tokens += final.usage.input_tokens
    output_tokens += final.usage.output_tokens
    return ReplyResult(_text_of(final) or FALLBACK_REPLY, input_tokens, output_tokens)
