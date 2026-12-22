#!/usr/bin/env python3
"""VITRINO AI STUDIO boshqaruv buyruqlari (serverda ishga tushiriladi).

  python manage.py migrate
  python manage.py create-admin            # parol so'raladi (kod ichida hech qachon saqlanmaydi)
  python manage.py reset-password <email>
  python manage.py list-admins
  python manage.py check                   # FFmpeg, resurslar, modellar holati
  python manage.py backup [--media]        # bazaning (va ixtiyoriy media fayllarning) zaxirasi
  python manage.py restore <fayl> [--yes]  # bazani tiklash (server to'xtatilgan bo'lishi kerak)
"""
from __future__ import annotations

import argparse
import getpass
import os
import shutil
import sqlite3
import sys
import tarfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import db  # noqa: E402
from app.config import settings  # noqa: E402
from app.security import EMAIL_RE, check_password_policy, hash_password  # noqa: E402


def _init() -> list[str]:
    s = settings()
    for d in (s.data_dir, s.users_dir, s.backups_dir, s.models_dir, s.tmp_dir):
        d.mkdir(parents=True, exist_ok=True)
    return db.run_migrations()


def cmd_migrate(_: argparse.Namespace) -> int:
    done = _init()
    print("Yangi qo'llanilgan migratsiyalar:", ", ".join(done) if done else "yo'q (baza allaqachon yangilangan)")
    print("Baza:", settings().db_path)
    return 0


def _read_password(prompt_twice: bool = True) -> str:
    env_pw = os.environ.get("VITRINO_ADMIN_PASSWORD")
    if env_pw:
        return env_pw
    pw = getpass.getpass("Parol (kamida 10 belgi, harf va raqam): ")
    if prompt_twice and getpass.getpass("Parolni takrorlang: ") != pw:
        print("Parollar mos kelmadi.", file=sys.stderr)
        sys.exit(1)
    return pw


def cmd_create_admin(a: argparse.Namespace) -> int:
    _init()
    email = (a.email or os.environ.get("VITRINO_ADMIN_EMAIL") or input("Admin email: ")).strip().lower()
    name = (a.name or os.environ.get("VITRINO_ADMIN_NAME") or input("Ism: ")).strip() or "Administrator"
    if not EMAIL_RE.match(email):
        print("Email noto'g'ri.", file=sys.stderr)
        return 1
    if db.q1("SELECT 1 FROM users WHERE email = ?", (email,)):
        print("Bu email bilan foydalanuvchi mavjud. Rolini oshirish uchun: python manage.py promote", email, file=sys.stderr)
        return 1
    pw = _read_password()
    problem = check_password_policy(pw)
    if problem:
        print(problem, file=sys.stderr)
        return 1
    db.x("INSERT INTO users(id,email,name,password_hash,role,status,email_verified,created_at) VALUES (?,?,?,?, 'admin','active',1,?)",
         (db.new_id(), email, name, hash_password(pw), db.now_iso()))
    db.x("INSERT INTO admin_audit_logs(id, admin_email, action, target_type, details, created_at) VALUES (?,?,?,?,?,?)",
         (db.new_id(), "manage.py", "admin.bootstrap", "user", db.jdump({"email": email}), db.now_iso()))
    print(f"Administrator yaratildi: {email}")
    return 0


def cmd_promote(a: argparse.Namespace) -> int:
    _init()
    r = db.q1("SELECT id FROM users WHERE email = ?", (a.email.lower(),))
    if r is None:
        print("Foydalanuvchi topilmadi.", file=sys.stderr)
        return 1
    db.x("UPDATE users SET role='admin', status='active', email_verified=1 WHERE id=?", (r["id"],))
    db.x("INSERT INTO admin_audit_logs(id, admin_email, action, target_type, target_id, details, created_at) VALUES (?,?,?,?,?,?,?)",
         (db.new_id(), "manage.py", "user.promote", "user", r["id"], db.jdump({"email": a.email}), db.now_iso()))
    print("Admin qilindi:", a.email)
    return 0


def cmd_reset_password(a: argparse.Namespace) -> int:
    _init()
    r = db.q1("SELECT id FROM users WHERE email = ?", (a.email.lower(),))
    if r is None:
        print("Foydalanuvchi topilmadi.", file=sys.stderr)
        return 1
    pw = _read_password()
    problem = check_password_policy(pw)
    if problem:
        print(problem, file=sys.stderr)
        return 1
    db.x("UPDATE users SET password_hash=?, failed_logins=0, locked_until=NULL WHERE id=?", (hash_password(pw), r["id"]))
    db.x("DELETE FROM sessions WHERE user_id=?", (r["id"],))
    db.x("INSERT INTO admin_audit_logs(id, admin_email, action, target_type, target_id, details, created_at) VALUES (?,?,?,?,?,?,?)",
         (db.new_id(), "manage.py", "user.reset_password", "user", r["id"], "{}", db.now_iso()))
    print("Parol yangilandi, barcha sessiyalar yopildi.")
    return 0


def cmd_list_admins(_: argparse.Namespace) -> int:
    _init()
    for r in db.q("SELECT email, name, status, last_login_at FROM users WHERE role='admin' ORDER BY created_at"):
        print(f"{r['email']:35} {r['name']:20} {r['status']:8} oxirgi kirish: {r['last_login_at'] or '-'}")
    return 0


def cmd_check(_: argparse.Namespace) -> int:
    _init()
    from app.services import ai_models, ff, resources

    caps = ff.capabilities()
    print("FFmpeg:", "OK " + (caps.get("version") or "") if caps["available"] else "MUAMMO: " + str(caps.get("error")))
    print("  H.265:", "bor" if caps["encoders"].get("libx265") else "yo'q", "| libass (subtitr):", "bor" if caps["filters"].get("ass") else "yo'q")
    snap = resources.snapshot()
    print(f"RAM: {snap['ram_total_gb']} GB, CPU yadrolari: {snap['cpu_count']}, bo'sh disk: {snap['disk_free_gb']} GB")
    print("Yengil rejim:", "YOQILGAN (RAM kam: og'ir modellar va 4K o'chirilgan)" if snap["light_mode"] else "o'chiq")
    for m in ai_models.models_overview():
        print(f"  [{m['status']['state']:14}] {m['name']} — {m['status']['message']}")
    return 0 if caps["available"] else 2


def cmd_backup(a: argparse.Namespace) -> int:
    _init()
    s = settings()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = s.backups_dir / f"vitrino-db-{stamp}.sqlite"
    src = db.conn()
    dst = sqlite3.connect(str(dest))
    src.backup(dst)
    dst.close()
    print("Baza zaxirasi:", dest)
    if a.media:
        tar = s.backups_dir / f"vitrino-media-{stamp}.tar"
        with tarfile.open(tar, "w") as t:
            t.add(s.users_dir, arcname="users")
        print("Media zaxirasi:", tar, f"({tar.stat().st_size / 1e6:.1f} MB)")
    return 0


def cmd_restore(a: argparse.Namespace) -> int:
    s = settings()
    src = Path(a.file).expanduser().resolve()
    if not src.is_file():
        print("Fayl topilmadi.", file=sys.stderr)
        return 1
    c = sqlite3.connect(str(src))
    try:
        ok = c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        has_users = c.execute("SELECT name FROM sqlite_master WHERE name='users'").fetchone() is not None
    except sqlite3.Error:
        ok = has_users = False
    finally:
        c.close()
    if not (ok and has_users):
        print("Zaxira fayli yaroqsiz (SQLite integrity_check yoki sxema xato).", file=sys.stderr)
        return 1
    if not a.yes:
        print(f"DIQQAT: joriy baza ({s.db_path}) shu fayl bilan ALMASHTIRILADI. Server to'xtatilgan bo'lishi kerak.")
        if input("Davom etamizmi? (ha/yo'q): ").strip().lower() not in ("ha", "yes", "y"):
            print("Bekor qilindi.")
            return 1
    s.db_path.parent.mkdir(parents=True, exist_ok=True)
    if s.db_path.exists():
        keep = s.backups_dir / f"pre-restore-{time.strftime('%Y%m%d-%H%M%S')}.sqlite"
        s.backups_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(s.db_path, keep)
        print("Joriy baza saqlandi:", keep)
    for ext in ("-wal", "-shm"):
        Path(str(s.db_path) + ext).unlink(missing_ok=True)
    shutil.copy2(src, s.db_path)
    db.close_thread_conn()
    db.run_migrations()
    print("Baza tiklandi. Serverni qayta ishga tushiring. Media fayllar (data/users) alohida tiklanadi — README'ga qarang.")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate").set_defaults(fn=cmd_migrate)
    ca = sub.add_parser("create-admin")
    ca.add_argument("--email")
    ca.add_argument("--name")
    ca.set_defaults(fn=cmd_create_admin)
    pr = sub.add_parser("promote")
    pr.add_argument("email")
    pr.set_defaults(fn=cmd_promote)
    rp = sub.add_parser("reset-password")
    rp.add_argument("email")
    rp.set_defaults(fn=cmd_reset_password)
    sub.add_parser("list-admins").set_defaults(fn=cmd_list_admins)
    sub.add_parser("check").set_defaults(fn=cmd_check)
    bk = sub.add_parser("backup")
    bk.add_argument("--media", action="store_true")
    bk.set_defaults(fn=cmd_backup)
    rs = sub.add_parser("restore")
    rs.add_argument("file")
    rs.add_argument("--yes", action="store_true")
    rs.set_defaults(fn=cmd_restore)
    args = p.parse_args()
    return int(args.fn(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
