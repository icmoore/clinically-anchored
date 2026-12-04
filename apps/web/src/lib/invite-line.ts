import type { InviteEmail } from "./clinician-api";

type Invite = Pick<InviteEmail, "status" | "error_code"> &
  Partial<Pick<InviteEmail, "delivery" | "delivery_at">>;

/** The time the line is about: when SES reported an outcome, else when the email was made. */
export function inviteLineTime(invite: Invite & Pick<InviteEmail, "at">): string {
  return (invite.status === "sent" && invite.delivery && invite.delivery_at) || invite.at;
}

/** Whether the line should stand out: the invite did not reach the patient, or they objected. */
export function inviteLineIsProblem(invite: Invite): boolean {
  if (invite.status === "sent") return !!invite.delivery && invite.delivery !== "delivered";
  return invite.status === "failed" || invite.status === "refused";
}

/** The patient card's one line about the latest invite email. `when` is inviteLineTime, already
 *  formatted. */
export function inviteLineText(invite: Invite, when: string): string {
  if (invite.status === "failed" && invite.error_code === "ses_not_configured") {
    // Resending can't help until a sender address is configured.
    return `Email isn't set up in this environment, so nothing was sent (${when}).`;
  }
  if (invite.status === "sent" && invite.delivery) {
    const outcome: Record<NonNullable<InviteEmail["delivery"]>, string> = {
      delivered: `Invite email delivered ${when}. If they can't find it, ask them to check spam.`,
      bounced: `The invite email bounced (${when}): that address didn't accept it. Check the address, then Resend.`,
      bounced_temporary: `The invite email couldn't be delivered (${when}). Try Resend later.`,
      complained: `The invite was delivered but marked as spam (${when}). Contact the patient another way.`,
    };
    return outcome[invite.delivery];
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
