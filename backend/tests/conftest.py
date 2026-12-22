import importlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("VITRINO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VITRINO_SECRET_KEY", "test-secret")
    monkeypatch.setenv("VITRINO_WORKER_ENABLED", "false")
    monkeypatch.setenv("VITRINO_FRONTEND_ORIGINS", "http://localhost:3000")
    monkeypatch.delenv("VITRINO_SMTP_HOST", raising=False)
    from app import config, db
    config.reset_settings()
    db.close_thread_conn()
    from app.security import limiter
    limiter.reset()
    from app.main import init_app_state
    init_app_state()
    return tmp_path


@pytest.fixture()
def client(env):
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app, base_url="http://localhost") as c:
        yield c


class Api:
    """Sessiya + CSRF bilan ishlaydigan test mijozi."""
    def __init__(self, client):
        self.c = client
        self.csrf = None

    def _h(self, extra=None):
        h = {"X-CSRF-Token": self.csrf} if self.csrf else {}
        h.update(extra or {})
        return h

    def get(self, url, **kw): return self.c.get(url, headers=self._h(), **kw)
    def post(self, url, json=None, **kw): return self.c.post(url, json=json, headers=self._h(kw.pop("headers", None)), **kw)
    def put(self, url, json=None, **kw): return self.c.put(url, json=json, headers=self._h(), **kw)
    def patch(self, url, json=None, **kw): return self.c.patch(url, json=json, headers=self._h(), **kw)
    def delete(self, url, **kw): return self.c.delete(url, headers=self._h(), **kw)

    def register(self, email, password="Parol12345x", name="Test"):
        r = self.c.post("/api/auth/register", json={"name": name, "email": email, "password": password})
        if r.status_code == 200 and r.json().get("csrf_token"):
            self.csrf = r.json()["csrf_token"]
        return r

    def login(self, email, password="Parol12345x"):
        r = self.c.post("/api/auth/login", json={"email": email, "password": password})
        if r.status_code == 200:
            self.csrf = r.json()["csrf_token"]
        return r


@pytest.fixture()
def make_api(env):
    from fastapi.testclient import TestClient
    from app.main import app
    clients = []

    def factory():
        c = TestClient(app, base_url="http://localhost")
        c.__enter__()
        clients.append(c)
        return Api(c)

    yield factory
    for c in clients:
        c.__exit__(None, None, None)


def create_admin(email="admin@example.com", password="AdminPass123x"):
    from app import db
    from app.security import hash_password
    db.x("INSERT INTO users(id,email,name,password_hash,role,status,email_verified,created_at) VALUES (?,?,?,?, 'admin','active',1,?)",
         (db.new_id(), email, "Admin", hash_password(password), db.now_iso()))
    return email, password


@pytest.fixture(scope="session")
def sample_video(tmp_path_factory):
    """Haqiqiy test video (FFmpeg lavfi): 3 ta aniq sahna + ovoz."""
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg yo'q")
    p = tmp_path_factory.mktemp("media") / "sample.mp4"
    cmd = ["ffmpeg", "-y", "-v", "error",
           "-f", "lavfi", "-i", "color=c=red:s=320x240:r=25:d=2",
           "-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=2",
           "-f", "lavfi", "-i", "color=c=blue:s=320x240:r=25:d=2",
           "-f", "lavfi", "-i", "sine=f=440:r=44100:d=6",
           "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1[v]", "-map", "[v]", "-map", "3:a",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(p)]
    subprocess.run(cmd, check=True)
    return p
