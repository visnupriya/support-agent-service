import httpx

from app.services.celery_app import celery_app
from app.config import get_settings

settings = get_settings()


@celery_app.task(name="notify_ticket_created", bind=True, max_retries=3, default_retry_delay=10)
def notify_ticket_created(self, ticket_id: str, conversation_id: str, client_name: str, reason: str, transcript: str):
    """
    Fires off notifications when the agent hands a conversation to a human.
    Wired up for a generic support-ticket webhook and/or Slack; add more
    integrations here (Zendesk, Freshdesk, Ritten.io, etc.) as needed.
    """
    payload = {
        "ticket_id": ticket_id,
        "conversation_id": conversation_id,
        "client": client_name,
        "reason": reason,
        "transcript": transcript,
    }

    try:
        if settings.support_ticket_webhook_url:
            httpx.post(settings.support_ticket_webhook_url, json=payload, timeout=10)

        if settings.slack_webhook_url:
            httpx.post(
                settings.slack_webhook_url,
                json={"text": f":rotating_light: New support escalation ({client_name})\nReason: {reason}\nTicket: {ticket_id}"},
                timeout=10,
            )
    except httpx.HTTPError as exc:
        raise self.retry(exc=exc)
