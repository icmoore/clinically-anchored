import logging
import re
from functools import lru_cache

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)


class Settings(BaseSettings):
    """Runtime configuration, loaded from environment variables / .env.

    Nothing here should ever hold a real secret value by default -- only
    names and safe defaults. Real values come from Railway's environment
    variable store in deployed environments.
    """

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    environment: str = "development"

    # Which deployment this is: "production" or "staging". It must equal the single row in the
    # database's app_settings table (migration 21), checked at startup (core/environment.py): a
    # mismatch, a missing row or an empty APP_ENV stops the service, so a staging api can never
    # run against the production database or the other way round. Not the same as ENVIRONMENT
    # above, which only decides whether the secrets below are required.
    app_env: str = ""

    # Supabase (ca-central-1 project)
    supabase_url: str = ""
    supabase_service_role_key: str = ""

    # Per-patient request budgets for a signed-in patient (see core/ratelimit.py).
    # In-memory, so per instance; 0 or less turns a budget off.
    patient_reads_per_minute: int = 60
    patient_writes_per_minute: int = 10

    # Consent types (comma-separated slugs) that may be granted. Which consents
    # exist is a product/legal decision that isn't made yet, so empty means any
    # well-formed slug is accepted; set it once the list is settled to turn
    # typos and invented types into 422s.
    consent_types: str = ""

    # AI (core/ai.py): Bedrock model and the per-clinic daily call cap. The endpoint is in
    # ca-central-1, but the model's inference profile can process outside Canada: synthetic data
    # only (core/ai.py, docs/api/README.md). Credentials
    # are not settings -- boto3 reads AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY from
    # the real process environment. The cap is a cost guard, so 0 means "no AI calls
    # at all" (a kill switch), never "unlimited".
    bedrock_model_id: str = "anthropic.claude-haiku-4-5-20251001-v1:0"
    ai_daily_call_cap_per_clinic: int = 200

    # Ed25519 signing key for the audit log: base64 of the 32-byte private seed.
    # Must be stable -- a regenerated key orphans every row already signed.
    # Generate with `python -m clinically_anchored_api.core.audit`. Deployed
    # environments set it via Railway; move to a KMS before real patient data.
    audit_signing_key: str = ""
    audit_key_id: str = "dev-1"
    # Public keys of past/other signing keys, so old rows stay verifiable after a
    # rotation (or when environments share a database): JSON object of
    # {"<key_id>": "<base64 Ed25519 public key>"}. Public keys aren't secret.
    # The current key's public half is derived automatically.
    audit_public_keys: str = ""

    # Email (core/mailer.py): sent through Amazon SES, in ca-central-1 unless SES_REGION says
    # otherwise. The ambient AWS_REGION is never used. Moving email out of Canada is a deliberate,
    # temporary override (it is logged as a warning when the first email is sent); delete the
    # variable to go back. Credentials are not settings -- boto3 reads AWS_ACCESS_KEY_ID /
    # AWS_SECRET_ACCESS_KEY from the real process environment. Not required at startup: without
    # a sender address a send is recorded as failed ("ses_not_configured") instead of the
    # service refusing to boot.
    ses_region: str = "ca-central-1"
    ses_from_address: str = ""
    ses_from_name: str = ""
    ses_configuration_set: str = ""
    # The SNS topic that configuration set publishes delivery reports to (api/ses_events.py).
    # Only reports signed by SNS for exactly this topic are accepted; unset, the route answers 503.
    ses_events_topic_arn: str = ""

    # Patient accounts: passwordless email sign-in (core/patient_auth.py, api/patient_auth.py).
    # The anon key is the public one the web app already has; the api uses it only to exchange a
    # sign-in code for a session on a throwaway client. Not required at startup: without it the
    # sign-in routes answer 503.
    supabase_anon_key: str = ""
    # Standard Webhooks secret of the Supabase "Send Email" auth hook (api/auth_hooks.py), which
    # swallows every email Supabase Auth would send. Looks like "v1,whsec_<base64>".
    send_email_hook_secret: str = ""
    patient_code_ttl_seconds: int = 600  # a sign-in code works for 10 minutes
    patient_code_max_attempts: int = 5  # tries per code
    patient_code_cooldown_seconds: int = 60  # between two codes for one email
    patient_codes_per_hour: int = 5  # codes per email per hour
    patient_identity_max_attempts: int = 3  # wrong surgery dates before the account locks
    patient_session_max_age_days: int = 30  # a signed-in device stays signed in this long
    patient_fallback_link_ttl_hours: int = 24
    # Per client address, per minute, for each of: request a code, enter a code, use a fallback
    # link. In-memory, per instance (core/ratelimit.py); 0 or less turns it off.
    patient_auth_per_ip_per_minute: int = 30
    # How many reverse proxies sit in front of the api (Railway's edge: 1). With 0 the client
    # address is the socket's, which behind a proxy is the proxy's -- so every patient shares one
    # per-address budget. With N the address is the Nth from the RIGHT of X-Forwarded-For, the
    # one our own proxy added; anything a client put further left is ignored, so it cannot be
    # forged. Set it only to the true number of hops.
    trusted_proxy_hops: int = 0

    # Where patients open their links (the deployed web app: https://clinicallyanchored.ai). Used
    # to build the URLs in emails (invite, guide) and the "issue link" endpoint's single-use link.
    # Development falls back to http://localhost:3000; elsewhere the link endpoint refuses and
    # emails are recorded as failed until it's set.
    web_base_url: str = ""

    # CORS: the web app's origin(s), comma-separated in the env var. List the current web origin
    # and, during a move, the old one too (see docs/domain-switch.md). Origins only: no path.
    allowed_origins: str = "http://localhost:3000"

    # STAGING ONLY: a regular expression (matched against the whole Origin) for the Vercel preview
    # URLs of this project, in addition to the exact list above. Refused at startup unless
    # APP_ENV=staging, so production can never accept a pattern. docs/environments.md has the value.
    allowed_origin_regex: str = ""

    @field_validator("ses_region")
    @classmethod
    def _ses_region_is_a_region(cls, value: str) -> str:
        value = value.strip().lower() or "ca-central-1"
        if not re.fullmatch(r"[a-z]{2}(-[a-z]+)+-\d", value):
            raise ValueError(f"SES_REGION {value!r} is not an AWS region name (e.g. us-east-2)")
        return value

    @field_validator("app_env")
    @classmethod
    def _app_env_is_known(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in ("", "production", "staging"):
            raise ValueError(f"APP_ENV {value!r} must be 'production' or 'staging'")
        return value

    @model_validator(mode="after")
    def _origin_regex_is_staging_only(self) -> "Settings":
        pattern = self.allowed_origin_regex.strip()
        if not pattern:
            return self
        if self.app_env != "staging":
            raise ValueError(
                "ALLOWED_ORIGIN_REGEX is only allowed when APP_ENV=staging "
                f"(APP_ENV is {self.app_env or 'unset'}). Production uses the exact "
                "ALLOWED_ORIGINS list; remove ALLOWED_ORIGIN_REGEX."
            )
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"ALLOWED_ORIGIN_REGEX is not a valid regular expression: {exc}")
        return self

    @model_validator(mode="after")
    def _production_is_not_development(self) -> "Settings":
        # APP_ENV=production with ENVIRONMENT=development would skip the required-secrets check.
        if self.app_env == "production" and self.environment == "development":
            raise ValueError(
                "APP_ENV=production needs ENVIRONMENT to be something other than 'development'"
            )
        return self

    @model_validator(mode="after")
    def _require_secrets_outside_development(self) -> "Settings":
        if self.environment == "development":
            return self
        required = {
            "AUDIT_SIGNING_KEY": self.audit_signing_key,
            "SUPABASE_URL": self.supabase_url,
            "SUPABASE_SERVICE_ROLE_KEY": self.supabase_service_role_key,
        }
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise ValueError(
                f"ENVIRONMENT={self.environment!r} requires these to be set: {', '.join(missing)}"
            )
        return self

    @property
    def consent_types_list(self) -> list[str]:
        return [t.strip() for t in self.consent_types.split(",") if t.strip()]

    @property
    def allowed_origins_list(self) -> list[str]:
        # A browser's Origin header never ends in "/", so "https://x.ai/" would silently match
        # nothing and every call would fail CORS. Trim it, and drop repeats.
        origins = (o.strip().rstrip("/") for o in self.allowed_origins.split(","))
        return list(dict.fromkeys(o for o in origins if o))

    @property
    def cors_options(self) -> dict:
        """Keyword arguments for CORSMiddleware: the exact list, plus the staging-only pattern."""
        return {
            "allow_origins": self.allowed_origins_list,
            "allow_origin_regex": self.allowed_origin_regex.strip() or None,
            "allow_credentials": True,
            "allow_methods": ["*"],
            "allow_headers": ["*"],
        }


@lru_cache
def get_settings() -> Settings:
    return Settings()
