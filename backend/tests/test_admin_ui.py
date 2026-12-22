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
