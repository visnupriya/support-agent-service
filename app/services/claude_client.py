from anthropic import Anthropic
from tenacity import retry, stop_after_attempt, wait_exponential

from app.config import get_settings

settings = get_settings()
_client = Anthropic(api_key=settings.anthropic_api_key)

DEFAULT_SYSTEM_PROMPT = """You are a helpful, concise customer support agent embedded in a web or mobile app.
- Answer using only what you can reasonably infer from the conversation; do not invent order numbers, \
account details, or policies you were not given.
- If the user's request needs account access, a refund, or anything you cannot safely resolve yourself, \
say so plainly and let them know you're connecting them with a human.
- Keep replies short and plain — this is a chat widget, not an essay.
"""


def _keywords() -> list[str]:
    return [k.strip().lower() for k in settings.escalation_keywords.split(",") if k.strip()]


def needs_escalation(user_message: str, assistant_reply: str) -> bool:
    text = f"{user_message} {assistant_reply}".lower()
    return any(kw in text for kw in _keywords())


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=1, max=8))
def get_reply(history: list[dict], user_message: str, system_prompt: str | None = None) -> str:
    """
    history: list of {"role": "user"|"assistant", "content": str}, oldest first.
    Calls the Anthropic API and returns the assistant's plain-text reply.
    """
    messages = history + [{"role": "user", "content": user_message}]

    response = _client.messages.create(
        model=settings.anthropic_model,
        max_tokens=1024,
        system=system_prompt or DEFAULT_SYSTEM_PROMPT,
        messages=messages,
    )

    parts = [block.text for block in response.content if block.type == "text"]
    return "\n".join(parts).strip() or "Sorry, I wasn't able to generate a response — please try again."
