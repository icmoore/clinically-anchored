"""What happened to an email after SES accepted it: reading SES's reports, keeping them
(`email_delivery_events`, migration 22) and saying where one message stands.

An SES report carries the recipient's address, the subject and the headers of the email, and a
bounce adds the receiving server's diagnostic text, which often repeats the address. Only these
are taken from it: SES's message id, the outcome, when it happened, and SES's bounce or complaint
type. Nothing else is stored or logged.
"""

import logging
import re
from datetime import UTC, datetime

logger = logging.getLogger(__name__)

TABLE = "email_delivery_events"
DELIVERED, BOUNCED, COMPLAINED = "delivered", "bounced", "complained"
# What the account page is told (schemas.InviteEmailOut.delivery).
BOUNCED_TEMPORARY = "bounced_temporary"

_BOUNCE_TYPES = ("Permanent", "Transient", "Undetermined")
_MESSAGE_ID = re.compile(r"^[A-Za-z0-9._<>@=+-]{1,200}$")
_SUBTYPE = re.compile(r"^[A-Za-z-]{1,100}$")
_EVENTS = {"Delivery": ("delivery", DELIVERED), "Bounce": ("bounce", BOUNCED),
           "Complaint": ("complaint", COMPLAINED)}


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _code(value: object) -> str | None:
    """One of SES's short type names, or None: free text never gets through."""
    return value if isinstance(value, str) and _SUBTYPE.match(value) else None


def _when(*candidates: object) -> str:
    for value in candidates:
        if isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value)
            except ValueError:
                continue
            if parsed.tzinfo is not None:
                return parsed.astimezone(UTC).isoformat()
    return datetime.now(UTC).isoformat()


def row_from_event(event: object, sent_by_sns: object = None) -> dict | None:
    """The row to keep for one SES event ("configuration set" publishing), or None for anything
    else: other event types, SNS's own test message, a complaint report that says "not spam", or
    a report without a usable message id. `sent_by_sns` (the SNS timestamp) is the time used if
    the event has none."""
    event = _object(event)
    kind = event.get("eventType")
    if not isinstance(kind, str) or kind not in _EVENTS:
        return None
    section_name, outcome = _EVENTS[kind]
    section = _object(event.get(section_name))
    message_id = _object(event.get("mail")).get("messageId")
    if not isinstance(message_id, str) or not _MESSAGE_ID.match(message_id):
        logger.warning("SES %s report without a usable message id: ignored", kind)
        return None
    row = {
        "provider_message_id": message_id,
        "outcome": outcome,
        "bounce_type": None,
        "bounce_subtype": None,
        "complaint_type": None,
        "occurred_at": _when(section.get("timestamp"), sent_by_sns),
    }
    if outcome == BOUNCED:
        kind_of_bounce = section.get("bounceType")
        row["bounce_type"] = kind_of_bounce if kind_of_bounce in _BOUNCE_TYPES else "Undetermined"
        row["bounce_subtype"] = _code(section.get("bounceSubType"))
    if outcome == COMPLAINED:
        row["complaint_type"] = _code(section.get("complaintFeedbackType"))
        if row["complaint_type"] == "not-spam":
            return None
    return row


def record(supabase, row: dict) -> bool:
    """Keep one report. False if it was already there (SNS delivers at least once). Any other
    database error raises."""
    try:
        supabase.table(TABLE).insert(row).execute()
    except Exception as exc:
        if "email_delivery_events_once" in str(exc):
            return False
        raise
    return True


def summarize(rows: list[dict]) -> tuple[str, str] | None:
    """(delivery, when) for one message's reports, or None if there are none. When there are
    several, the one that matters most to the clinic wins: a complaint, then a permanent bounce,
    then a delivery, then a bounce that may be temporary (an automatic reply can follow a
    delivery)."""

    def rank(row: dict) -> tuple[int, str]:
        if row["outcome"] == COMPLAINED:
            return 0, COMPLAINED
        if row["outcome"] == BOUNCED and row.get("bounce_type") == "Permanent":
            return 1, BOUNCED
        if row["outcome"] == DELIVERED:
            return 2, DELIVERED
        return 3, BOUNCED_TEMPORARY

    if not rows:
        return None
    best = min(rows, key=lambda r: rank(r)[0])
    return rank(best)[1], best["occurred_at"]


def for_message(supabase, provider_message_id: str | None) -> tuple[str, str] | None:
    """summarize() for one sent email. A report that can't be read is logged and treated as none:
    the account page must still open (for example before migration 22 is applied)."""
    if not provider_message_id:
        return None
    try:
        rows = (
            supabase.table(TABLE).select("outcome, bounce_type, occurred_at")
            .eq("provider_message_id", provider_message_id).execute().data
        )
    except Exception as exc:
        logger.warning("could not read email delivery reports (%s)", type(exc).__name__)
        return None
    return summarize(rows)
