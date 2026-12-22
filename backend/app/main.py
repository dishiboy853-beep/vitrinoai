"""VITRINO AI STUDIO — FastAPI ilovasi."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__, db, worker
from .config import settings
from .core import format_exc, log_error
from .routers import admin, auth, director, media, misc, projects, render
from .services import ai_models
from .styles import DEFAULT_TEMPLATES, DEFAULT_TRENDS


def seed() -> None:
    ts = db.now_iso()
    ai_models.seed_models()
    for t in DEFAULT_TEMPLATES:
        if db.q1("SELECT 1 FROM templates WHERE id = ?", (t["id"],)) is None:
            db.x("INSERT INTO templates(id,name,description,style_id,settings,enabled,builtin,created_at,updated_at) VALUES (?,?,?,?,?,1,1,?,?)",
                 (t["id"], t["name"], t["description"], t["style_id"], db.jdump(t["settings"]), ts, ts))
    if db.q1("SELECT COUNT(*) c FROM trends")["c"] == 0:
        for t in DEFAULT_TRENDS:
            db.x("INSERT INTO trends(id,name,category,description,how_it_works,engine_support,source,enabled,created_at,updated_at) VALUES (?,?,?,?,?,?, 'seed',1,?,?)",
                 (db.new_id(), t["name"], t["category"], t["description"], t["how_it_works"], t["engine_support"], ts, ts))


def init_app_state() -> None:
    s = settings()
    for d in (s.data_dir, s.users_dir, s.backups_dir, s.models_dir, s.tmp_dir):
        d.mkdir(parents=True, exist_ok=True)
    db.run_migrations()
    seed()


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(level=getattr(logging, settings().log_level, logging.INFO), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    init_app_state()
    worker.start()
    yield
    worker.stop()


def create_app() -> FastAPI:
    app = FastAPI(title="VITRINO AI STUDIO API", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    s = settings()
    app.add_middleware(CORSMiddleware, allow_origins=list(s.frontend_origins), allow_credentials=True,
                       allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"], allow_headers=["Content-Type", "X-CSRF-Token", "X-Filename"])

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        if request.url.path.startswith("/admin"):
            ancestors = " ".join(["'self'", *settings().admin_embed_origins])
            resp.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                f"connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors {ancestors}")
            if not settings().admin_embed_origins:
                resp.headers["X-Frame-Options"] = "DENY"
            resp.headers["Cache-Control"] = "no-cache"
        if not (request.url.path.startswith("/admin") and settings().admin_embed_origins):
            resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("Cache-Control", "no-store") if request.url.path.startswith("/api/") and "cache-control" not in resp.headers else None
        return resp

    @app.exception_handler(StarletteHTTPException)
    async def http_exc(request: Request, exc: StarletteHTTPException):
        detail = exc.detail
        body = detail if isinstance(detail, dict) else {"message": str(detail)}
        body.setdefault("message", "Xatolik")
        return JSONResponse({"detail": body["message"], **({"info": body} if isinstance(detail, dict) else {})}, status_code=exc.status_code,
                            headers=getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def validation_exc(request: Request, exc: RequestValidationError):
        fields = [{"field": ".".join(str(x) for x in e["loc"][1:]), "message": e["msg"]} for e in exc.errors()[:10]]
        return JSONResponse({"detail": "Kiritilgan ma'lumotlar noto'g'ri.", "info": {"errors": fields}}, status_code=422)

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        uid = getattr(getattr(request.state, "user", None), "get", lambda *_: None)("id") if hasattr(request.state, "user") else None
        log_error("api", f"{request.method} {request.url.path}: {exc.__class__.__name__}: {exc}", format_exc(), uid, request.url.path)
        return JSONResponse({"detail": "Serverda ichki xatolik yuz berdi. Administratorga xabar berildi."}, status_code=500)

    ui_dir = Path(__file__).resolve().parent / "admin_ui"

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/admin/")

    app.mount("/admin", StaticFiles(directory=str(ui_dir), html=True), name="admin_ui")
    for r in (auth.router, media.router, projects.router, director.router, render.router, misc.router, admin.router):
        app.include_router(r)
    return app


app = create_app()
