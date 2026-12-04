# Email (Amazon SES)

The api sends the patient invite and the sign-in code through Amazon SES in `ca-central-1`
(`core/mailer.py`; `AWS_REGION` is ignored, and only the optional `SES_REGION` setting can move email
to another region -- see "Using another region" below). Supabase Auth never
sends mail. Every attempt is recorded in `email_outbox` (migration 17): recipient, template,
clinic, patient, status, SES message id, timestamps. The outbox does not keep the email body or
a sign-in code, with one exception: a **demo clinic** sends nothing and keeps the rendered email so
the owner can read it on the Demo inbox page.

`sent` means only that SES accepted the email. What happened next (delivered, bounced, marked as
spam) is recorded once [delivery reports](#delivery-bounces-and-complaints) are set up.

On **staging** (`APP_ENV=staging`) the subject of every real email starts with `[STAGING] `. Demo
inbox copies and the `[TEST]` smoke test are not changed, and production subjects never are.

All wording is in `core/email_templates.py` (placeholder wording). It contains the clinic's name and
office phone and nothing clinical. Both emails end with "New to this? Read the patient guide:" and a
link to the web app's public `/guide` page (built from `WEB_BASE_URL`, like the invite's sign-in link);
with no web address configured the code email leaves those two lines out.

## Set up SES (once)

All in the AWS console, **region Canada (Central) `ca-central-1`** (check the region picker top
right on every page: SES identities are per region).

1. **Verify the sender.** SES -> Configuration -> Identities -> Create identity.
   - *Domain (preferred):* enter the domain, keep Easy DKIM (RSA_2048), create. Add the three CNAME
     records it shows at your DNS provider. Wait until the identity says **Verified** (minutes to
     hours). Any address at the domain can then send.
   - *Email address (fastest for a trial):* enter the address, create, click the link in the
     verification email. Only that exact address can send.
     An address at a domain we do not control (for example `gmail.com`) cannot pass authentication
     when SES sends it, so Gmail warns "couldn't verify this" and patients' providers may filter it.
     Use the domain identity before real patients are emailed, and add a `_dmarc` TXT record
     (`v=DMARC1; p=none; rua=mailto:<an address someone reads>`); see [../domain-switch.md](../domain-switch.md).
2. **Sandbox.** A new SES account is in the sandbox: it only delivers to verified identities, with
   low limits. To test, also create an identity for your own receiving address and verify it the
   same way.
3. **Allow the api's AWS user to send.** The Railway service already has `AWS_ACCESS_KEY_ID` /
   `AWS_SECRET_ACCESS_KEY` for Bedrock. In IAM, add this policy to that same user (fill in the
   account id and the identity you verified; for the domain use `identity/clinicallyanchored.ai` and the
   `ses:FromAddress` below):

   ```json
   {
     "Version": "2012-10-17",
     "Statement": [{
       "Effect": "Allow",
       "Action": "ses:SendEmail",
       "Resource": "arn:aws:ses:ca-central-1:<ACCOUNT_ID>:identity/<your-identity>",
       "Condition": {"StringEquals": {"ses:FromAddress": "no-reply@clinicallyanchored.ai"}}
     }]
   }
   ```

   With a configuration set ([delivery reports](#delivery-bounces-and-complaints)), its ARN must be in
   `Resource` too. If a send in the sandbox is denied, add the recipient identity's ARN as well.
4. **Set the env vars on Railway** (the api service):

   | Variable | Value |
   |---|---|
   | `SES_FROM_ADDRESS` | the verified sender: `no-reply@clinicallyanchored.ai` (required to send) |
   | `SES_FROM_NAME` | optional display name, e.g. `Your Surgeon's Office` |
   | `SES_CONFIGURATION_SET`, `SES_EVENTS_TOPIC_ARN` | delivery reports: set them as [below](#delivery-bounces-and-complaints), in that section's order |
   | `WEB_BASE_URL` | the web app's address, `https://clinicallyanchored.ai` (also used by patient links); the invite points at `<it>/sign-in` |

   The address is also written in the patient guide (`apps/web/src/lib/guide-strings.ts`, marked
   `TODO(surgeon)`); change both together. Moving to the app's own domain: [../domain-switch.md](../domain-switch.md).

   Until `SES_FROM_ADDRESS` is set a send is recorded as `failed` with error `ses_not_configured`;
   the service still boots, and the patient card says email isn't set up in this environment.
5. **Check it works** (sends one `[TEST]` invite; touches no database). From `apps/api`, with the
   Railway variables loaded:

   ```bash
   railway run uv run python -m clinically_anchored_api.core.mailer --to you@your-verified-address.ca
   ```

   `--dry-run` prints the email without sending. It prints SES's message id on success and the SES
   error code on failure (`MessageRejected`, `AccessDenied`, ...).

## Production access (when real patients need it)

The sandbox cannot send to patients. When you are ready: SES -> Account dashboard -> **Request
production access**. Choose *Transactional*, give the website URL, and describe the use: sign-in
codes and invitations only, no marketing, one email per request, no clinical content. AWS also asks
how you handle bounces and complaints: a configuration set publishes them through SNS to the app,
which shows a bounced or complained invite on the patient's card
([below](#delivery-bounces-and-complaints); set it up before sending to real patients). AWS usually
answers within a day.
While the request is pending, keep using verified test addresses.

## Delivery, bounces and complaints

SES configuration set -> SNS topic -> `POST <api>/webhooks/ses-events` -> `email_delivery_events`
(migration 22) -> the patient card.

**What the card says** about the newest invite, while the patient has not finished signing in:

| SES reported | The card |
|---|---|
| nothing (yet) | "Invite email sent ..." |
| delivery | "Invite email delivered ... If they can't find it, ask them to check spam." |
| permanent bounce | "The invite email bounced ...: that address didn't accept it. Check the address, then Resend." |
| other bounce | "The invite email couldn't be delivered ... Try Resend later." |
| complaint | "The invite was delivered but marked as spam ... Contact the patient another way." |

With several reports for one email: complaint, then permanent bounce, then delivery, then other bounce.

- **Delivered means the receiving mail server accepted it**, not that it reached the inbox. A spam
  folder cannot be seen from here, and some providers (Gmail among them) don't report complaints
  email by email.
- Reports are kept for sign-in codes too; no screen shows those yet. Query them with
  `email_delivery_events.provider_message_id = email_outbox.provider_message_id`.
- Only email sent **with the configuration set** is reported. Nothing is filled in for earlier sends.
- After a permanent bounce SES may put the address on the account's **suppression list**, and later
  sends to it bounce at once. If the address was right after all, remove it: SES -> Suppression list.

**What is kept:** SES's message id, the outcome, its time, and SES's bounce type and subtype or
complaint type. An SNS notification also contains the recipient's address, the subject, headers and
a bounce's diagnostic text; the api stores and logs none of them. The topic is in the same region as
SES.

**The endpoint** needs no sign-in. It accepts a request only if it names the topic in
`SES_EVENTS_TOPIC_ARN` and carries SNS's signature, checked against a certificate fetched from
`sns.<region>.amazonaws.com`; it confirms the SNS subscription itself after the same checks. With the
variable unset it answers 503. It answers 5xx when it cannot save a report, and SNS retries a few
times (by default 3, 20 seconds apart) before dropping it.

### Set up (once per environment that sends email)

Do these in order, in **Canada (Central) `ca-central-1`** (or the region in `SES_REGION`). Production
and staging never share a topic or a configuration set. Names below are production's.

1. **Database and code.** Apply migration 22 ([../release.md](../release.md)) and deploy the api.
2. **SNS topic.** SNS -> Topics -> Create topic -> **Standard**, name `ses-events-production`, keep
   the defaults (no encryption; an encrypted topic also needs SES allowed on the key). Copy its ARN.
   Recommended, in CloudShell, to sign with SHA-256 (the api accepts either):

   ```bash
   aws sns set-topic-attributes --region ca-central-1 --topic-arn <TOPIC_ARN> --attribute-name SignatureVersion --attribute-value 2
   ```
3. **Railway** (the api service): set `SES_EVENTS_TOPIC_ARN` to that ARN. Wait for the redeploy.
4. **Subscription.** SNS -> Subscriptions -> Create subscription: the topic, protocol **HTTPS**,
   endpoint `https://api.clinicallyanchored.ai/webhooks/ses-events`, **Enable raw message delivery
   unchecked** (raw messages are unsigned and are refused). Within a minute it shows **Confirmed**. If
   it stays Pending, look at the Railway log, fix, then select it -> **Request confirmation**.
5. **Configuration set.** SES -> Configuration sets -> Create set, name
   `clinically-anchored-production`, defaults. Open it -> Event destinations -> **Add destination**:
   event types **Deliveries**, **Hard bounces** and **Complaints** only; destination **Amazon SNS**,
   the topic above. Do **not** select Opens or Clicks: click tracking rewrites the links in the invite.
6. **IAM, before the next step.** In the api user's send policy (step 3 of
   [Set up SES](#set-up-ses-once)), make `Resource` a list and add the configuration set:

   ```json
   "Resource": [
     "arn:aws:ses:ca-central-1:<ACCOUNT_ID>:identity/clinicallyanchored.ai",
     "arn:aws:ses:ca-central-1:<ACCOUNT_ID>:configuration-set/clinically-anchored-production"
   ]
   ```
7. **Railway:** set `SES_CONFIGURATION_SET=clinically-anchored-production`. Done before step 6, every
   send fails (the outbox row is `failed` with `AccessDeniedException`).
8. **Check** with AWS's mailbox simulator, which sends nothing to a person. From `apps/api`:

   ```bash
   railway run uv run python -m clinically_anchored_api.core.mailer --to bounce@simulator.amazonses.com
   ```

   Also try `success@` and `complaint@simulator.amazonses.com`. The smoke test writes no outbox row,
   so look in the database (or the Railway log, which names a bounce or complaint):

   ```sql
   select outcome, bounce_type, occurred_at from email_delivery_events order by received_at desc limit 5;
   ```

**To turn it off**, delete `SES_CONFIGURATION_SET`: email sends as before and the card says "sent".

## Using another region (temporary)

Canada is the default and the rule: nothing here depends on it, but data residency was the
reason. If SES cannot be used in `ca-central-1` yet (for example the account's organization blocks
the region), set `SES_REGION=us-east-2` (or another region) on Railway. Only EMAIL moves: the Bedrock
endpoint stays fixed in `ca-central-1` (AI processing itself is not Canada-only; see `docs/api/README.md`). The api logs a warning when it sends from another region. To go back, delete
the variable. Then redo, in Canada: verify the identities again (they are per region) and request
production access again if you had in the other region. The IAM permission is not per region.
Emails carry the clinic's name, its office phone and a code, no clinical content.

Do the steps above in the region you chose (the console's region picker, top right).

If the console says an organization policy (SCP) denies `ses:*`, that is set in the organization's
**management account** (Organizations -> Policies -> Service control policies). A member account
cannot read or change it.

## Demo clinics and test addresses

- `clinics.is_demo` makes a clinic send nothing. It can be set **only with SQL as the table owner**
  (the api's database role has no privilege on that column, so no route or script can change it):

  ```sql
  update clinics set is_demo = true where id = '<clinic id>';
  ```

  Migration 17 already does this for the seeded demo clinic.
- Real email is refused, in every clinic, to the reserved test domains `example.com`, `example.org`,
  `example.net` (and their subdomains) and `*.test`, `*.invalid`, `*.example`. The outbox row is
  `refused` with error `reserved_domain`. A demo clinic is not affected: it sends nothing.
- `GET /clinics/{id}/demo-inbox` (owner of a demo clinic only; 403 for other members, 404 for an
  ordinary clinic) returns the stored emails, newest first. The web page comes in the screens PR.
