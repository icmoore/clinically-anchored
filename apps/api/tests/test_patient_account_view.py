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


def invite_row(fake, status, error):
    fake.tables["email_outbox"].append({
        "id": "mail-1", "clinic_id": CLINIC_A, "patient_id": PATIENT_A, "template": "invite",
        "recipient": "old-address@mail.org", "status": status, "error": error,
        "rendered_text": "the body", "created_at": AT,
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
    assert last_invite(fake) == {"status": status, "at": AT, "error_code": error}
