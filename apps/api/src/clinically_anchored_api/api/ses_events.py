"""Amazon SES's reports of what happened to an email: delivered, bounced, complained.

SES publishes them through a configuration set to an SNS topic, and SNS posts them here. The route
has no sign-in: a request is accepted only if it names the configured topic (SES_EVENTS_TOPIC_ARN)
and carries SNS's signature (core/sns.py). The api confirms the SNS subscription itself, after the
same two checks. Setup: docs/api/email.md.

SNS retries a 5xx and gives up on a 4xx, so: our own trouble (database, SNS unreachable) answers
5xx, and a report we can do nothing with is accepted and dropped.

core/delivery.py says what is kept. The request body is never stored or logged.
"""

import json
import logging

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from clinically_anchored_api.core import delivery, sns
from clinically_anchored_api.core.config import get_settings
from clinically_anchored_api.core.db import get_supabase

logger = logging.getLogger(__name__)

router = APIRouter(tags=["email delivery"])

MAX_BODY_BYTES = 512 * 1024  # an SNS message is at most 256 KB, before JSON escaping


async def _read_body(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail="Too large.")
    return bytes(body)


def _json_object(raw: str | bytes) -> dict | None:
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _handle(body: bytes) -> None:
    topic = get_settings().ses_events_topic_arn.strip()
    region = sns.topic_region(topic)
    if region is None:
        if topic:
            logger.error("SES_EVENTS_TOPIC_ARN is not an SNS topic ARN: reports are refused")
        raise HTTPException(status_code=503, detail="Email delivery reports are not configured.")
    message = _json_object(body)
    if message is None:
        raise HTTPException(status_code=400, detail="Not an SNS message.")
    if message.get("TopicArn") != topic:
        logger.warning("refused an SNS message for another topic")
        raise HTTPException(status_code=403, detail="Unknown topic.")
    try:
        if not sns.verify_signature(message, region):
            logger.warning("refused an SNS message: bad signature")
            raise HTTPException(status_code=401, detail="Bad signature.")
        kind = message["Type"]
        if kind == sns.SUBSCRIPTION_CONFIRMATION:
            if not sns.confirm_subscription(message, region):
                raise HTTPException(status_code=400, detail="Not an SNS confirmation address.")
            logger.warning("confirmed the SNS subscription for email delivery reports")
            return
    except sns.Unavailable as exc:
        logger.warning("could not reach SNS (%s): it will retry", exc)
        raise HTTPException(status_code=502, detail="Could not reach SNS.") from None
    if kind == sns.UNSUBSCRIBE_CONFIRMATION:
        # Not undone from here: if it was a mistake, subscribe again in the SNS console.
        logger.warning("SNS says this endpoint was unsubscribed: no more delivery reports")
        return

    # SNS's own test message, sent when the event destination is saved, is plain text.
    row = delivery.row_from_event(_json_object(message["Message"]), message.get("Timestamp"))
    if row is None:
        return
    try:
        new = delivery.record(get_supabase(), row)
    except Exception as exc:
        logger.error("email delivery report not saved (%s): SNS will retry", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Could not save the report.") from None
    if new and row["outcome"] != delivery.DELIVERED:
        logger.warning(
            "SES message %s: %s (%s)", row["provider_message_id"], row["outcome"],
            row["bounce_type"] or row["complaint_type"] or "no type",
        )


@router.post("/webhooks/ses-events")
async def receive_ses_event(request: Request) -> dict:
    body = await _read_body(request)
    await run_in_threadpool(_handle, body)
    return {}
