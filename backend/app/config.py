"""Sozlamalar. Barcha maxfiy qiymatlar .env / muhit o'zgaruvchilaridan olinadi."""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_DIR = BACKEND_DIR.parent


def _load_dotenv() -> None:
    """Minimal .env o'quvchi (qo'shimcha kutubxonasiz). Mavjud muhit o'zgaruvchisi ustun."""
    for candidate in (PROJECT_DIR / ".env", BACKEND_DIR / ".env"):
        if not candidate.is_file():
            continue
        for raw in candidate.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            os.environ.setdefault(key, value)


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    db_path: Path
    secret_key: str
    frontend_origins: tuple[str, ...]
    cookie_secure: bool
    cookie_samesite: str
    session_days: int
    max_upload_mb: int
    max_project_minutes: int
    default_quota_mb: int
    trust_proxy: bool
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str
    smtp_from: str
    smtp_starttls: bool
    ffmpeg_bin: str
    ffprobe_bin: str
    ollama_url: str
    public_url: str
    admin_embed_origins: tuple[str, ...]
    sso_secret: str
    worker_enabled: bool
    log_level: str

    @property
    def smtp_configured(self) -> bool:
        return bool(self.smtp_host and self.smtp_from)

    @property
    def users_dir(self) -> Path:
        return self.data_dir / "users"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def models_dir(self) -> Path:
        return self.data_dir / "models"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"


def load_settings() -> Settings:
    _load_dotenv()
    data_dir = Path(os.environ.get("VITRINO_DATA_DIR") or (PROJECT_DIR / "data")).expanduser().resolve()
    db_path = Path(os.environ.get("VITRINO_DB_PATH") or (data_dir / "vitrino.db")).expanduser().resolve()
    secret = os.environ.get("VITRINO_SECRET_KEY", "").strip()
    if not secret:
        # Maxfiy kalit berilmagan: jarayon uchun tasodifiy kalit (qayta ishga tushganda o'zgaradi).
        import secrets as _s

        secret = _s.token_urlsafe(48)
    origins = tuple(
        o.strip().rstrip("/")
        for o in (os.environ.get("VITRINO_FRONTEND_ORIGINS") or "http://localhost:3000,http://127.0.0.1:3000").split(",")
        if o.strip()
    )
    return Settings(
        data_dir=data_dir,
        db_path=db_path,
        secret_key=secret,
        frontend_origins=origins,
        cookie_secure=_bool("VITRINO_COOKIE_SECURE", False),
        cookie_samesite=(os.environ.get("VITRINO_COOKIE_SAMESITE") or "lax").lower(),
        session_days=_int("VITRINO_SESSION_DAYS", 14),
        max_upload_mb=_int("VITRINO_MAX_UPLOAD_MB", 4096),
        max_project_minutes=_int("VITRINO_MAX_PROJECT_MINUTES", 45),
        default_quota_mb=_int("VITRINO_DEFAULT_QUOTA_MB", 20480),
        trust_proxy=_bool("VITRINO_TRUST_PROXY", False),
        smtp_host=os.environ.get("VITRINO_SMTP_HOST", ""),
        smtp_port=_int("VITRINO_SMTP_PORT", 587),
        smtp_user=os.environ.get("VITRINO_SMTP_USER", ""),
        smtp_password=os.environ.get("VITRINO_SMTP_PASSWORD", ""),
        smtp_from=os.environ.get("VITRINO_SMTP_FROM", ""),
        smtp_starttls=_bool("VITRINO_SMTP_STARTTLS", True),
        ffmpeg_bin=os.environ.get("VITRINO_FFMPEG", "ffmpeg"),
        ffprobe_bin=os.environ.get("VITRINO_FFPROBE", "ffprobe"),
        ollama_url=(os.environ.get("VITRINO_OLLAMA_URL") or "http://127.0.0.1:11434").rstrip("/"),
        public_url=(os.environ.get("VITRINO_PUBLIC_URL") or "http://localhost:3000").rstrip("/"),
        admin_embed_origins=tuple(o.strip().rstrip("/") for o in (os.environ.get("VITRINO_ADMIN_EMBED_ORIGINS") or "").split(",") if o.strip()),
        sso_secret=os.environ.get("VITRINO_SSO_SECRET", "").strip(),
        worker_enabled=_bool("VITRINO_WORKER_ENABLED", True),
        log_level=(os.environ.get("VITRINO_LOG_LEVEL") or "INFO").upper(),
    )


@lru_cache(maxsize=1)
def settings() -> Settings:
    return load_settings()


def reset_settings() -> None:
    settings.cache_clear()
