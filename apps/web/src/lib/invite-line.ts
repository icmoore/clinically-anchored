import type { InviteEmail } from "./clinician-api";

/** The patient card's one line about the latest invite email. `when` is already formatted. */
export function inviteLineText(
  invite: Pick<InviteEmail, "status" | "error_code">,
  when: string,
): string {
  if (invite.status === "failed" && invite.error_code === "ses_not_configured") {
    // Resending can't help until a sender address is configured.
    return `Email isn't set up in this environment, so nothing was sent (${when}).`;
  }
  const text: Record<InviteEmail["status"], string> = {
    sent: `Invite email sent ${when}.`,
    demo: `Demo clinic: the invite was saved in the Demo inbox, not sent (${when}).`,
    failed: `The invite email could not be sent (${when}). Try Resend.`,
    refused: `The invite was not sent: that address cannot receive email (${when}).`,
    queued: `Sending the invite email (${when})...`,
  };
  return text[invite.status];
}
