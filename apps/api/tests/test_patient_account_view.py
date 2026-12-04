"""GET .../patients/{id}/account: what the clinic is told about the latest invite email. No
database: tests/fakes.py."""

import pytest
from fastapi.testclient import TestClient

from clinically_anchored_api.main import app
from tests.fakes import AUTH, CLINIC_A, PATIENT_A, FakeSupabase, install

URL = f"/clinics/{CLINIC_A}/patients/{PATIENT_A}/account"
AT = "2026-10-01T12:00:00+00:00"


@pytest.fixture
def fake(monkeypatch):
    f = FakeSupabase()
    f.tables["patients"][0]["email"] = "pat@mail.org"
    f.tables["patient_accounts"].append({
        "id": "acct-1", "clinic_id": CLINIC_A, "patient_id": PATIENT_A, "user_id": "puser-1",
        "status": "invited", "invited_at": AT, "activated_at": None, "turned_off_at": None,
        "locked_at": None, "last_sign_in_at": None,
    })
    f.tables["patient_sign_in_links"] = []
    f.tables["patient_acceptances"] = []
    install(monkeypatch, f)
    return f


def invite_row(fake, status, error, message_id=None):
    fake.tables["email_outbox"].append({
        "id": "mail-1", "clinic_id": CLINIC_A, "patient_id": PATIENT_A, "template": "invite",
        "recipient": "old-address@mail.org", "status": status, "error": error,
        "rendered_text": "the body", "created_at": AT, "provider_message_id": message_id,
    })


def report(fake, message_id, outcome, at, bounce_type=None):
    fake.tables.setdefault("email_delivery_events", []).append({
        "provider_message_id": message_id, "outcome": outcome, "occurred_at": at,
        "bounce_type": bounce_type,
    })


def last_invite(fake):
    r = TestClient(app).get(URL, headers=AUTH)
    assert r.status_code == 200
    return r.json()["last_invite_email"]


@pytest.mark.parametrize(("status", "error"), [
    ("failed", "ses_not_configured"), ("failed", "MessageRejected"),
    ("refused", "reserved_domain"), ("sent", None),
])
def test_the_latest_invite_carries_its_error_code_and_nothing_else(fake, status, error):
    invite_row(fake, status, error)
    # Exactly these keys: no address, no body.
    assert last_invite(fake) == {"status": status, "at": AT, "error_code": error,
                                 "delivery": None, "delivery_at": None}


LATER = "2026-10-01T12:05:00+00:00"


@pytest.mark.parametrize(("outcome", "bounce_type", "delivery"), [
    ("delivered", None, "delivered"), ("bounced", "Permanent", "bounced"),
    ("bounced", "Transient", "bounced_temporary"), ("complained", None, "complained"),
])
def test_a_report_for_the_latest_invite_is_shown(fake, outcome, bounce_type, delivery):
    invite_row(fake, "sent", None, "ses-new")
    report(fake, "ses-new", outcome, LATER, bounce_type)
    assert last_invite(fake) == {"status": "sent", "at": AT, "error_code": None,
                                 "delivery": delivery, "delivery_at": LATER}


def test_another_emails_report_is_not_borrowed(fake):
    invite_row(fake, "sent", None, "ses-new")
    report(fake, "ses-old", "bounced", LATER, "Permanent")  # the invite sent before this one
    assert last_invite(fake)["delivery"] is None


def test_the_account_still_opens_when_reports_cannot_be_read(fake, monkeypatch, caplog):
    """As before migration 22 is applied: the table isn't there."""
    invite_row(fake, "sent", None, "ses-new")
    table = fake.table

    def missing(name):
        if name == "email_delivery_events":
            raise RuntimeError('relation "email_delivery_events" does not exist')
        return table(name)

    monkeypatch.setattr(fake, "table", missing)
    assert last_invite(fake)["status"] == "sent" and last_invite(fake)["delivery"] is None
    assert "could not read email delivery reports" in caplog.text
