"""Umumiy yordamchilar: platforma sozlamalari, audit, xavfsizlik hodisalari, xatolar jurnali, so'rov konteksti."""
from __future__ import annotations

import logging
import traceback
from typing import Any

from fastapi import Request

from . import db
from .config import settings

log = logging.getLogger("vitrino")

DEFAULT_PLATFORM_SETTINGS: dict[str, Any] = {
    "site_name": "VITRINO AI STUDIO",
    "registration_open": True,
    "require_email_verification": None,  # None = SMTP sozlangan bo'lsa True, aks holda False
    "maintenance_mode": False,
    "max_upload_mb": None,               # None = .env qiymati
    "max_project_minutes": None,
    "user_quota_mb": None,
    "max_concurrent_renders": 1,
    "allow_4k": True,
    "admin_media_access": False,         # admin foydalanuvchi media fayllarini ko'ra olishi (har bir kirish audit qilinadi)
    "light_mode_forced": None,           # None = RAMga qarab avtomatik
}


def get_setting(key: str) -> Any:
    row = db.q1("SELECT value FROM platform_settings WHERE key = ?", (key,))
    if row is not None:
        return db.jload(row["value"])
    return DEFAULT_PLATFORM_SETTINGS.get(key)


def all_settings() -> dict[str, Any]:
    out = dict(DEFAULT_PLATFORM_SETTINGS)
    for r in db.q("SELECT key, value FROM platform_settings"):
        out[r["key"]] = db.jload(r["value"])
    return out


def set_setting(key: str, value: Any, by: str | None) -> None:
    db.x(
        "INSERT INTO platform_settings(key, value, updated_at, updated_by) VALUES (?,?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
        (key, db.jdump(value), db.now_iso(), by),
    )


def effective_limits() -> dict[str, Any]:
    s = settings()
    st = all_settings()
    verify = st.get("require_email_verification")
    if verify is None:
        verify = s.smtp_configured
    return {
        "max_upload_mb": int(st.get("max_upload_mb") or s.max_upload_mb),
        "max_project_minutes": int(st.get("max_project_minutes") or s.max_project_minutes),
        "user_quota_mb": int(st.get("user_quota_mb") or s.default_quota_mb),
        "max_concurrent_renders": max(1, int(st.get("max_concurrent_renders") or 1)),
        "require_email_verification": bool(verify),
        "registration_open": bool(st.get("registration_open", True)),
        "maintenance_mode": bool(st.get("maintenance_mode", False)),
        "allow_4k": bool(st.get("allow_4k", True)),
    }


def client_ip(request: Request | None) -> str:
    if request is None:
        return ""
    if settings().trust_proxy:
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            return fwd.split(",")[0].strip()[:64]
    return (request.client.host if request.client else "")[:64]


def audit(admin: dict | None, action: str, target_type: str | None = None, target_id: str | None = None,
          details: dict | None = None, request: Request | None = None) -> None:
    db.x(
        "INSERT INTO admin_audit_logs(id, admin_id, admin_email, action, target_type, target_id, details, ip, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (db.new_id(), admin["id"] if admin else None, admin["email"] if admin else None, action, target_type,
         target_id, db.jdump(details or {}), client_ip(request), db.now_iso()),
    )


def security_event(kind: str, request: Request | None = None, user_id: str | None = None,
                   email: str | None = None, details: dict | None = None) -> None:
    try:
        db.x(
            "INSERT INTO security_events(id, kind, user_id, email, ip, details, created_at) VALUES (?,?,?,?,?,?,?)",
            (db.new_id(), kind, user_id, (email or "")[:200] or None, client_ip(request), db.jdump(details or {}),
             db.now_iso()),
        )
    except Exception:  # jurnal yozish asosiy oqimni buzmasin
        log.exception("security_event yozilmadi")


def log_error(source: str, message: str, details: str = "", user_id: str | None = None, path: str | None = None) -> None:
    try:
        db.x(
            "INSERT INTO error_logs(id, source, message, details, user_id, path, created_at) VALUES (?,?,?,?,?,?,?)",
            (db.new_id(), source, message[:500], details[-6000:], user_id, path, db.now_iso()),
        )
    except Exception:
        log.exception("error_logs yozilmadi")


def format_exc() -> str:
    return traceback.format_exc()
