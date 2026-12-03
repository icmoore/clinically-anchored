// Run with `pnpm test` (Node's built-in test runner; no extra dependencies).
import assert from "node:assert/strict";
import { test } from "node:test";
import { inviteLineText } from "./invite-line.ts";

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
