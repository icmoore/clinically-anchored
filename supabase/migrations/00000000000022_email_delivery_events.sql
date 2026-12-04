-- What happened to an email after Amazon SES accepted it.
--
-- email_outbox.status = 'sent' only means SES returned a message id. SES reports the rest later
-- (delivered, bounced, complained) through a configuration set and an SNS topic, to the api
-- (api/ses_events.py). One row here per message and outcome, keyed by SES's message id, which is
-- email_outbox.provider_message_id.
--
-- No address, subject, body or diagnostic text: an SES notification carries all of those and
-- none of them are stored. No foreign key to email_outbox on purpose: a report can arrive before
-- the outbox row has been settled with its message id, and must not be lost for that. (SES also
-- reports on sends that have no outbox row, such as the smoke test.)
--
-- email_outbox and its guard (migration 17) are unchanged.

create table email_delivery_events (
  id                   uuid primary key default gen_random_uuid(),
  provider_message_id  text not null check (char_length(provider_message_id) between 1 and 200),
  outcome              text not null check (outcome in ('delivered', 'bounced', 'complained')),
  -- Bounces only: SES's bounce type and subtype ('Permanent' / 'General').
  bounce_type          text check (bounce_type in ('Permanent', 'Transient', 'Undetermined')),
  bounce_subtype       text check (char_length(bounce_subtype) <= 100),
  -- Complaints only, when the mailbox provider says what kind ('abuse').
  complaint_type       text check (char_length(complaint_type) <= 100),
  occurred_at          timestamptz not null,  -- when SES says it happened
  received_at          timestamptz not null default now(),

  -- SNS delivers at least once: the same report again changes nothing.
  constraint email_delivery_events_once unique (provider_message_id, outcome),
  constraint email_delivery_events_bounce_fields check (
    (outcome = 'bounced') = (bounce_type is not null)
    and (bounce_subtype is null or outcome = 'bounced')
  ),
  constraint email_delivery_events_complaint_fields check (
    complaint_type is null or outcome = 'complained'
  )
);

alter table email_delivery_events enable row level security;
-- No policy: no authenticated user reads or writes it. Only the api (service role) does, and it
-- only adds and reads.
revoke all on email_delivery_events from anon, authenticated;
revoke all on email_delivery_events from service_role;
grant select, insert on email_delivery_events to service_role;

create function email_delivery_events_guard() returns trigger
language plpgsql
as $$
begin
  raise exception 'email_delivery_events_append_only';
end;
$$;

create trigger email_delivery_events_guard
  before update or delete on email_delivery_events
  for each row execute function email_delivery_events_guard();
