def test_admin_ui_served_with_csp(client):
    r = client.get("/admin/")
    assert r.status_code == 200
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "frame-ancestors 'self'" in csp
    assert r.headers.get("x-frame-options") == "DENY"
    assert client.get("/admin/admin.js").status_code == 200
    assert client.get("/admin/../app/main.py").status_code in (404, 400)


def test_root_redirects_to_admin(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code in (301, 302, 307, 308) and r.headers["location"].endswith("/admin/")


def test_embed_origins_drop_xframe(env, monkeypatch):
    monkeypatch.setenv("VITRINO_ADMIN_EMBED_ORIGINS", "https://site.example")
    from app.config import settings
    settings.cache_clear()
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app, base_url="http://localhost") as c:
        r = c.get("/admin/")
        assert r.status_code == 200
        assert "x-frame-options" not in r.headers
        assert "frame-ancestors 'self' https://site.example" in r.headers["content-security-policy"]
    settings.cache_clear()


def _sso_token(secret, email, exp_delta=60, jti="j1"):
    import base64, hashlib, hmac, json, time
    body = base64.urlsafe_b64encode(json.dumps({"email": email, "exp": int(time.time()) + exp_delta, "jti": jti}).encode()).decode().rstrip("=")
    return body + "." + hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()


def test_sso_login_flow(env, monkeypatch):
    monkeypatch.setenv("VITRINO_SSO_SECRET", "s3cret-test-secret")
    from app.config import settings
    settings.cache_clear()
    from fastapi.testclient import TestClient
    from app.main import app
    from app import db
    from app.security import hash_password
    with TestClient(app, base_url="http://localhost") as c:
        db.x("INSERT INTO users(id,email,name,password_hash,role,status,email_verified,created_at) VALUES ('a1','boss@example.com','B',?,'admin','active',1,?)", (hash_password("Strong-Pass-123"), db.now_iso()))
        db.x("INSERT INTO users(id,email,name,password_hash,role,status,email_verified,created_at) VALUES ('u1','user@example.com','U',?,'user','active',1,?)", (hash_password("Strong-Pass-123"), db.now_iso()))
        good = _sso_token("s3cret-test-secret", "boss@example.com")
        r = c.get(f"/api/auth/sso?t={good}", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/ai-studio-admin/index.html"
        assert c.get("/api/auth/me").status_code == 200
        # qayta ishlatib bo'lmaydi
        c.cookies.clear()
        assert c.get(f"/api/auth/sso?t={good}", follow_redirects=False).status_code == 401
        # noto'g'ri imzo, eskirgan, oddiy foydalanuvchi, begona hisob
        assert c.get(f"/api/auth/sso?t={good[:-2]}xx", follow_redirects=False).status_code == 401
        assert c.get("/api/auth/sso?t=" + _sso_token("s3cret-test-secret", "boss@example.com", -5, "j2"), follow_redirects=False).status_code == 401
        assert c.get("/api/auth/sso?t=" + _sso_token("s3cret-test-secret", "user@example.com", 60, "j3"), follow_redirects=False).status_code == 403
        assert c.get("/api/auth/sso?t=" + _sso_token("s3cret-test-secret", "nobody@example.com", 60, "j4"), follow_redirects=False).status_code == 403
        assert c.get("/api/auth/sso?t=" + _sso_token("boshqa-kalit", "boss@example.com", 60, "j5"), follow_redirects=False).status_code == 401
        # begona 'next' qiymati asosiy manzilga qaytariladi
        r = c.get("/api/auth/sso?next=https://evil.example&t=" + _sso_token("s3cret-test-secret", "boss@example.com", 60, "j6"), follow_redirects=False)
        assert r.headers["location"] == "/ai-studio-admin/index.html"
    settings.cache_clear()


def test_sso_disabled_without_secret(client):
    assert client.get("/api/auth/sso?t=x", follow_redirects=False).status_code == 404
