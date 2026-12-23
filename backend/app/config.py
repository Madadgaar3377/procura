from functools import lru_cache
import json
from pathlib import Path

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


# Matching candidate page size floor (see Settings._floor_matching_batch_size).
MATCHING_BATCH_SIZE_FLOOR = 500


class Settings(BaseSettings):
    app_env: str = 'development'
    embedded_import_worker_enabled: bool = True
    database_url: str = 'sqlite:///./data/procurement.db'
    jwt_secret: str = 'CHANGE_ME_FOR_LOCAL_ONLY'
    jwt_issuer: str = Field(default='procura', min_length=1, max_length=200)
    jwt_audience: str = Field(default='procura-api', min_length=1, max_length=200)
    token_minutes: int = 30
    refresh_days: int = 7
    admin_bootstrap_key: str = ''
    redis_url: str = ''
    trusted_proxy_cidrs: str = Field(
        default='127.0.0.1/32,::1/128',
        validation_alias=AliasChoices('trusted_proxy_cidrs', 'TRUSTED_PROXY_CIDRS'),
    )
    trust_cloudflare_proxy: bool = Field(
        default=False,
        validation_alias=AliasChoices('trust_cloudflare_proxy', 'TRUST_CLOUDFLARE_PROXY'),
    )
    cloudflare_proxy_cidrs: str = Field(
        default='',
        validation_alias=AliasChoices('cloudflare_proxy_cidrs', 'CLOUDFLARE_PROXY_CIDRS'),
    )
    cors_origins: str = 'https://www.procumaterial.com,https://procumaterial.com,http://localhost:3000'

    @field_validator('cors_origins', mode='before')
    @classmethod
    def _normalize_cors_origins(cls, value: object) -> str:
        """Accept the comma-separated and JSON-array forms used in deployments."""
        if isinstance(value, str):
            candidate = value.strip()
            if candidate.startswith('['):
                try:
                    value = json.loads(candidate)
                except json.JSONDecodeError as exc:
                    raise ValueError('CORS_ORIGINS must be a comma-separated list or JSON array') from exc
            else:
                value = candidate.split(',')
        if not isinstance(value, (list, tuple)) or not all(isinstance(origin, str) for origin in value):
            raise ValueError('CORS_ORIGINS must be a comma-separated list or JSON array')
        origins = [origin.strip().rstrip('/') for origin in value if origin.strip()]
        if any(origin == '*' for origin in origins):
            raise ValueError('CORS_ORIGINS cannot include wildcard origins')
        return ','.join(dict.fromkeys(origins))

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin for origin in self.cors_origins.split(',') if origin]
    database_connect_timeout: int = Field(default=5,ge=1,le=30)
    database_lock_timeout_ms: int = Field(default=3000,ge=100,le=30000)
    database_statement_timeout_ms: int = Field(default=15000,ge=1000,le=120000)
    database_sslrootcert: str = ''
    db_pool_size: int = Field(default=3, ge=1, le=50, validation_alias=AliasChoices('db_pool_size', 'DB_POOL_SIZE'))
    db_max_overflow: int = Field(default=1, ge=0, le=50, validation_alias=AliasChoices('db_max_overflow', 'DB_MAX_OVERFLOW'))
    db_pool_timeout: int = Field(default=10, ge=1, le=60, validation_alias=AliasChoices('db_pool_timeout', 'DB_POOL_TIMEOUT'))
    db_pool_recycle: int = Field(default=1800, ge=60, le=7200, validation_alias=AliasChoices('db_pool_recycle', 'DB_POOL_RECYCLE'))
    worker_db_pool_size: int = Field(default=1, ge=1, le=20, validation_alias=AliasChoices('worker_db_pool_size', 'WORKER_DB_POOL_SIZE'))
    worker_db_max_overflow: int = Field(default=1, ge=0, le=20, validation_alias=AliasChoices('worker_db_max_overflow', 'WORKER_DB_MAX_OVERFLOW'))
    db_slow_query_ms: int = Field(default=1000, ge=50, le=60000, validation_alias=AliasChoices('db_slow_query_ms', 'DB_SLOW_QUERY_MS'))
    db_expected_api_workers: int = Field(default=2, ge=1, le=32, validation_alias=AliasChoices('db_expected_api_workers', 'DB_EXPECTED_API_WORKERS'))
    db_expected_bg_workers: int = Field(default=5, ge=0, le=32, validation_alias=AliasChoices('db_expected_bg_workers', 'DB_EXPECTED_BG_WORKERS'))
    supplier_import_batch_size: int = Field(default=10, ge=1, le=500)
    supplier_import_max_rows: int = Field(default=100_000, ge=1000, le=500_000)
    supplier_import_max_bytes: int = Field(default=25_000_000, ge=1_000_000, le=100_000_000)
    mock_notifications: bool = True
    auth_delivery_auto_dispatch: bool = True
    recovery_minutes: int = Field(default=10, ge=5, le=30)
    otp_resend_seconds: int = Field(default=60, ge=30, le=300)
    sms_provider: str = 'android_gateway'
    sms_gateway_enabled: bool = False
    sms_gateway_mode: str = 'mock'
    notification_test_phone: str = Field(default='',validation_alias=AliasChoices('notification_test_phone','sms_test_phone','test_phone'))
    notification_test_email: str = Field(default='',validation_alias=AliasChoices('notification_test_email','smtp_test_email','test_email'))
    notification_default_country: str = 'SA'
    sms_gate_api_url: str = Field(
        default='https://api.sms-gate.app/3rdparty/v1/messages',
        validation_alias=AliasChoices('sms_gate_api_url', 'sms_gateway_api_url', 'sms_gateway_base_url'),
    )
    sms_gate_username: str = Field(
        default='',
        validation_alias=AliasChoices('sms_gate_username', 'sms_gateway_username'),
    )
    sms_gate_password: str = Field(
        default='',
        validation_alias=AliasChoices('sms_gate_password', 'sms_gateway_password'),
    )

    @field_validator('sms_gate_api_url', mode='after')
    @classmethod
    def _normalize_sms_gate_url(cls, v: str) -> str:
        v = (v or '').rstrip('/')
        if v and not v.endswith('/3rdparty/v1/messages'):
            v = f'{v}/3rdparty/v1/messages'
        return v
    # WhatsApp Business Cloud API (Meta). Business-initiated messages require an
    # approved message template whose body takes: reference, buyer, matched item
    # count, deadline and the magic link, in that order.
    whatsapp_enabled: bool = False
    whatsapp_access_token: SecretStr = SecretStr('')
    whatsapp_phone_number_id: str = ''
    whatsapp_api_version: str = Field(default='v21.0', pattern=r'^v[0-9]+\.[0-9]+$')
    whatsapp_rfq_template: str = 'rfq_quick_quote'
    whatsapp_template_language: str = 'en'
    whatsapp_app_secret: SecretStr = SecretStr('')
    whatsapp_verify_token: SecretStr = SecretStr('')
    # When set, every external RFQ notification is redirected to these controlled
    # recipients (staging / acceptance tests). Leave blank in production.
    notification_redirect_email: str = ''
    notification_redirect_phone: str = ''
    magic_link_days: int = Field(default=14, ge=1, le=30)
    support_url: str = ''
    frontend_url: str = 'https://procumaterial.com'
    smtp_host: str = Field(
        default='mail.spacemail.com',
        validation_alias=AliasChoices('smtp_host', 'SMTP_HOST'),
    )
    smtp_port: int = Field(
        default=465,
        ge=1,
        le=65535,
        validation_alias=AliasChoices('smtp_port', 'SMTP_PORT'),
    )
    smtp_security: str = Field(
        default='SSL/TLS',
        validation_alias=AliasChoices('smtp_security', 'SMTP_SECURITY'),
    )
    smtp_username: str = Field(
        default='',
        validation_alias=AliasChoices('smtp_username', 'SMTP_USERNAME'),
    )
    smtp_password: str = Field(
        default='',
        validation_alias=AliasChoices('smtp_password', 'SMTP_PASSWORD'),
    )
    smtp_from_email: str = Field(
        default='',
        validation_alias=AliasChoices('smtp_from_email', 'SMTP_FROM_EMAIL'),
    )
    smtp_from_name: str = Field(
        default='Procumaterial',
        validation_alias=AliasChoices('smtp_from_name', 'SMTP_FROM_NAME'),
    )
    smtp_use_tls: bool = Field(
        default=True,
        validation_alias=AliasChoices('smtp_use_tls', 'SMTP_USE_TLS'),
    )
    smtp_reply_to: str = ''
    field_encryption_key: str = ''
    delivery_timeout_seconds: int = Field(default=10,ge=1,le=30)
    delivery_max_attempts: int = Field(default=5,ge=1,le=10)
    delivery_status_max_polls: int = Field(default=24,ge=1,le=100)
    # Email lane pause after a provider-level SMTP rejection (sender/policy/quota/auth),
    # and how many pauses an unsent message may wait through before it fails.
    smtp_failure_pause_seconds: int = Field(default=900,ge=60,le=86400)
    delivery_max_deferrals: int = Field(default=48,ge=1,le=500)
    # Optional SMTP envelope sender (Return-Path / MAIL FROM) for bounces, e.g. a
    # dedicated bounces@ mailbox processed by app.bounce_worker. Empty keeps the
    # existing behaviour (envelope sender = From address). Only set it to an address
    # the authenticated SMTP account is allowed to use, or the provider rejects mail.
    smtp_envelope_from: str = ''
    # Provider sending limits shared by every email/SMS worker (counted in the database,
    # so separate lane processes and hosts share one budget). 0 disables a limit.
    email_send_limit_per_minute: int = Field(default=20,ge=0,le=10_000)
    email_send_limit_per_hour: int = Field(default=250,ge=0,le=1_000_000)
    sms_send_limit_per_minute: int = Field(default=10,ge=0,le=10_000)
    # Outbox batch size per poll, and the share of one batch a single buyer/RFQ may
    # take so one large RFQ cannot starve every other organization's notifications.
    outbox_batch_size: int = Field(default=25,ge=1,le=500)
    outbox_org_batch_share: int = Field(default=10,ge=1,le=500)
    # Soft bounces (mailbox full, temporary 4.x.x after provider acceptance) are resent
    # with exponential backoff up to this many times; hard bounces never are.
    email_soft_bounce_max_retries: int = Field(default=3,ge=0,le=10)
    email_soft_bounce_base_delay_seconds: int = Field(default=1800,ge=60,le=86400)
    # Signed provider bounce/delivery webhooks (HMAC-SHA256 of the raw body). Empty
    # disables the webhook endpoint.
    email_webhook_secret: SecretStr = SecretStr('')
    # Dedicated return-path mailbox polled over IMAPS by app.bounce_worker. Empty host
    # disables IMAP processing. Use a dedicated mailbox, not the business inbox.
    bounce_imap_host: str = ''
    bounce_imap_port: int = Field(default=993,ge=1,le=65535)
    bounce_imap_username: str = ''
    bounce_imap_password: SecretStr = SecretStr('')
    bounce_imap_folder: str = 'INBOX'
    # Processed reports are moved here (created if missing); empty only flags \Seen.
    bounce_imap_processed_folder: str = 'Processed-Bounces'
    # Supplier portal: restricted session lifetime and recipient verification code.
    supplier_portal_session_hours: int = Field(default=8,ge=1,le=72)
    supplier_portal_code_minutes: int = Field(default=15,ge=5,le=60)
    # Shared secret configured as the SMS Gateway for Android webhook signing key.
    # Empty disables the webhook endpoint (status polling still reconciles messages).
    sms_gate_webhook_signing_key: SecretStr = SecretStr('')
    upload_dir: str = './data/private'
    max_upload_bytes: int = 5_000_000
    r2_enabled: bool = False
    r2_account_id: str = ''
    r2_access_key_id: str = ''
    r2_secret_access_key: str = ''
    r2_endpoint_url: str = ''
    r2_region: str = 'auto'
    r2_public_bucket: str = 'procumaterial-public'
    r2_private_bucket: str = 'procumaterial-private'
    r2_public_base_url: str = ''
    r2_presigned_upload_ttl: int = Field(default=300, ge=60, le=900)
    r2_presigned_download_ttl: int = Field(default=300, ge=60, le=900)
    r2_max_image_bytes: int = Field(default=10_485_760, ge=1)
    r2_max_document_bytes: int = Field(default=26_214_400, ge=1)
    r2_allowed_origins: str = ''
    matching_batch_size: int = Field(default=2500, ge=MATCHING_BATCH_SIZE_FLOOR, le=20000)
    # Retained for deployment compatibility; publication now only queues matching.
    matching_publish_time_budget_seconds: float = Field(default=5.0, ge=0, le=30)
    # Each worker claim of a matching job runs pages until this budget (below the
    # outbox lease) is spent, then the job continues on the next poll.
    matching_worker_time_budget_seconds: float = Field(default=25, ge=1, le=60)
    matching_worker_concurrency: int = Field(default=2, ge=1, le=8)
    # The legacy single-process worker (--lane all) also runs a thread that polls
    # only RFQ matching jobs, so a long Excel import step cannot delay matching.
    matching_reserved_worker: bool = True
    quotation_worker_concurrency: int = Field(default=2, ge=1, le=8)
    matching_max_attempts: int = Field(default=5, ge=1, le=10)
    import_max_retries: int = Field(default=3, ge=1, le=10)
    # A worker poll stops claiming further outbox events after this many seconds so
    # one poll cannot run for minutes and starve the other queues.
    outbox_poll_time_budget_seconds: float = Field(default=30, ge=1, le=600)
    # Manual buyer reminders: one per supplier invitation within this window, and at most
    # this many reminder requests per buyer user per hour.
    rfq_reminder_cooldown_hours: float = Field(default=24, ge=0.25, le=720)
    rfq_reminder_requests_per_hour: int = Field(default=20, ge=1, le=500)
    # A queued/continuing matching job that has not progressed for this long is reported
    # as failed (worker stopped). It stays queued and resumes when a worker runs.
    matching_stalled_after_seconds: int = Field(default=180, ge=60, le=86400)
    # Product description matching (calibrated 2026-12-05 against the imported supplier data).
    # Share of the RFQ line's product words a supplier product description must cover.
    matching_fuzzy_min_coverage: float = Field(default=0.75, ge=0.5, le=1.0)
    # Similarity at which two words are treated as the same word (spelling variants).
    matching_fuzzy_word_ratio: float = Field(default=0.84, ge=0.7, le=1.0)
    # An imported product list repeated verbatim for more suppliers than this is a
    # category template (copied from the Material Master), not supplier product evidence.
    matching_shared_list_max_suppliers: int = Field(default=10, ge=1, le=1_000_000)
    # ...but only when the shared list names at least this many products. A list (or an
    # imported capability link set) naming a single product is an explicit statement that
    # the supplier offers that product, however many suppliers make the same statement.
    matching_template_min_products: int = Field(default=2, ge=2, le=10_000)
    # Related supplier products that share at least this share of the line's product words
    # (and at least two words, including the supplier product's own head noun) but do not
    # establish product identity are reported as Potential Product Matches for review.
    matching_potential_min_coverage: float = Field(default=0.5, ge=0.3, le=1.0)
    # Word similarity threshold for the pg_trgm candidate prefilter (misspelt product words).
    matching_trgm_word_threshold: float = Field(default=0.5, ge=0.3, le=1.0)
    gemini_api_key: SecretStr = SecretStr('')
    gemini_model: str = Field(default='gemini-2.5-flash',pattern=r'^[a-zA-Z0-9.-]+$')
    gemini_enabled: bool = Field(default=True, validation_alias=AliasChoices('gemini_enabled', 'GEMINI_ENABLED'))
    gemini_timeout_seconds: float = Field(default=10, ge=0.1, le=180)
    gemini_max_retries: int = Field(default=2, ge=0, le=5, validation_alias=AliasChoices('gemini_max_retries', 'GEMINI_MAX_RETRIES'))
    material_match_high_threshold: int = Field(default=90, ge=50, le=100)
    material_match_medium_threshold: int = Field(default=65, ge=30, le=95)
    require_capability_approval: bool = False
    cookie_domain: str = Field(default='', validation_alias=AliasChoices('cookie_domain', 'COOKIE_DOMAIN'))

    @field_validator('gemini_timeout_seconds', mode='before')
    @classmethod
    def _normalize_gemini_timeout(cls, value: object) -> float:
        try:
            numeric = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return 10.0
        # Convert accidental millisecond values (e.g. 180000) to seconds safely.
        if numeric > 1000:
            numeric = numeric / 1000.0
        return max(0.1, min(180.0, numeric))

    @field_validator('matching_batch_size', mode='before')
    @classmethod
    def _floor_matching_batch_size(cls, value: object) -> int:
        """Candidate page size, not a supplier cap: tiny pages multiply round trips.

        Each page re-runs the candidate CTE plus ~17 statements and one commit.
        A deployed value of 5 turned a 10,000-supplier RFQ into ~800 pages; on a
        remote PostgreSQL every page pays network latency per statement. Values
        below the floor are raised (with a warning) instead of failing startup.
        """
        try:
            numeric = int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return 2500
        if numeric < MATCHING_BATCH_SIZE_FLOOR:
            import logging
            logging.getLogger(__name__).warning(
                'MATCHING_BATCH_SIZE=%s is below the safe floor; using %s',
                numeric, MATCHING_BATCH_SIZE_FLOOR,
            )
            return MATCHING_BATCH_SIZE_FLOOR
        return numeric
    model_config = SettingsConfigDict(env_file=Path(__file__).resolve().parents[1] / '.env', extra='ignore')

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == 'production'

    @property
    def resolved_cookie_domain(self) -> str | None:
        configured = self.cookie_domain.strip()
        if configured:
            return configured
        if not self.is_production:
            return None
        from urllib.parse import urlparse
        import ipaddress
        host = (urlparse(self.frontend_url).hostname or '').strip().lower()
        if not host or host in {'localhost', '127.0.0.1', '::1'} or '.' not in host:
            return None
        try:
            ipaddress.ip_address(host)
            return None
        except ValueError:
            pass
        parts = host.split('.')
        apex = '.'.join(parts[-2:]) if len(parts) >= 2 else host
        return f'.{apex}'

    @property
    def is_test(self) -> bool:
        return self.app_env.lower() == 'test'

    def validate_r2(self) -> None:
        if not self.r2_enabled:
            return
        required = (self.r2_account_id, self.r2_access_key_id, self.r2_secret_access_key,
                    self.r2_endpoint_url, self.r2_public_bucket, self.r2_private_bucket)
        if not all(value.strip() for value in required):
            raise RuntimeError('R2 is enabled but required R2 configuration is incomplete')
        expected = f'https://{self.r2_account_id}.r2.cloudflarestorage.com'
        if self.r2_endpoint_url.rstrip('/') != expected:
            raise RuntimeError('R2_ENDPOINT_URL must use the configured Cloudflare account endpoint')
        if self.r2_region != 'auto':
            raise RuntimeError('R2_REGION must be auto')


def normalize_database_url(url: str) -> str:
    """Use the installed psycopg v3 driver for ordinary PostgreSQL URLs."""
    if url.startswith('postgres://'):
        return 'postgresql+psycopg://' + url[len('postgres://'):]
    if url.startswith('postgresql://'):
        return 'postgresql+psycopg://' + url[len('postgresql://'):]
    if url.startswith('postgresql+psycopg2://'):
        return 'postgresql+psycopg://' + url[len('postgresql+psycopg2://'):]
    return url

@lru_cache
def get_settings() -> Settings:
    return Settings()
