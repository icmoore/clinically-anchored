// Run with `pnpm test` (Node's built-in test runner; no extra dependencies).
import assert from "node:assert/strict";
import { test } from "node:test";
import { inviteLineIsProblem, inviteLineText, inviteLineTime } from "./invite-line.ts";

const WHEN = "Dec 3, 9:15 a.m.";
const RESEND = `The invite email could not be sent (${WHEN}). Try Resend.`;

test("no sender configured says so, and doesn't suggest Resend", () => {
  const text = inviteLineText({ status: "failed", error_code: "ses_not_configured" }, WHEN);
  assert.equal(text, `Email isn't set up in this environment, so nothing was sent (${WHEN}).`);
});

test("every other failure keeps the Try Resend text", () => {
  for (const error_code of ["MessageRejected", "EndpointConnectionError", "web_base_url_missing", null]) {
    assert.equal(inviteLineText({ status: "failed", error_code }, WHEN), RESEND);
  }
});

test("an api that doesn't send the code yet gets the Try Resend text", () => {
  const old = { status: "failed" } as Parameters<typeof inviteLineText>[0];
  assert.equal(inviteLineText(old, WHEN), RESEND);
});

test("the other statuses read as before", () => {
  const line = (status: "sent" | "demo" | "refused" | "queued", error_code: string | null = null) =>
    inviteLineText({ status, error_code }, WHEN);
  assert.equal(line("sent"), `Invite email sent ${WHEN}.`);
  assert.equal(line("demo"), `Demo clinic: the invite was saved in the Demo inbox, not sent (${WHEN}).`);
  assert.equal(
    line("refused", "reserved_domain"),
    `The invite was not sent: that address cannot receive email (${WHEN}).`,
  );
  assert.equal(line("queued"), `Sending the invite email (${WHEN})...`);
});

const reported = (delivery: "delivered" | "bounced" | "bounced_temporary" | "complained") =>
  ({ status: "sent", error_code: null, delivery, delivery_at: "later", at: "sent-at" }) as const;

test("a delivery report replaces the sent line", () => {
  assert.equal(
    inviteLineText(reported("delivered"), WHEN),
    `Invite email delivered ${WHEN}. If they can't find it, ask them to check spam.`,
  );
  assert.equal(
    inviteLineText(reported("bounced"), WHEN),
    `The invite email bounced (${WHEN}): that address didn't accept it. Check the address, then Resend.`,
  );
  assert.equal(
    inviteLineText(reported("bounced_temporary"), WHEN),
    `The invite email couldn't be delivered (${WHEN}). Try Resend later.`,
  );
  assert.equal(
    inviteLineText(reported("complained"), WHEN),
    `The invite was delivered but marked as spam (${WHEN}). Contact the patient another way.`,
  );
});

test("bounces and complaints stand out; delivered and sent don't", () => {
  assert.equal(inviteLineIsProblem(reported("bounced")), true);
  assert.equal(inviteLineIsProblem(reported("bounced_temporary")), true);
  assert.equal(inviteLineIsProblem(reported("complained")), true);
  assert.equal(inviteLineIsProblem(reported("delivered")), false);
  assert.equal(inviteLineIsProblem({ status: "sent", error_code: null, delivery: null }), false);
  assert.equal(inviteLineIsProblem({ status: "failed", error_code: null }), true);
  assert.equal(inviteLineIsProblem({ status: "refused", error_code: null }), true);
  assert.equal(inviteLineIsProblem({ status: "demo", error_code: null }), false);
});

test("the time shown is the report's, when there is one", () => {
  assert.equal(inviteLineTime(reported("delivered")), "later");
  const sent = { status: "sent", error_code: null, delivery: null, delivery_at: null, at: "sent-at" } as const;
  assert.equal(inviteLineTime(sent), "sent-at");
});

test("an api that doesn't send delivery reports yet reads as before", () => {
  const old = { status: "sent", error_code: null, at: "sent-at" } as const;
  assert.equal(inviteLineText(old, WHEN), `Invite email sent ${WHEN}.`);
  assert.equal(inviteLineTime(old), "sent-at");
  assert.equal(inviteLineIsProblem(old), false);
});
