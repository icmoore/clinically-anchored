"""POST /webhooks/ses-events: only our SNS topic's signed messages are accepted, the subscription
is confirmed, and each SES report is kept without the address, subject or diagnostic text. No
network and no database: tests/sns_signing.py and tests/fakes.py."""

import json
import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from clinically_anchored_api.api import ses_events
from clinically_anchored_api.core import delivery, sns
from clinically_anchored_api.core.config import get_settings
from clinically_anchored_api.main import app
from tests.fakes import FakeSupabase, install
from tests.sns_signing import CERT_URL, REGION, SUBSCRIBE_URL, TOPIC, URL, Signer

OTHER_TOPIC = "arn:aws:sns:ca-central-1:999999999999:someone-elses"
TABLE = "email_delivery_events"


@pytest.fixture
def fake(monkeypatch):
    f = FakeSupabase()
    install(monkeypatch, f)
    return f


@pytest.fixture
def signer(monkeypatch):
    yield Signer(monkeypatch)
    sns.reset_cache()


@pytest.fixture
def client():
    return TestClient(app)


def rows(fake):
    return fake.tables.get(TABLE, [])


def only_row(fake):
    assert len(rows(fake)) == 1
    return {k: v for k, v in rows(fake)[0].items() if k not in ("id", "created_at")}


# --- what is kept ------------------------------------------------------------------


def test_a_delivery_is_recorded_by_message_id_only(fake, signer, client):
    assert signer.post(client, signer.delivery("ses-msg-1")).status_code == 200
    assert only_row(fake) == {
        "provider_message_id": "ses-msg-1", "outcome": "delivered", "bounce_type": None,
        "bounce_subtype": None, "complaint_type": None,
        "occurred_at": "2026-12-01T10:00:00+00:00",
    }


def test_a_bounce_keeps_its_type_and_subtype(fake, signer, client):
    signer.post(client, signer.bounce("ses-msg-1", "Permanent", subtype="OnAccountSuppressionList"))
    row = only_row(fake)
    assert (row["outcome"], row["bounce_type"], row["bounce_subtype"]) == (
        "bounced", "Permanent", "OnAccountSuppressionList")


def test_a_complaint_keeps_what_kind_if_said(fake, signer, client):
    signer.post(client, signer.complaint("ses-msg-1"))
    signer.post(client, signer.complaint("ses-msg-2", None))
    assert [(r["outcome"], r["complaint_type"]) for r in rows(fake)] == [
        ("complained", "abuse"), ("complained", None)]


def test_a_not_spam_report_is_not_a_complaint(fake, signer, client):
    assert signer.post(client, signer.complaint("ses-msg-1", "not-spam")).status_code == 200
    assert rows(fake) == []


@pytest.mark.parametrize("make", ["delivery", "bounce", "complaint"])
def test_no_address_subject_or_diagnostic_is_stored_or_logged(fake, signer, client, caplog, make):
    with caplog.at_level(logging.DEBUG, logger="clinically_anchored_api"):
        signer.post(client, getattr(signer, make)("ses-msg-1"))
    said = str(rows(fake)) + "".join(r.getMessage() for r in caplog.records)
    for secret in (signer.ADDRESS, signer.SUBJECT, "user unknown", "250 OK"):
        assert secret not in said


def test_free_text_in_a_type_field_is_dropped(fake, signer, client):
    signer.post(client, signer.bounce("ses-msg-1", "pat@mail.org", subtype="pat@mail.org"))
    row = only_row(fake)
    assert (row["bounce_type"], row["bounce_subtype"]) == ("Undetermined", None)


def test_the_sns_time_stands_in_for_a_missing_event_time(fake, signer, client):
    event = signer.event("Delivery", "ses-msg-1", "delivery", {})
    signer.post(client, signer.notification(event))
    assert only_row(fake)["occurred_at"] == "2026-12-01T12:00:00+00:00"


@pytest.mark.parametrize("message", [
    "Successfully validated SNS topic for Amazon SES event publishing.",  # SNS's plain-text test
    json.dumps({"eventType": "Send", "mail": {"messageId": "m"}}),
    json.dumps({"eventType": "Open", "mail": {"messageId": "m"}}),
    json.dumps({"notificationType": "Delivery", "mail": {"messageId": "m"}}),
    json.dumps({"eventType": "Delivery", "delivery": {}}),  # no message id
    json.dumps({"eventType": "Delivery", "mail": {"messageId": "a b"}}),
    json.dumps({"eventType": ["Delivery"]}),
    json.dumps([1, 2]),
])
def test_other_messages_from_our_topic_are_accepted_and_dropped(fake, signer, client, message):
    assert signer.post(client, signer.notification(message)).status_code == 200
    assert rows(fake) == []


def test_the_same_report_twice_is_fine(fake, signer, client):
    fake.fail_insert[TABLE] = RuntimeError(
        'duplicate key value violates unique constraint "email_delivery_events_once"')
    assert signer.post(client, signer.delivery("ses-msg-1")).status_code == 200


def test_a_database_problem_asks_sns_to_retry_and_logs_no_body(fake, signer, client, caplog):
    fake.fail_insert[TABLE] = RuntimeError("db down: " + signer.ADDRESS)
    r = signer.post(client, signer.delivery("ses-msg-1"))
    assert r.status_code == 503
    assert signer.ADDRESS not in caplog.text
    assert signer.post(client, signer.delivery("ses-msg-1")).status_code == 200
    assert len(rows(fake)) == 1


# --- who may post ------------------------------------------------------------------


def test_off_until_a_topic_is_configured(fake, signer, client, monkeypatch):
    monkeypatch.setattr(get_settings(), "ses_events_topic_arn", "")
    assert signer.post(client, signer.delivery("ses-msg-1")).status_code == 503
    monkeypatch.setattr(get_settings(), "ses_events_topic_arn", "not-an-arn")
    assert signer.post(client, signer.delivery("ses-msg-1")).status_code == 503
    assert rows(fake) == [] and signer.fetched == []


def test_signature_versions_1_and_2(fake, signer, client):
    for n, version in enumerate(("1", "2")):
        event = signer.event("Delivery", f"ses-msg-{n}", "delivery", {})
        assert signer.post(client, signer.notification(event, version=version)).status_code == 200
    assert len(rows(fake)) == 2
    assert signer.fetched == [CERT_URL]  # fetched once


def test_a_subject_is_signed_too(fake, signer, client):
    event = signer.event("Delivery", "ses-msg-1", "delivery", {})
    signed = signer.notification(event, Subject="Amazon SES Email Event Notification")
    assert signer.post(client, signed).status_code == 200
    assert signer.post(client, {**signed, "Subject": "changed"}).status_code == 401


def test_another_topic_is_refused_even_when_properly_signed(fake, signer, client):
    event = signer.event("Delivery", "ses-msg-1", "delivery", {})
    r = signer.post(client, signer.notification(event, TopicArn=OTHER_TOPIC))
    assert r.status_code == 403
    assert rows(fake) == [] and signer.fetched == []  # refused before anything is fetched


@pytest.mark.parametrize("change", [
    {"Message": json.dumps({"eventType": "Delivery", "mail": {"messageId": "forged"}})},
    {"Timestamp": "2027-01-01T00:00:00.000Z"},
    {"MessageId": "other"},
    {"Type": "SubscriptionConfirmation"},
    {"Type": "Something"},
    {"Type": ["Notification"]},
    {"Signature": "AAAA"},
    {"Signature": "not base64 !!"},
    {"Signature": None},
    {"SignatureVersion": "3"},
    {"SignatureVersion": ["1"]},
    {"MessageId": "\ud800"},
])
def test_a_changed_or_badly_signed_message_is_refused(fake, signer, client, change):
    message = {**signer.delivery("ses-msg-1"), **change}
    assert signer.post(client, message).status_code == 401
    assert rows(fake) == []


@pytest.mark.parametrize("cert_url", [
    "http://sns.ca-central-1.amazonaws.com/cert.pem",
    "https://sns.us-east-1.amazonaws.com/cert.pem",  # not the topic's region
    "https://sns.ca-central-1.amazonaws.com.evil.example/cert.pem",
    "https://evil.example/sns.ca-central-1.amazonaws.com/cert.pem",
    "https://sns.ca-central-1.amazonaws.com@evil.example/cert.pem",
    "https://evil.example@sns.ca-central-1.amazonaws.com/cert.pem",
    "https://sns.ca-central-1.amazonaws.com:8443/cert.pem",
    "https://bucket.s3.ca-central-1.amazonaws.com/cert.pem",
    "https://sns.ca-central-1.amazonaws.com/cert.txt",
    "https://sns.ca-central-1.amazonaws.com/cert.pem?Action=ConfirmSubscription",
    "https://sns.ca-central-1.amazonaws.com/cert.pem#x",
    "https://sns.ca-central-1.amazonaws.com\\@evil.example/cert.pem",
    "https://[bad/cert.pem",
    None,
])
def test_a_certificate_from_anywhere_else_is_never_fetched(fake, signer, client, cert_url):
    message = {**signer.delivery("ses-msg-1"), "SigningCertURL": cert_url}
    assert signer.post(client, message).status_code == 401
    assert rows(fake) == [] and signer.fetched == []


@pytest.mark.parametrize("body", [b"", b"not json", b"[1]", b'"text"', b"[" * 100_000])
def test_a_body_that_is_not_an_sns_message(fake, signer, client, body):
    assert client.post(URL, content=body).status_code == 400


def test_an_oversized_body_is_refused(fake, signer, client):
    assert client.post(URL, content=b"x" * (ses_events.MAX_BODY_BYTES + 1)).status_code == 413


def test_sns_unreachable_for_the_certificate_is_retried_not_refused(fake, signer, client):
    signer.unreachable = True
    assert signer.post(client, signer.delivery("ses-msg-1")).status_code == 502
    signer.unreachable = False  # the failure was not cached
    assert signer.post(client, signer.delivery("ses-msg-1")).status_code == 200
    assert len(rows(fake)) == 1


# --- the subscription --------------------------------------------------------------


def test_the_subscription_is_confirmed_without_logging_its_token(fake, signer, client, caplog):
    with caplog.at_level(logging.DEBUG, logger="clinically_anchored_api"):
        assert signer.post(client, signer.confirmation()).status_code == 200
    assert signer.fetched == [CERT_URL, SUBSCRIBE_URL]
    assert "secret-token" not in caplog.text and rows(fake) == []


def test_a_subscription_for_another_topic_is_not_confirmed(fake, signer, client):
    message = signer.confirmation(TopicArn=OTHER_TOPIC)
    assert signer.post(client, message).status_code == 403
    assert signer.fetched == []


def test_a_confirmation_address_outside_sns_is_not_visited(fake, signer, client):
    message = signer.confirmation(SubscribeURL="https://evil.example/confirm")
    assert signer.post(client, message).status_code == 400
    assert signer.fetched == [CERT_URL]


def test_a_forged_confirmation_visits_nothing(fake, signer, client):
    message = {**signer.confirmation(), "Token": "other"}
    assert signer.post(client, message).status_code == 401
    assert signer.fetched == [CERT_URL]


def test_an_unsubscribe_notice_is_not_undone(fake, signer, client, caplog):
    message = signer.confirmation("UnsubscribeConfirmation")
    assert signer.post(client, message).status_code == 200
    assert signer.fetched == [CERT_URL] and "unsubscribed" in caplog.text


# --- core/sns.py on its own --------------------------------------------------------


@pytest.mark.parametrize(("arn", "region"), [
    (TOPIC, REGION),
    ("arn:aws:sns:us-east-2:123456789012:name_1", "us-east-2"),
    ("arn:aws:sqs:ca-central-1:123456789012:queue", None),
    (f"{TOPIC}:2b1f-subscription-id", None),  # a subscription's ARN, pasted by mistake
    ("", None),
])
def test_topic_region(arn, region):
    assert sns.topic_region(arn) == region


def test_the_fetch_follows_no_redirect_and_reports_failure_as_unavailable(monkeypatch):
    seen = {}

    def get(url, **kwargs):
        seen.update(kwargs)
        return httpx.Response(302, headers={"location": "https://evil.example/"},
                              request=httpx.Request("GET", url))

    monkeypatch.setattr(sns.httpx, "get", get)
    with pytest.raises(sns.Unavailable):
        sns._get(CERT_URL)
    assert seen["follow_redirects"] is False and seen["timeout"]


def test_something_that_is_not_a_certificate_is_unavailable(monkeypatch):
    sns.reset_cache()
    monkeypatch.setattr(sns, "_get", lambda url: b"<html>")
    with pytest.raises(sns.Unavailable):
        sns._public_key(CERT_URL)


# --- which report wins -------------------------------------------------------------


def report(outcome, at, bounce_type=None):
    return {"outcome": outcome, "occurred_at": at, "bounce_type": bounce_type}


@pytest.mark.parametrize(("reports", "expected"), [
    ([], None),
    ([report("delivered", "t1")], ("delivered", "t1")),
    ([report("bounced", "t1", "Permanent")], ("bounced", "t1")),
    ([report("bounced", "t1", "Transient")], ("bounced_temporary", "t1")),
    ([report("bounced", "t1", "Undetermined")], ("bounced_temporary", "t1")),
    ([report("bounced", "t2", "Transient"), report("delivered", "t1")], ("delivered", "t1")),
    ([report("delivered", "t1"), report("bounced", "t2", "Permanent")], ("bounced", "t2")),
    ([report("delivered", "t1"), report("complained", "t2"),
      report("bounced", "t3", "Permanent")], ("complained", "t2")),
])
def test_summarize(reports, expected):
    assert delivery.summarize(reports) == expected
    assert delivery.summarize(list(reversed(reports))) == expected
