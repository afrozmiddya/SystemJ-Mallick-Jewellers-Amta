"""Environment configuration, secret management, and permanent public URL validation."""

from __future__ import annotations

import hashlib
import ipaddress
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

BASE_DIR = Path(__file__).resolve().parent.parent
_CAMPAIGN_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _load_dotenv_if_present() -> None:
    """Load local .env file for development if python-dotenv is installed."""
    env_path = BASE_DIR / ".env"
    if not env_path.exists() or os.getenv("VERCEL"):
        return
    try:
        from dotenv import load_dotenv

        load_dotenv(env_path, override=False)
    except ImportError:
        pass


def validate_public_origin(raw_url: str) -> str:
    """Validate PUBLIC_URL is a permanent public HTTPS origin (no path, query, localhost, or private IP)."""
    cleaned = (raw_url or "").strip().rstrip("/")
    if not cleaned:
        return ""
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() != "https":
        return ""
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return ""
    if parsed.path not in ("", "/"):
        return ""
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return ""
    blocked_hosts = {"localhost", "0.0.0.0"}
    blocked_suffixes = (".localhost", ".local", ".test", ".invalid", ".example")
    if host in blocked_hosts or host.endswith(blocked_suffixes):
        return ""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if not ip.is_global:
            return ""
    elif "." not in host:
        return ""
    return cleaned


@dataclass(frozen=True)
class Settings:
    base_dir: Path
    brand_path: Path
    reviews_path: Path
    is_vercel: bool
    public_origin: str
    raw_public_url: str
    campaign_id: str
    admin_password: str
    session_secret: str
    session_ttl_seconds: int
    redis_url: str
    redis_token: str
    local_db_path: Path
    rate_limit_preview_max: int
    rate_limit_preview_window: int
    rate_limit_event_max: int
    rate_limit_login_max: int
    rate_limit_login_window: int
    cookie_secure: bool
    use_redis: bool
    storage_backend: str

    @property
    def customer_url(self) -> str:
        """Permanent customer QR destination URL (always {PUBLIC_URL}/r)."""
        if not self.public_origin:
            return ""
        return f"{self.public_origin}/r"

    @property
    def admin_configured(self) -> bool:
        return len(self.admin_password) >= 12


def load_settings(overrides: dict | None = None) -> Settings:
    """Build runtime Settings from environment variables with optional test overrides."""
    _load_dotenv_if_present()
    env = dict(os.environ)
    if overrides:
        for k, v in overrides.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = str(v)

    is_vercel = bool(env.get("VERCEL"))
    raw_public_url = env.get("PUBLIC_URL", "").strip()
    if not raw_public_url and is_vercel and env.get("VERCEL_ENV") == "production":
        raw_public_url = "https://systemj-mallick-jewellers-amta.vercel.app"
    public_origin = validate_public_origin(raw_public_url)

    campaign_id = env.get("CAMPAIGN_ID", "amta-v1").strip() or "amta-v1"
    if is_vercel and not campaign_id.startswith("amta-"):
        raise ValueError("Set a dedicated amta- campaign namespace.")
    if not _CAMPAIGN_RE.match(campaign_id):
        raise ValueError("CAMPAIGN_ID must contain only letters, digits, '.', '_', or '-' (max 64 chars).")

    admin_password = env.get("ADMIN_PASSWORD", "")
    explicit_secret = env.get("SESSION_SECRET", "").strip()
    if explicit_secret:
        session_secret = explicit_secret
    elif admin_password:
        # Derive deterministic signing key across serverless invocations from ADMIN_PASSWORD.
        session_secret = hashlib.sha256(
            f"systemj-session-v1:{campaign_id}:{admin_password}".encode("utf-8")
        ).hexdigest()
    else:
        session_secret = ""

    redis_url = (
        env.get("UPSTASH_REDIS_REST_URL")
        or env.get("KV_REST_API_URL")
        or ""
    ).strip()
    redis_token = (
        env.get("UPSTASH_REDIS_REST_TOKEN")
        or env.get("KV_REST_API_TOKEN")
        or ""
    ).strip()

    use_redis = bool(redis_url or redis_token or is_vercel)
    storage_backend = "upstash-redis" if use_redis else "sqlite"

    raw_db = env.get("LOCAL_DB", "").strip()
    local_db_path = Path(raw_db) if raw_db else (BASE_DIR / "local.sqlite3")
    if not local_db_path.is_absolute():
        local_db_path = (BASE_DIR / local_db_path).resolve()

    cookie_secure_raw = env.get("COOKIE_SECURE", "").strip().lower()
    if cookie_secure_raw in {"1", "true", "yes", "on"}:
        cookie_secure = True
    elif cookie_secure_raw in {"0", "false", "no", "off"}:
        cookie_secure = False
    else:
        cookie_secure = is_vercel or bool(public_origin)

    return Settings(
        base_dir=BASE_DIR,
        brand_path=Path(env.get("BRAND_PATH", str(BASE_DIR / "brand.json"))),
        reviews_path=Path(env.get("REVIEWS_PATH", str(BASE_DIR / "reviews.json"))),
        is_vercel=is_vercel,
        public_origin=public_origin,
        raw_public_url=raw_public_url,
        campaign_id=campaign_id,
        admin_password=admin_password,
        session_secret=session_secret,
        session_ttl_seconds=max(300, int(env.get("SESSION_TTL_SECONDS", "43200"))),
        redis_url=redis_url,
        redis_token=redis_token,
        local_db_path=local_db_path,
        rate_limit_preview_max=max(1, int(env.get("RATE_LIMIT_PREVIEW_MAX", "30"))),
        rate_limit_preview_window=max(1, int(env.get("RATE_LIMIT_PREVIEW_WINDOW", "60"))),
        rate_limit_event_max=max(1, int(env.get("RATE_LIMIT_EVENT_MAX", "60"))),
        rate_limit_login_max=max(1, int(env.get("RATE_LIMIT_LOGIN_MAX", "10"))),
        rate_limit_login_window=max(1, int(env.get("RATE_LIMIT_LOGIN_WINDOW", "900"))),
        cookie_secure=cookie_secure,
        use_redis=use_redis,
        storage_backend=storage_backend,
    )
