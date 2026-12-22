"""FastAPI bog'liqliklari: sessiya, CSRF, rol tekshiruvi, egalik tekshiruvi.

MUHIM: rol va holat HAR SO'ROVDA ma'lumotlar bazasidan o'qiladi (tokenga ishonilmaydi).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Depends, HTTPException, Request

from . import db
from .config import settings
from .core import client_ip, effective_limits, security_event
from .security import ID_RE, safe_equal, token_hash

COOKIE_NAME = "vitrino_session"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _parse(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)


def user_public(u: dict[str, Any] | Any) -> dict[str, Any]:
    u = dict(u)
    return {
        "id": u["id"],
        "email": u["email"],
        "name": u["name"],
        "role": u["role"],
        "status": u["status"],
        "email_verified": bool(u["email_verified"]),
        "has_avatar": bool(u.get("avatar_path")),
        "created_at": u["created_at"],
        "last_login_at": u.get("last_login_at"),
        "last_active_at": u.get("last_active_at"),
    }


def _check_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    if not origin:
        return True  # brauzer bo'lmagan mijozlar; CSRF tokeni baribir talab qilinadi
    allowed = set(settings().frontend_origins)
    o = origin.rstrip("/")
    if o in allowed:
        return True
    host = request.headers.get("host")
    # Same-origin (masalan /admin paneli backend'dan beriladi): Origin so'rov manzili bilan bir xil.
    return bool(host) and o == f"{request.url.scheme}://{host}"


def load_session(request: Request) -> tuple[dict[str, Any], dict[str, Any]] | None:
    token = request.cookies.get(COOKIE_NAME)
    if not token or len(token) > 200:
        return None
    sess = db.q1("SELECT * FROM sessions WHERE id = ?", (token_hash(token),))
    if sess is None:
        return None
    now = datetime.now(timezone.utc)
    if _parse(sess["expires_at"]) < now:
        db.x("DELETE FROM sessions WHERE id = ?", (sess["id"],))
        return None
    user = db.q1("SELECT * FROM users WHERE id = ?", (sess["user_id"],))
    if user is None:
        return None
    return dict(sess), dict(user)


def current_user(request: Request) -> dict[str, Any]:
    loaded = load_session(request)
    if loaded is None:
        raise HTTPException(401, "Tizimga kirish talab qilinadi.")
    sess, user = loaded
    if user["status"] != "active":
        raise HTTPException(403, "Hisobingiz bloklangan. Administrator bilan bog'laning.")
    if request.method not in SAFE_METHODS:
        if not _check_origin(request):
            security_event("csrf_failed", request, user["id"], user["email"], {"reason": "origin"})
            raise HTTPException(403, "So'rov manbasi ruxsat etilmagan.")
        header = request.headers.get("x-csrf-token", "")
        if not header or not safe_equal(header, sess["csrf_token"]):
            security_event("csrf_failed", request, user["id"], user["email"], {"reason": "token"})
            raise HTTPException(403, "CSRF tokeni noto'g'ri. Sahifani yangilang.")
    if effective_limits()["maintenance_mode"] and user["role"] != "admin" and not request.url.path.startswith("/api/auth/"):
        raise HTTPException(503, "Platformada texnik ishlar olib borilmoqda. Keyinroq urinib ko'ring.")
    # last_seen / last_active ni kamida 60 soniyada bir yangilash
    try:
        if (datetime.now(timezone.utc) - _parse(sess["last_seen_at"])).total_seconds() > 60:
            ts = db.now_iso()
            db.x("UPDATE sessions SET last_seen_at = ? WHERE id = ?", (ts, sess["id"]))
            db.x("UPDATE users SET last_active_at = ? WHERE id = ?", (ts, user["id"]))
    except Exception:
        pass
    request.state.session = sess
    request.state.user = user
    return user


def require_staff(request: Request, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """Admin yoki moderator (faqat o'qish uchun)."""
    if user["role"] not in ("admin", "moderator"):
        security_event("forbidden", request, user["id"], user["email"], {"path": request.url.path})
        raise HTTPException(403, "Bu bo'lim faqat administratorlar uchun.")
    if request.method not in SAFE_METHODS and user["role"] != "admin":
        raise HTTPException(403, "Moderator faqat ko'rish huquqiga ega.")
    return user


def require_admin(request: Request, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    if user["role"] != "admin":
        security_event("forbidden", request, user["id"], user["email"], {"path": request.url.path})
        raise HTTPException(403, "Bu amal faqat administrator uchun.")
    return user


def check_id(value: str) -> str:
    if not ID_RE.match(value or ""):
        raise HTTPException(404, "Topilmadi.")
    return value


def get_project(project_id: str, user: dict[str, Any]) -> dict[str, Any]:
    check_id(project_id)
    row = db.q1("SELECT * FROM projects WHERE id = ? AND user_id = ?", (project_id, user["id"]))
    if row is None:  # mavjud emas yoki boshqa odamniki — bir xil javob
        raise HTTPException(404, "Loyiha topilmadi.")
    return dict(row)


def get_asset(asset_id: str, user: dict[str, Any]) -> dict[str, Any]:
    check_id(asset_id)
    row = db.q1("SELECT * FROM media_assets WHERE id = ? AND user_id = ?", (asset_id, user["id"]))
    if row is None:
        raise HTTPException(404, "Fayl topilmadi.")
    return dict(row)


def ip_of(request: Request) -> str:
    return client_ip(request)


def rate_limit(request: Request, key: str, limit: int, window: float, extra: str = "") -> None:
    from .security import limiter

    ok, retry = limiter.hit(f"{key}:{client_ip(request)}:{extra}", limit, window)
    if not ok:
        security_event("rate_limited", request, details={"key": key})
        raise HTTPException(429, f"Juda ko'p urinish. {retry} soniyadan keyin qayta urinib ko'ring.",
                            headers={"Retry-After": str(retry)})


def future_iso(**kwargs: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(**kwargs)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
