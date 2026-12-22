from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from .. import db
from ..config import settings
from ..core import effective_limits, security_event
from ..deps import COOKIE_NAME, current_user, future_iso, load_session, rate_limit, user_public
from ..mailer import send_email
from ..security import (EMAIL_RE, burn_password_time, check_password_policy, hash_password, new_token, token_hash,
                        verify_password)
from ..storage import storage

router = APIRouter(prefix="/api/auth", tags=["auth"])

MAX_FAILED = 5
LOCK_MINUTES = 15


class RegisterIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    email: str = Field(max_length=200)
    password: str = Field(max_length=200)


class LoginIn(BaseModel):
    email: str = Field(max_length=200)
    password: str = Field(max_length=200)


class TokenIn(BaseModel):
    token: str = Field(max_length=200)


class EmailIn(BaseModel):
    email: str = Field(max_length=200)


class ResetIn(BaseModel):
    token: str = Field(max_length=200)
    password: str = Field(max_length=200)


class ProfileIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class PasswordChangeIn(BaseModel):
    current_password: str = Field(max_length=200)
    new_password: str = Field(max_length=200)


class DeleteAccountIn(BaseModel):
    password: str = Field(max_length=200)


def _set_cookie(response: Response, token: str) -> None:
    s = settings()
    samesite = s.cookie_samesite if s.cookie_samesite in {"lax", "strict", "none"} else "lax"
    response.set_cookie(
        COOKIE_NAME, token, max_age=s.session_days * 86400, httponly=True,
        secure=s.cookie_secure or samesite == "none", samesite=samesite, path="/",
    )


def create_session(response: Response, request: Request, user_id: str) -> str:
    token = new_token()
    csrf = new_token()
    ts = db.now_iso()
    db.x("DELETE FROM sessions WHERE expires_at < ?", (ts,))
    db.x(
        "INSERT INTO sessions(id, user_id, csrf_token, created_at, expires_at, last_seen_at, ip, user_agent) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (token_hash(token), user_id, csrf, ts, future_iso(days=settings().session_days), ts,
         request.client.host if request.client else "", (request.headers.get("user-agent") or "")[:200]),
    )
    db.x("UPDATE users SET last_login_at = ?, last_active_at = ?, failed_logins = 0, locked_until = NULL WHERE id = ?",
         (ts, ts, user_id))
    _set_cookie(response, token)
    return csrf


def _issue_email_token(user_id: str, purpose: str, hours: float) -> str:
    token = new_token()
    db.x("DELETE FROM email_tokens WHERE user_id = ? AND purpose = ?", (user_id, purpose))
    db.x(
        "INSERT INTO email_tokens(id, user_id, purpose, created_at, expires_at) VALUES (?,?,?,?,?)",
        (token_hash(token), user_id, purpose, db.now_iso(), future_iso(hours=hours)),
    )
    return token


def _send_verification(user: dict[str, Any]) -> None:
    token = _issue_email_token(user["id"], "verify", 48)
    link = f"{settings().public_url}/verify?token={token}"
    send_email(user["email"], "VITRINO AI STUDIO — emailni tasdiqlang",
               f"Salom, {user['name']}!\n\nEmailingizni tasdiqlash uchun havola (48 soat amal qiladi):\n{link}\n\n"
               "Agar siz ro'yxatdan o'tmagan bo'lsangiz, bu xatni e'tiborsiz qoldiring.")


def _stats(user_id: str) -> dict[str, Any]:
    pc = db.q1("SELECT COUNT(*) c FROM projects WHERE user_id = ?", (user_id,))["c"]
    ac = db.q1("SELECT COUNT(*) c, COALESCE(SUM(size_bytes),0) s FROM media_assets WHERE user_id = ?", (user_id,))
    return {"project_count": pc, "asset_count": ac["c"], "storage_bytes": ac["s"]}


def me_payload(user: dict[str, Any], csrf: str | None) -> dict[str, Any]:
    quota = user.get("storage_quota_mb") or effective_limits()["user_quota_mb"]
    return {
        "user": user_public(user),
        "csrf_token": csrf,
        "stats": {**_stats(user["id"]), "quota_mb": quota},
        "limits": {k: v for k, v in effective_limits().items() if k != "registration_open"},
    }


@router.get("/config")
def public_config() -> dict[str, Any]:
    lim = effective_limits()
    return {
        "registration_open": lim["registration_open"],
        "require_email_verification": lim["require_email_verification"],
        "smtp_configured": settings().smtp_configured,
        "maintenance_mode": lim["maintenance_mode"],
    }


@router.post("/register")
def register(body: RegisterIn, request: Request, response: Response) -> dict[str, Any]:
    rate_limit(request, "register", 6, 600)
    lim = effective_limits()
    if not lim["registration_open"]:
        raise HTTPException(403, "Hozircha ro'yxatdan o'tish yopiq.")
    name = body.name.strip()
    email = body.email.strip().lower()
    if not name:
        raise HTTPException(422, "Ismni kiriting.")
    if not EMAIL_RE.match(email):
        raise HTTPException(422, "Email manzil noto'g'ri.")
    problem = check_password_policy(body.password)
    if problem:
        raise HTTPException(422, problem)
    if db.q1("SELECT 1 FROM users WHERE email = ?", (email,)):
        raise HTTPException(409, "Bu email bilan hisob allaqachon mavjud.")
    uid = db.new_id()
    verified = 0 if lim["require_email_verification"] else 1
    db.x(
        "INSERT INTO users(id, email, name, password_hash, role, status, email_verified, created_at) "
        "VALUES (?,?,?,?, 'user', 'active', ?, ?)",
        (uid, email, name, hash_password(body.password), verified, db.now_iso()),
    )
    user = dict(db.q1("SELECT * FROM users WHERE id = ?", (uid,)))
    if not verified:
        _send_verification(user)
        return {"ok": True, "needs_verification": True,
                "message": "Ro'yxatdan o'tdingiz. Emailingizga tasdiqlash havolasi yuborildi."}
    csrf = create_session(response, request, uid)
    return {"ok": True, "needs_verification": False, **me_payload(user, csrf)}


@router.post("/verify")
def verify_email(body: TokenIn, request: Request) -> dict[str, Any]:
    rate_limit(request, "verify", 20, 600)
    row = db.q1("SELECT * FROM email_tokens WHERE id = ? AND purpose = 'verify'", (token_hash(body.token),))
    if row is None or row["used_at"] or row["expires_at"] < db.now_iso():
        raise HTTPException(400, "Havola yaroqsiz yoki muddati o'tgan.")
    with db.tx():
        db.x("UPDATE users SET email_verified = 1 WHERE id = ?", (row["user_id"],))
        db.x("UPDATE email_tokens SET used_at = ? WHERE id = ?", (db.now_iso(), row["id"]))
    return {"ok": True, "message": "Email tasdiqlandi. Endi tizimga kirishingiz mumkin."}


@router.post("/resend-verification")
def resend_verification(body: EmailIn, request: Request) -> dict[str, Any]:
    rate_limit(request, "resend", 5, 600)
    user = db.q1("SELECT * FROM users WHERE email = ?", (body.email.strip().lower(),))
    if user is not None and not user["email_verified"] and user["status"] == "active":
        _send_verification(dict(user))
    return {"ok": True, "message": "Agar hisob mavjud va tasdiqlanmagan bo'lsa, xat yuborildi."}


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response) -> dict[str, Any]:
    rate_limit(request, "login", 15, 60)
    email = body.email.strip().lower()
    user = db.q1("SELECT * FROM users WHERE email = ?", (email,))
    if user is None:
        burn_password_time(body.password)
        security_event("login_failed", request, email=email, details={"reason": "no_user"})
        raise HTTPException(401, "Email yoki parol noto'g'ri.")
    user = dict(user)
    now = db.now_iso()
    if user["locked_until"] and user["locked_until"] > now:
        security_event("login_blocked_locked", request, user["id"], email)
        raise HTTPException(429, f"Ko'p noto'g'ri urinish. Hisob {LOCK_MINUTES} daqiqaga vaqtincha qulflandi.")
    if not verify_password(body.password, user["password_hash"]):
        fails = user["failed_logins"] + 1
        locked = future_iso(minutes=LOCK_MINUTES) if fails >= MAX_FAILED else None
        db.x("UPDATE users SET failed_logins = ?, locked_until = ? WHERE id = ?", (0 if locked else fails, locked, user["id"]))
        security_event("account_locked" if locked else "login_failed", request, user["id"], email)
        raise HTTPException(401, "Email yoki parol noto'g'ri.")
    if user["status"] != "active":
        security_event("login_blocked_user", request, user["id"], email)
        raise HTTPException(403, "Hisobingiz bloklangan. Administrator bilan bog'laning.")
    if not user["email_verified"] and effective_limits()["require_email_verification"]:
        raise HTTPException(403, "Email tasdiqlanmagan. Pochtangizdagi havolani oching.", headers={"X-Error-Code": "email_not_verified"})
    csrf = create_session(response, request, user["id"])
    user = dict(db.q1("SELECT * FROM users WHERE id = ?", (user["id"],)))
    return {"ok": True, **me_payload(user, csrf)}


_SSO_USED: dict[str, float] = {}
_SSO_NEXT_OK = ("/ai-studio-admin/", "/admin/")


def _sso_verify(token: str, secret: str) -> dict[str, Any] | None:
    try:
        body, sig = token.split(".", 1)
        want = hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(want, sig):
            return None
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except Exception:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("email"), str) or not isinstance(data.get("jti"), str):
        return None
    exp = data.get("exp")
    now = time.time()
    if not isinstance(exp, (int, float)) or exp < now or exp > now + 120:
        return None
    return data


@router.get("/sso")
def sso(request: Request, t: str = "", next: str = "/ai-studio-admin/index.html") -> Response:
    """Portfolio admin paneldan bir martalik imzolangan token bilan kirish (parol so'ramaydi).
    Faqat AI Studio'da allaqachon mavjud admin/moderator hisobiga kiradi; yangi hisob yaratmaydi."""
    secret = settings().sso_secret
    if not secret:
        raise HTTPException(404, "Bir martalik kirish sozlanmagan.")
    rate_limit(request, "sso", 20, 60)
    data = _sso_verify(t[:2000], secret)
    if data is None:
        security_event("sso_failed", request, details={"reason": "token"})
        raise HTTPException(401, "Kirish havolasi yaroqsiz yoki muddati tugagan.")
    now = time.time()
    for k in [k for k, v in _SSO_USED.items() if v < now]:
        _SSO_USED.pop(k, None)
    if data["jti"] in _SSO_USED:
        security_event("sso_failed", request, details={"reason": "replay"})
        raise HTTPException(401, "Kirish havolasi allaqachon ishlatilgan.")
    _SSO_USED[data["jti"]] = now + 180
    email = data["email"].strip().lower()
    user = db.q1("SELECT * FROM users WHERE email = ?", (email,))
    if user is None or user["status"] != "active" or user["role"] not in ("admin", "moderator"):
        security_event("sso_failed", request, email=email, details={"reason": "no_staff_user"})
        raise HTTPException(403, f"{email} uchun AI Studio'da administrator hisobi yo'q. Avval: python manage.py create-admin")
    dest = next if next.startswith(_SSO_NEXT_OK) and "//" not in next[1:] and "\\" not in next else "/ai-studio-admin/index.html"
    resp = RedirectResponse(dest, status_code=303)
    create_session(resp, request, user["id"])
    security_event("sso_login", request, user["id"], email)
    return resp


@router.post("/logout")
def logout(request: Request, response: Response) -> dict[str, Any]:
    loaded = load_session(request)
    if loaded is not None:
        sess, _ = loaded
        # CSRF: logout ham faqat to'g'ri token bilan
        header = request.headers.get("x-csrf-token", "")
        if header == sess["csrf_token"]:
            db.x("DELETE FROM sessions WHERE id = ?", (sess["id"],))
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/me")
def me(request: Request, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    return me_payload(user, request.state.session["csrf_token"])


@router.post("/forgot")
def forgot(body: EmailIn, request: Request) -> dict[str, Any]:
    rate_limit(request, "forgot", 5, 600)
    user = db.q1("SELECT * FROM users WHERE email = ?", (body.email.strip().lower(),))
    if user is not None and user["status"] == "active":
        token = _issue_email_token(user["id"], "reset", 1)
        link = f"{settings().public_url}/reset?token={token}"
        send_email(user["email"], "VITRINO AI STUDIO — parolni tiklash",
                   f"Parolni tiklash uchun havola (1 soat amal qiladi):\n{link}\n\nAgar siz so'ramagan bo'lsangiz, e'tiborsiz qoldiring.")
    return {"ok": True, "message": "Agar bunday hisob mavjud bo'lsa, tiklash havolasi yuborildi."}


@router.post("/reset")
def reset(body: ResetIn, request: Request) -> dict[str, Any]:
    rate_limit(request, "reset", 10, 600)
    problem = check_password_policy(body.password)
    if problem:
        raise HTTPException(422, problem)
    row = db.q1("SELECT * FROM email_tokens WHERE id = ? AND purpose = 'reset'", (token_hash(body.token),))
    if row is None or row["used_at"] or row["expires_at"] < db.now_iso():
        raise HTTPException(400, "Havola yaroqsiz yoki muddati o'tgan.")
    with db.tx():
        db.x("UPDATE users SET password_hash = ?, failed_logins = 0, locked_until = NULL, email_verified = 1 WHERE id = ?",
             (hash_password(body.password), row["user_id"]))
        db.x("UPDATE email_tokens SET used_at = ? WHERE id = ?", (db.now_iso(), row["id"]))
        db.x("DELETE FROM sessions WHERE user_id = ?", (row["user_id"],))  # barcha sessiyalar bekor
    security_event("password_reset", request, row["user_id"])
    return {"ok": True, "message": "Parol yangilandi. Endi kirishingiz mumkin."}


@router.patch("/profile")
def update_profile(body: ProfileIn, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "Ism bo'sh bo'lishi mumkin emas.")
    db.x("UPDATE users SET name = ? WHERE id = ?", (name, user["id"]))
    return {"ok": True, "name": name}


@router.post("/change-password")
def change_password(body: PasswordChangeIn, request: Request, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    rate_limit(request, "chpw", 10, 600, user["id"])
    if not verify_password(body.current_password, user["password_hash"]):
        raise HTTPException(403, "Joriy parol noto'g'ri.")
    problem = check_password_policy(body.new_password)
    if problem:
        raise HTTPException(422, problem)
    with db.tx():
        db.x("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(body.new_password), user["id"]))
        db.x("DELETE FROM sessions WHERE user_id = ? AND id != ?", (user["id"], request.state.session["id"]))
    return {"ok": True, "message": "Parol o'zgartirildi. Boshqa qurilmalardagi sessiyalar yopildi."}


@router.delete("/account")
def delete_account(body: DeleteAccountIn, request: Request, response: Response,
                   user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    if not verify_password(body.password, user["password_hash"]):
        raise HTTPException(403, "Parol noto'g'ri.")
    if user["role"] == "admin":
        admins = db.q1("SELECT COUNT(*) c FROM users WHERE role = 'admin' AND status = 'active'")["c"]
        if admins <= 1:
            raise HTTPException(409, "Oxirgi administrator hisobini o'chirib bo'lmaydi.")
    delete_user_data(user["id"])
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


def delete_user_data(user_id: str) -> None:
    """Foydalanuvchi va uning barcha fayllarini o'chiradi (tranzaksiyadan so'ng fayllar)."""
    with db.tx():
        db.x("DELETE FROM timeline_clips WHERE project_id IN (SELECT id FROM projects WHERE user_id = ?)", (user_id,))
        db.x("DELETE FROM users WHERE id = ?", (user_id,))
    storage.remove_tree(storage.user_dir(user_id))


@router.post("/avatar")
async def upload_avatar(request: Request, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    from starlette.concurrency import run_in_threadpool

    from ..services import media

    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > 3 * 1024 * 1024:
            raise HTTPException(413, "Profil rasmi 3 MB dan oshmasligi kerak.")
    if not data:
        raise HTTPException(422, "Fayl bo'sh.")
    ok = await run_in_threadpool(media.make_avatar, bytes(data), storage.avatar_path(user["id"]))
    if not ok:
        raise HTTPException(422, "Rasm yaroqsiz. JPG, PNG yoki WebP yuklang.")
    db.x("UPDATE users SET avatar_path = ? WHERE id = ?", ("avatar.jpg", user["id"]))
    return {"ok": True}


@router.get("/avatar")
def get_avatar(user: dict[str, Any] = Depends(current_user)):
    from fastapi.responses import FileResponse

    p = storage.avatar_path(user["id"])
    if not user.get("avatar_path") or not p.is_file():
        raise HTTPException(404, "Profil rasmi yo'q.")
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=60"})
