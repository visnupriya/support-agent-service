import logging
import re
from dataclasses import dataclass

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)
settings = get_settings()

# Jev answers yes/no questions with a probability, not a boolean — these are the
# cutoffs at which we act on one. Escalating to a human is the expensive, hard to
# undo direction, so it takes a clear signal rather than a bare majority.
URGENT_THRESHOLD = 0.70
ANGRY_THRESHOLD = 0.60
HAS_ID_THRESHOLD = 0.70

# Jev has no free-text answer type, so the id itself is pulled out locally.
# Deliberately conservative: a miss just means Claude's own fetch_record tool
# asks for the id, which is the pre-triage behaviour.
_ID_RE = re.compile(r"\b(?:[A-Z][A-Z0-9]{1,}[-_]\d{2,}|\d{5,})\b")


@dataclass
class TriageDecision:
    is_urgent: bool
    sentiment: str  # "positive", "neutral", "negative", "angry"
    topic: str  # "billing", "technical", "feature", "bug", "other"
    has_account_id: bool
    account_id: str  # id found in the message, "" if none
    should_escalate: bool
    should_fetch_db: bool


def _neutral() -> TriageDecision:
    """Fallback when triage is disabled or unavailable — let the normal Claude path handle it."""
    return TriageDecision(
        is_urgent=False,
        sentiment="neutral",
        topic="other",
        has_account_id=False,
        account_id="",
        should_escalate=False,
        should_fetch_db=False,
    )


QUESTIONS = {
    "is_urgent": {
        "type": "noul",
        "instructions": "Does this message convey urgency, frustration, or an emergency?",
        "criteria": {
            "true": "The user needs help immediately or is escalating",
            "false": "A routine question that can wait for a normal reply",
        },
    },
    "sentiment": {
        "type": "choice",
        "instructions": "What is the emotional tone of this message?",
        "criteria": {
            "positive": "Pleased, grateful, or complimentary",
            "neutral": "Matter-of-fact, asking a plain question",
            "negative": "Dissatisfied or complaining, but civil",
            "angry": "Hostile, furious, or threatening to escalate",
        },
    },
    "topic": {
        "type": "choice",
        "instructions": "What is the user asking about?",
        "criteria": {
            "billing": "Charges, invoices, refunds, payment methods",
            "technical": "Something not working, errors, access problems",
            "feature": "A request for functionality that does not exist",
            "bug": "Reporting incorrect behaviour in the product",
            "other": "Anything else, including questions about a specific order or record",
        },
    },
    "has_account_id": {
        "type": "noul",
        "instructions": "Did the user provide an order ID, account number, or record ID?",
        "criteria": {
            "true": "A concrete identifier is present in the message",
            "false": "No identifier given",
        },
    },
}


async def triage_message(user_message: str, client_id: str) -> TriageDecision:
    """
    Classify an inbound message before it reaches Claude, so we can escalate an
    angry or urgent user immediately and pre-fetch their record when they've given
    us an id. Triage is advisory: any failure degrades to a neutral decision
    rather than failing the user's turn.
    """
    if not settings.jev_api_key:
        return _neutral()

    payload = {"model": settings.jev_model, "state": user_message, "questions": QUESTIONS}
    print(f"Jev triage payload: {payload}--------")  # Debugging line to print the payload

    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                settings.jev_api_url,
                headers={"Authorization": f"Bearer {settings.jev_api_key}"},
                json=payload,
                timeout=settings.jev_timeout_seconds,
            )
            resp.raise_for_status()
            answers = resp.json()["answers"]
            print(f"Jev triage answers: {answers}--------")  # Debugging line to print the answers
    except (httpx.HTTPError, ValueError, KeyError):
        logger.exception("Jev triage failed for client=%s — continuing untriaged", client_id)
        return _neutral()

    # A noul answer is P(yes); a choice answer carries per-option probabilities.
    urgent_p = answers.get("is_urgent", {}).get("noul", 0.0)
    has_id_p = answers.get("has_account_id", {}).get("noul", 0.0)
    sentiment_probs = answers.get("sentiment", {}).get("probabilities", {})
    sentiment = answers.get("sentiment", {}).get("choice", "neutral")
    topic = answers.get("topic", {}).get("choice", "other")

    match = _ID_RE.search(user_message)
    account_id = match.group(0) if match else ""
    has_account_id = has_id_p >= HAS_ID_THRESHOLD and bool(account_id)

    return TriageDecision(
        is_urgent=urgent_p >= URGENT_THRESHOLD,
        sentiment=sentiment,
        topic=topic,
        has_account_id=has_account_id,
        account_id=account_id,
        should_escalate=urgent_p >= URGENT_THRESHOLD
        or sentiment_probs.get("angry", 0.0) >= ANGRY_THRESHOLD,
        # Not gated on topic: Jev classifies "where is my order ORD-4471" as
        # `other`, which is exactly the case the lookup exists for.
        should_fetch_db=has_account_id,
    )
