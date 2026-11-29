import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal


SUPPORTED_ASYMMETRIC_ALGS = frozenset({"ES256", "RS256"})
SUPPORTED_SAMESITE = frozenset({"lax", "strict", "none"})
DEFAULT_ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


@dataclass(frozen=True)
class Settings:
    supabase_url: str
    supabase_publishable_key: str
    supabase_secret_key: str
    supabase_jwt_algs: tuple[str, ...]
    supabase_jwt_secret: str
    guest_hash_secret: str
    cors_origins: tuple[str, ...]
    supabase_timeout_seconds: float = 5.0
    trusted_proxy_ips: tuple[str, ...] = ()
    guest_cookie_secure: bool = True
    guest_cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    guest_cookie_max_age_seconds: int = 2592000

    @property
    def jwks_url(self) -> str:
        return f"{self.supabase_url}/auth/v1/.well-known/jwks.json"

    @property
    def jwt_issuer(self) -> str:
        return f"{self.supabase_url}/auth/v1"


def _parse_csv(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in value.split(",") if item.strip())


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or not value.strip():
        return default
    lowered = value.strip().lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    return default


def _parse_positive_float(value: str | None, default: float) -> float:
    if value is None or not value.strip():
        return default
    try:
        parsed = float(value.strip())
        return parsed if parsed > 0 else default
    except ValueError:
        return default


def _parse_positive_int(value: str | None, default: int) -> int:
    if value is None or not value.strip():
        return default
    try:
        parsed = int(value.strip())
        return parsed if parsed > 0 else default
    except ValueError:
        return default


def load_dotenv_file(env_path: Path = DEFAULT_ENV_PATH) -> None:
    """Populate unset environment variables from a local .env file."""
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


@lru_cache(maxsize=1)
def _load_default_dotenv_once() -> None:
    load_dotenv_file()


def get_settings() -> Settings:
    """Load backend settings from environment variables."""
    _load_default_dotenv_once()
    supabase_url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    raw_algs = os.getenv("SUPABASE_JWT_ALG", "ES256,RS256").strip()
    algs = tuple(alg.upper() for alg in _parse_csv(raw_algs))
    samesite_raw = os.getenv("GUEST_COOKIE_SAMESITE", "lax").strip().lower()
    samesite: Literal["lax", "strict", "none"] = (
        samesite_raw if samesite_raw in SUPPORTED_SAMESITE else "lax"  # type: ignore[assignment]
    )
    cookie_secure = _parse_bool(os.getenv("GUEST_COOKIE_SECURE"), True)
    if samesite == "none":
        cookie_secure = True
    return Settings(
        supabase_url=supabase_url,
        supabase_publishable_key=os.getenv("SUPABASE_PUBLISHABLE_KEY", "").strip(),
        supabase_secret_key=os.getenv("SUPABASE_SECRET_KEY", "").strip(),
        supabase_jwt_algs=algs,
        supabase_jwt_secret=os.getenv("SUPABASE_JWT_SECRET", "").strip(),
        guest_hash_secret=os.getenv("GUEST_HASH_SECRET", "").strip(),
        cors_origins=tuple(origin.rstrip("/") for origin in _parse_csv(os.getenv("CORS_ORIGINS", "")) if origin.rstrip("/")),
        supabase_timeout_seconds=_parse_positive_float(os.getenv("SUPABASE_TIMEOUT_SECONDS"), 5.0),
        trusted_proxy_ips=_parse_csv(os.getenv("TRUSTED_PROXY_IPS", "")),
        guest_cookie_secure=cookie_secure,
        guest_cookie_samesite=samesite,
        guest_cookie_max_age_seconds=_parse_positive_int(os.getenv("GUEST_COOKIE_MAX_AGE_SECONDS"), 2592000),
    )
