from conftest import create_admin


def test_register_login_logout_me(make_api):
    a = make_api()
    r = a.register("u1@example.com")
    assert r.status_code == 200 and r.json()["user"]["role"] == "user"
    assert a.get("/api/auth/me").json()["user"]["email"] == "u1@example.com"
    assert a.post("/api/auth/logout").status_code == 200
    assert a.get("/api/auth/me").status_code == 401
    b = make_api()
    assert b.login("u1@example.com").status_code == 200
    assert b.login("u1@example.com", "xato-parol1").status_code == 401


def test_weak_password_and_duplicate(make_api):
    a = make_api()
    assert a.register("x@example.com", "short1").status_code == 422
    assert a.register("x@example.com", "onlyletterslong").status_code == 422
    assert a.register("x@example.com").status_code == 200
    assert make_api().register("X@example.com").status_code == 409


def test_password_is_hashed(make_api):
    from app import db
    a = make_api(); a.register("h@example.com")
    h = db.q1("SELECT password_hash FROM users WHERE email='h@example.com'")["password_hash"]
    assert h.startswith("scrypt$") and "Parol12345x" not in h


def test_protected_endpoints_require_login(client):
    for url in ("/api/projects", "/api/media", "/api/dashboard", "/api/admin/overview", "/api/director/styles", "/api/trends"):
        assert client.get(url).status_code == 401, url


def test_csrf_enforced(make_api):
    a = make_api(); a.register("c@example.com")
    r = a.c.post("/api/projects", json={"name": "P"})  # CSRF sarlavhasiz
    assert r.status_code == 403
    assert a.post("/api/projects", json={"name": "P"}).status_code == 200
    r = a.c.post("/api/projects", json={"name": "P"}, headers={"X-CSRF-Token": a.csrf, "Origin": "http://evil.example"})
    assert r.status_code == 403


def test_user_cannot_register_as_admin_or_reach_admin(make_api):
    a = make_api()
    r = a.c.post("/api/auth/register", json={"name": "Hack", "email": "h2@example.com", "password": "Parol12345x", "role": "admin"})
    assert r.json()["user"]["role"] == "user"
    a.csrf = r.json()["csrf_token"]
    for url in ("/api/admin/overview", "/api/admin/users", "/api/admin/settings", "/api/admin/models", "/api/admin/backups"):
        assert a.get(url).status_code == 403, url
    assert a.patch("/api/admin/settings", {"values": {"registration_open": False}}).status_code == 403


def test_account_lockout(make_api):
    a = make_api(); a.register("l@example.com")
    b = make_api()
    for _ in range(5):
        assert b.login("l@example.com", "wrongpass123").status_code == 401
    assert b.login("l@example.com").status_code == 429


def test_forgot_and_reset_password(make_api, capsys):
    from app import db
    a = make_api(); a.register("r@example.com")
    b = make_api()
    r = b.post("/api/auth/forgot", {"email": "r@example.com"})
    assert r.status_code == 200
    out = capsys.readouterr().out
    token = out.split("/reset?token=")[1].split()[0]
    assert b.post("/api/auth/reset", {"token": "bad", "password": "NewPass12345"}).status_code == 400
    assert b.post("/api/auth/reset", {"token": token, "password": "NewPass12345"}).status_code == 200
    assert b.post("/api/auth/reset", {"token": token, "password": "NewPass12345"}).status_code == 400  # bir martalik
    assert make_api().login("r@example.com", "NewPass12345").status_code == 200
    assert a.get("/api/auth/me").status_code == 401  # eski sessiyalar bekor


def test_email_verification_flow(make_api, capsys):
    from app.routers import auth
    from app.core import set_setting
    set_setting("require_email_verification", True, "t")
    a = make_api()
    r = a.register("v@example.com")
    assert r.json()["needs_verification"] is True
    assert make_api().login("v@example.com").status_code == 403
    token = capsys.readouterr().out.split("/verify?token=")[1].split()[0]
    assert a.post("/api/auth/verify", {"token": token}).status_code == 200
    assert make_api().login("v@example.com").status_code == 200


def test_admin_user_management_and_audit(make_api):
    from app import db
    create_admin()
    u = make_api(); u.register("victim@example.com")
    uid = db.q1("SELECT id FROM users WHERE email='victim@example.com'")["id"]
    adm = make_api(); assert adm.login("admin@example.com", "AdminPass123x").status_code == 200
    assert adm.get("/api/admin/overview").status_code == 200
    assert any(x["email"] == "victim@example.com" for x in adm.get("/api/admin/users").json()["users"])
    assert adm.patch(f"/api/admin/users/{uid}", {"status": "blocked"}).status_code == 200
    assert u.get("/api/auth/me").status_code == 401           # sessiyasi bekor qilindi
    assert make_api().login("victim@example.com").status_code == 403
    assert adm.patch(f"/api/admin/users/{uid}", {"status": "active"}).status_code == 200
    assert make_api().login("victim@example.com").status_code == 200
    logs = adm.get("/api/admin/audit").json()["logs"]
    assert any(l["action"] == "user.update" for l in logs)
    assert adm.delete(f"/api/admin/users/{uid}").status_code == 200
    assert make_api().login("victim@example.com").status_code == 401


def test_last_admin_protected(make_api):
    from app import db
    create_admin()
    adm = make_api(); adm.login("admin@example.com", "AdminPass123x")
    aid = db.q1("SELECT id FROM users WHERE role='admin'")["id"]
    assert adm.patch(f"/api/admin/users/{aid}", {"role": "user"}).status_code == 409
    assert adm.patch(f"/api/admin/users/{aid}", {"status": "blocked"}).status_code == 409
    assert adm.delete(f"/api/admin/users/{aid}").status_code == 409


def test_moderator_is_read_only(make_api):
    from app import db
    create_admin()
    m = make_api(); m.register("mod@example.com")
    adm = make_api(); adm.login("admin@example.com", "AdminPass123x")
    mid = db.q1("SELECT id FROM users WHERE email='mod@example.com'")["id"]
    adm.patch(f"/api/admin/users/{mid}", {"role": "moderator"})
    m2 = make_api(); m2.login("mod@example.com")
    assert m2.get("/api/admin/users").status_code == 200
    assert m2.patch("/api/admin/settings", {"values": {"allow_4k": False}}).status_code == 403
    assert m2.patch(f"/api/admin/users/{mid}", {"role": "admin"}).status_code == 403


def test_admin_settings_registration_closed_and_maintenance(make_api):
    create_admin()
    adm = make_api(); adm.login("admin@example.com", "AdminPass123x")
    assert adm.patch("/api/admin/settings", {"values": {"registration_open": False}}).status_code == 200
    assert make_api().register("late@example.com").status_code == 403
    assert adm.patch("/api/admin/settings", {"values": {"nonsense": 1}}).status_code == 422
    assert adm.patch("/api/admin/settings", {"values": {"max_project_minutes": 99}}).status_code == 422


def test_admin_models_toggle(make_api):
    create_admin()
    adm = make_api(); adm.login("admin@example.com", "AdminPass123x")
    ms = {m["id"]: m for m in adm.get("/api/admin/models").json()["models"]}
    assert ms["whisper"]["status"]["state"] in ("not_installed", "not_downloaded", "ready", "too_heavy")
    assert ms["vision-language"]["status"]["state"] == "not_implemented"
    assert adm.patch("/api/admin/models/algorithmic-core", {"enabled": False}).status_code == 409
    assert adm.patch("/api/admin/models/vision-language", {"enabled": True}).status_code == 409
    assert adm.patch("/api/admin/models/ollama-llm", {"config": {"url": "http://evil.example"}}).status_code == 422
    assert adm.patch("/api/admin/models/whisper", {"enabled": True, "config": {"model_size": "tiny"}}).status_code == 200
    w = {m["id"]: m for m in adm.get("/api/admin/models").json()["models"]}["whisper"]
    assert w["enabled"] and not w["usable"]  # yoqilgan, lekin o'rnatilmagan — "ishlaydi" deb ko'rsatilmaydi


def test_backup_create_list_download_and_traversal(make_api):
    create_admin()
    adm = make_api(); adm.login("admin@example.com", "AdminPass123x")
    r = adm.post("/api/admin/backups")
    assert r.status_code == 200
    name = r.json()["name"]
    assert any(b["name"] == name for b in adm.get("/api/admin/backups").json()["backups"])
    assert adm.get(f"/api/admin/backups/{name}/download").status_code == 200
    assert adm.get("/api/admin/backups/..%2F..%2Fetc%2Fpasswd/download").status_code == 404


def test_admin_announcement_visible_to_users(make_api):
    create_admin()
    adm = make_api(); adm.login("admin@example.com", "AdminPass123x")
    adm.post("/api/admin/notifications", {"title": "Yangilik", "body": "Salom"})
    u = make_api(); u.register("n@example.com")
    ns = u.get("/api/notifications").json()["notifications"]
    assert ns and ns[0]["title"] == "Yangilik" and not ns[0]["read"]
    u.post(f"/api/notifications/{ns[0]['id']}/read")
    assert u.get("/api/notifications").json()["notifications"][0]["read"]


def test_security_events_recorded(make_api):
    create_admin()
    make_api().login("nobody@example.com", "whatever12345")
    adm = make_api(); adm.login("admin@example.com", "AdminPass123x")
    kinds = [e["kind"] for e in adm.get("/api/admin/security").json()["events"]]
    assert "login_failed" in kinds


def test_security_headers_and_no_docs(client):
    r = client.get("/api/health")
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
    assert client.get("/docs").status_code == 404 and client.get("/openapi.json").status_code == 404
