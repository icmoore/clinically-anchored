"""Migration 22 against a real Postgres: delivery reports are added once, never changed, closed to
every signed-in user, and kept even before (or without) an outbox row. Then the api end to end:
send, receive a signed SES report, and read the outcome on the patient's account."""

import pytest
from psycopg import errors

from tests.db.accounts_env import Env
from tests.db.conftest import build_world
from tests.sns_signing import TOPIC, Signer

pytestmark = pytest.mark.db


def raises_text(text: str):
    return pytest.raises(errors.RaiseException, match=text)


def report(c, message_id="m-1", outcome="delivered", **kw):
    cols = {"provider_message_id": message_id, "outcome": outcome,
            "occurred_at": "2026-12-01T00:00:00Z", **kw}
    return c.execute(
        f"insert into email_delivery_events ({', '.join(cols)}) "
        f"values ({', '.join(['%s'] * len(cols))}) returning id",
        list(cols.values()),
    ).fetchone()["id"]


def count(c) -> int:
    return c.execute("select count(*) as n from email_delivery_events").fetchone()["n"]


def test_one_row_per_message_and_outcome(db):
    c = db.conn
    report(c)  # no outbox row for "m-1": kept all the same
    with pytest.raises(errors.UniqueViolation, match="email_delivery_events_once"):
        report(c)
    report(c, outcome="complained", complaint_type="abuse")
    report(c, outcome="complained", message_id="m-2")  # the provider may not say what kind
    report(c, message_id="m-3", outcome="bounced", bounce_type="Permanent",
           bounce_subtype="General")
    assert count(c) == 4


def test_each_outcome_carries_only_its_own_fields(db):
    bad = [
        dict(outcome="opened"),
        dict(outcome="bounced"),  # a bounce says which kind
        dict(outcome="bounced", bounce_type="Soft"),
        dict(outcome="delivered", bounce_type="Permanent"),
        dict(outcome="delivered", bounce_subtype="General"),
        dict(outcome="delivered", complaint_type="abuse"),
        dict(message_id=""),
        dict(message_id="x" * 201),
        dict(outcome="bounced", bounce_type="Permanent", bounce_subtype="x" * 101),
    ]
    for fields in bad:
        with pytest.raises(errors.CheckViolation):
            report(db.conn, **fields)


def test_the_table_has_no_place_for_an_address_or_a_body(db):
    columns = {r["column_name"] for r in db.conn.execute(
        "select column_name from information_schema.columns "
        "where table_name = 'email_delivery_events'"
    )}
    assert columns == {"id", "provider_message_id", "outcome", "bounce_type", "bounce_subtype",
                       "complaint_type", "occurred_at", "received_at"}


def test_reports_are_never_changed_or_deleted_even_by_the_owner(db):
    c = db.conn
    rid = report(c)
    with raises_text("email_delivery_events_append_only"):
        c.execute("update email_delivery_events set outcome = 'complained' where id = %s", (rid,))
    with raises_text("email_delivery_events_append_only"):
        c.execute("delete from email_delivery_events where id = %s", (rid,))
    c.execute("truncate email_delivery_events")  # the reset script's way
    assert count(c) == 0


def test_the_api_role_only_adds_and_reads(db):
    c = db.conn
    c.execute("set role service_role")
    try:
        report(c)
        assert count(c) == 1
        with pytest.raises(errors.InsufficientPrivilege):
            c.execute("update email_delivery_events set outcome = 'complained'")
        with pytest.raises(errors.InsufficientPrivilege):
            c.execute("delete from email_delivery_events")
        with pytest.raises(errors.InsufficientPrivilege):
            c.execute("truncate email_delivery_events")
    finally:
        c.execute("reset role")


@pytest.mark.parametrize("role", ["authenticated", "anon"])
def test_no_signed_in_user_can_read_or_write_reports(db, role):
    c = db.conn
    w = build_world(c)
    report(c)
    c.execute(f"set role {role}")
    c.execute("select set_config('request.jwt.claim.sub', %s, false)", (str(w.user_a),))
    try:
        with pytest.raises(errors.InsufficientPrivilege):
            c.execute("select count(*) from email_delivery_events")
        with pytest.raises(errors.InsufficientPrivilege):
            report(c, message_id="m-9")
    finally:
        c.execute("reset role")


# --- the api, end to end -----------------------------------------------------------


def test_send_then_a_signed_report_shows_on_the_patients_account(db, monkeypatch):
    env = Env(db, monkeypatch)
    signer = Signer(monkeypatch)
    pid = env.add_patient(email="pat@mail.org")
    assert env.act(pid, "invite").status_code == 200

    sent = db.conn.execute(
        "select provider_message_id from email_outbox where patient_id = %s", (pid,)
    ).fetchone()["provider_message_id"]
    def last_invite():
        r = env.client.get(env.url(pid, "/account"), headers=env.staff())
        assert r.status_code == 200, r.text
        return r.json()["last_invite_email"]

    assert last_invite()["status"] == "sent" and last_invite()["delivery"] is None

    event = signer.delivery(sent, at="2026-12-01T10:00:00.000Z")
    assert signer.post(env.client, event).status_code == 200
    assert signer.post(env.client, event).status_code == 200  # SNS redelivers: no second row
    assert count(db.conn) == 1
    after = last_invite()
    assert after["delivery"] == "delivered"
    assert after["delivery_at"].startswith("2026-12-01T10:00:00")

    bounce = signer.bounce(sent, "Permanent", at="2026-12-01T11:00:00.000Z")
    assert signer.post(env.client, bounce).status_code == 200
    assert last_invite()["delivery"] == "bounced"

    stored = str(db.conn.execute("select * from email_delivery_events").fetchall())
    assert "pat@mail.org" not in stored and signer.SUBJECT not in stored
    assert signer.topic == TOPIC
