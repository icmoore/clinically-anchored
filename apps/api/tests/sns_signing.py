"""A stand-in for Amazon SNS in tests: its own RSA key and certificate, messages signed the way
SNS signs them, and no network. `Signer` points core/sns.py at that certificate, records any URL
the api tries to fetch, and sets the configured topic.

The SES events carry what real ones do (address, subject, headers, diagnostic text) so tests can
show that none of it is kept."""

import base64
import json
from datetime import UTC, datetime, timedelta

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.x509.oid import NameOID

from clinically_anchored_api.core import sns
from clinically_anchored_api.core.config import get_settings

REGION = "ca-central-1"
TOPIC = f"arn:aws:sns:{REGION}:123456789012:ses-events-test"
CERT_URL = f"https://sns.{REGION}.amazonaws.com/SimpleNotificationService-test.pem"
SUBSCRIBE_URL = f"https://sns.{REGION}.amazonaws.com/?Action=ConfirmSubscription&Token=secret-token"
URL = "/webhooks/ses-events"


def _certificate(key) -> bytes:
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "sns.amazonaws.com")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(Encoding.PEM)


_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_PEM = _certificate(_KEY)


class Signer:
    topic = TOPIC
    ADDRESS = "pat@mail.org"
    SUBJECT = "Your invitation from Lakeview Surgical"
    DIAGNOSTIC = "smtp; 550 5.1.1 <pat@mail.org> user unknown"

    def __init__(self, monkeypatch):
        self.fetched: list[str] = []
        self.unreachable = False

        def get(url: str) -> bytes:
            self.fetched.append(url)
            if self.unreachable:
                raise sns.Unavailable("ConnectError")
            return _PEM if url.endswith(".pem") else b"<ConfirmSubscriptionResponse/>"

        monkeypatch.setattr(sns, "_get", get)
        monkeypatch.setattr(get_settings(), "ses_events_topic_arn", TOPIC)
        sns.reset_cache()

    # --- SNS envelopes ----------------------------------------------------------------------

    def sign(self, message: dict, version: str = "1") -> dict:
        message = {**message, "SignatureVersion": version, "SigningCertURL": CERT_URL}
        algorithm = hashes.SHA1() if version == "1" else hashes.SHA256()
        signature = _KEY.sign(sns.signed_text(message), padding.PKCS1v15(), algorithm)
        return {**message, "Signature": base64.b64encode(signature).decode()}

    def notification(self, event, *, version: str = "1", **over) -> dict:
        return self.sign({
            "Type": "Notification", "MessageId": "sns-1", "TopicArn": TOPIC,
            "Message": event if isinstance(event, str) else json.dumps(event),
            "Timestamp": "2026-12-01T12:00:00.000Z", **over,
        }, version)

    def confirmation(self, kind: str = "SubscriptionConfirmation", **over) -> dict:
        return self.sign({
            "Type": kind, "MessageId": "sns-2", "TopicArn": TOPIC, "Token": "secret-token",
            "Message": "You have chosen to subscribe", "SubscribeURL": SUBSCRIBE_URL,
            "Timestamp": "2026-12-01T12:00:00.000Z", **over,
        })

    def post(self, client, message: dict):
        # As SNS does: JSON, labelled as plain text.
        return client.post(URL, content=json.dumps(message),
                           headers={"Content-Type": "text/plain; charset=UTF-8"})

    # --- SES events, in a notification ------------------------------------------------------

    def event(self, kind: str, message_id: str, section: str, detail: dict) -> dict:
        return {
            "eventType": kind,
            "mail": {
                "messageId": message_id, "destination": [self.ADDRESS],
                "commonHeaders": {"to": [self.ADDRESS], "subject": self.SUBJECT},
            },
            section: detail,
        }

    def delivery(self, message_id: str, *, at: str = "2026-12-01T10:00:00.000Z") -> dict:
        return self.notification(self.event("Delivery", message_id, "delivery", {
            "timestamp": at, "recipients": [self.ADDRESS], "smtpResponse": "250 OK",
        }))

    def bounce(self, message_id: str, kind: str = "Permanent", *, subtype: str = "General",
               at: str = "2026-12-01T10:00:00.000Z") -> dict:
        return self.notification(self.event("Bounce", message_id, "bounce", {
            "timestamp": at, "bounceType": kind, "bounceSubType": subtype,
            "bouncedRecipients": [
                {"emailAddress": self.ADDRESS, "diagnosticCode": self.DIAGNOSTIC}
            ],
        }))

    def complaint(self, message_id: str, feedback: str | None = "abuse",
                  *, at: str = "2026-12-01T10:00:00.000Z") -> dict:
        detail = {"timestamp": at, "complainedRecipients": [{"emailAddress": self.ADDRESS}]}
        if feedback:
            detail["complaintFeedbackType"] = feedback
        return self.notification(self.event("Complaint", message_id, "complaint", detail))
