"""Parol hash, tokenlar, rate limiter, yordamchi xavfsizlik funksiyalari."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from collections import defaultdict, deque

_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
ID_RE = re.compile(r"^[0-9a-f]{32}$")


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=_SCRYPT_DKLEN,
        maxmem=64 * 1024 * 1024,
    )
    return "scrypt${}${}${}${}${}".format(
        _SCRYPT_N, _SCRYPT_R, _SCRYPT_P,
        base64.b64encode(salt).decode("ascii"), base64.b64encode(dk).decode("ascii"),
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, dk_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(dk_b64)
        dk = hashlib.scrypt(
            password.encode("utf-8"), salt=salt, n=int(n), r=int(r), p=int(p), dklen=len(expected),
            maxmem=128 * 1024 * 1024,
        )
        return hmac.compare_digest(dk, expected)
    except (ValueError, TypeError):
        return False


# Mavjud bo'lmagan akkaunt uchun ham xuddi shuncha vaqt sarflash (timing orqali email aniqlashga qarshi)
_DUMMY_HASH = hash_password("dummy-password-for-timing")


def burn_password_time(password: str) -> None:
    verify_password(password, _DUMMY_HASH)


def check_password_policy(password: str) -> str | None:
    if len(password) < 10:
        return "Parol kamida 10 belgidan iborat bo'lishi kerak."
    if len(password) > 200:
        return "Parol juda uzun."
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        return "Parolda kamida bitta harf va bitta raqam bo'lishi kerak."
    return None


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def safe_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


class RateLimiter:
    """Xotiradagi sliding-window limiter. Bitta jarayon uchun; ko'p serverda Redis ga o'tkaziladi."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window: float) -> tuple[bool, int]:
        """(ruxsat, qayta urinish uchun soniya)"""
        now = time.monotonic()
        with self._lock:
            dq = self._hits[key]
            while dq and now - dq[0] > window:
                dq.popleft()
            if len(dq) >= limit:
                return False, max(1, int(window - (now - dq[0])) + 1)
            dq.append(now)
            if len(self._hits) > 50000:  # xotira himoyasi
                for k in list(self._hits.keys())[:10000]:
                    if not self._hits[k]:
                        self._hits.pop(k, None)
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()


def clean_filename(name: str, max_len: int = 120) -> str:
    """Faqat ko'rsatish uchun. Server yo'li sifatida HECH QACHON ishlatilmaydi."""
    name = name.replace("\\", "/").split("/")[-1]
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip().strip(".")
    return (name or "fayl")[:max_len]
