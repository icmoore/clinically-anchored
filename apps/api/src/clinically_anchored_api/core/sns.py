"""Checking that an HTTP request really is a message from our Amazon SNS topic.

Two checks, and both are needed. The TopicArn must be the configured one, because anyone with an
AWS account can make SNS send a correctly signed message from a topic of their own. And the
signature must verify against SNS's certificate, because anyone can type our topic's ARN into a
request. The certificate is fetched only over https from `sns.<the topic's region>.amazonaws.com`,
so a message cannot bring its own.

https://docs.aws.amazon.com/sns/latest/dg/sns-verify-signature-of-message.html
"""

import base64
import binascii
import re
from functools import lru_cache
from urllib.parse import urlsplit

import httpx
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

_TOPIC_ARN = re.compile(r"^arn:aws:sns:([a-z]{2}(?:-[a-z]+)+-\d):\d{12}:[A-Za-z0-9_-]{1,256}$")
_HASHES = {"1": hashes.SHA1, "2": hashes.SHA256}  # SignatureVersion
_TIMEOUT_SECONDS = 5

SUBSCRIPTION_CONFIRMATION = "SubscriptionConfirmation"
UNSUBSCRIBE_CONFIRMATION = "UnsubscribeConfirmation"
NOTIFICATION = "Notification"

# The fields SNS signs, in the order it signs them. Subject is there only when the message has one.
_SIGNED_FIELDS = {
    NOTIFICATION: ("Message", "MessageId", "Subject", "Timestamp", "TopicArn", "Type"),
    SUBSCRIPTION_CONFIRMATION: (
        "Message", "MessageId", "SubscribeURL", "Timestamp", "Token", "TopicArn", "Type",
    ),
    UNSUBSCRIBE_CONFIRMATION: (
        "Message", "MessageId", "SubscribeURL", "Timestamp", "Token", "TopicArn", "Type",
    ),
}


class Unavailable(Exception):
    """SNS could not be reached (certificate or confirmation): worth SNS trying again."""


def topic_region(topic_arn: str) -> str | None:
    """The region in an SNS topic ARN, or None if the string is not one."""
    found = _TOPIC_ARN.match(topic_arn)
    return found.group(1) if found else None


def is_sns_url(url: object, region: str) -> bool:
    """https on SNS's own host for `region`, with no userinfo or odd port."""
    if not isinstance(url, str):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    host = f"sns.{region}.amazonaws.com"
    return parts.scheme == "https" and parts.netloc in (host, f"{host}:443")


def signed_text(message: dict) -> bytes | None:
    """The string SNS signed: "name\\nvalue\\n" for each signed field. None if the message is not
    of a known type or a field it needs is missing or not text."""
    kind = message.get("Type")
    fields = _SIGNED_FIELDS.get(kind) if isinstance(kind, str) else None
    if fields is None:
        return None
    lines = []
    for name in fields:
        value = message.get(name)
        if value is None and name == "Subject":
            continue
        if not isinstance(value, str):
            return None
        lines.append(f"{name}\n{value}\n")
    # surrogatepass: a message with a broken character must fail the signature, not the request.
    return "".join(lines).encode("utf-8", "surrogatepass")


def _get(url: str) -> bytes:
    """One GET to SNS. Redirects are not followed."""
    try:
        response = httpx.get(url, timeout=_TIMEOUT_SECONDS, follow_redirects=False)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise Unavailable(type(exc).__name__) from None
    return response.content


@lru_cache(maxsize=8)  # SNS reuses one certificate for a long time; failures are not cached
def _public_key(cert_url: str):
    try:
        key = x509.load_pem_x509_certificate(_get(cert_url)).public_key()
    except ValueError:
        raise Unavailable("bad_certificate") from None
    if not isinstance(key, rsa.RSAPublicKey):
        raise Unavailable("bad_certificate")
    return key


def reset_cache() -> None:
    _public_key.cache_clear()


def verify_signature(message: dict, region: str) -> bool:
    """True if SNS signed this message. Raises Unavailable if the certificate can't be fetched."""
    version = message.get("SignatureVersion")
    algorithm = _HASHES.get(version) if isinstance(version, str) else None
    text = signed_text(message)
    cert_url = message.get("SigningCertURL")
    if algorithm is None or text is None or not is_sns_url(cert_url, region):
        return False
    parts = urlsplit(cert_url)
    # A plain certificate file: never a call to the SNS API, whose answer could echo the caller.
    if not parts.path.endswith(".pem") or parts.query or parts.fragment:
        return False
    try:
        signature = base64.b64decode(message.get("Signature") or "", validate=True)
    except (binascii.Error, TypeError, ValueError):
        return False
    try:
        _public_key(cert_url).verify(signature, text, padding.PKCS1v15(), algorithm())
    except InvalidSignature:
        return False
    return True


def confirm_subscription(message: dict, region: str) -> bool:
    """Visit the SubscribeURL of a verified SubscriptionConfirmation. False if the URL is not
    SNS's; raises Unavailable if SNS can't be reached. The URL carries a token: never log it."""
    url = message.get("SubscribeURL")
    if not is_sns_url(url, region):
        return False
    _get(url)
    return True
