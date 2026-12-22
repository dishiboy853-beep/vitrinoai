"""Email yuborish. SMTP sozlanmagan bo'lsa xat yuborilmaydi — havola faqat SERVER KONSOLIGA chiqariladi
(ma'lumotlar bazasiga yoki admin panelga yozilmaydi: bu admin uchun hisobni egallash yo'li bo'lib qolmasligi uchun)."""
from __future__ import annotations

import logging
import smtplib
import threading
from email.message import EmailMessage

from .config import settings

log = logging.getLogger("vitrino.mail")


def send_email(to: str, subject: str, body: str) -> bool:
    s = settings()
    if not s.smtp_configured:
        log.warning("SMTP sozlanmagan. [XAT YUBORILMADI] kimga=%s mavzu=%s\n%s", to, subject, body)
        print(f"\n===== [DEV EMAIL — SMTP sozlanmagan] =====\nKimga: {to}\nMavzu: {subject}\n\n{body}\n==========================================\n", flush=True)
        return False

    def _send() -> None:
        try:
            msg = EmailMessage()
            msg["From"] = s.smtp_from
            msg["To"] = to
            msg["Subject"] = subject
            msg.set_content(body)
            with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20) as smtp:
                if s.smtp_starttls:
                    smtp.starttls()
                if s.smtp_user:
                    smtp.login(s.smtp_user, s.smtp_password)
                smtp.send_message(msg)
        except Exception:
            log.exception("Email yuborilmadi: %s", to)

    threading.Thread(target=_send, daemon=True).start()
    return True
