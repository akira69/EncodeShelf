"""Authenticated same-origin owner API."""
from contextlib import asynccontextmanager
import hashlib
import secrets
import time

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, SecretStr
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from .config import OpeningPage, Settings
from .store import Store


class Login(BaseModel):
    password: SecretStr


class Preferences(BaseModel):
    opening_page: OpeningPage


SESSION_COOKIE = "encodeshelf_session"
SESSION_SECONDS = 12 * 3600


def session_digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def create_app(settings: Settings, *, run_worker=False) -> FastAPI:
    store = Store(settings.database)

    @asynccontextmanager
    async def lifespan(app):
        import threading
        from .worker import run
        with store.worker_lock():
            stop = threading.Event()
            worker = threading.Thread(target=run, args=(settings,store,stop), daemon=True)
            if run_worker:
                worker.start()
            try:
                yield
            finally:
                stop.set()
                if run_worker:
                    await run_in_threadpool(worker.join)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.store = store

    def valid_cookie(token: str) -> bool:
        with store.transaction() as db:
            return db.execute("SELECT 1 FROM sessions WHERE digest=? AND expires_at>?",
                              (session_digest(token), int(time.time()))).fetchone() is not None

    @app.middleware("http")
    async def protect_owner_api(request: Request, call_next):
        if request.url.path.startswith("/api/"):
            signing_in = request.url.path == "/api/session" and request.method == "POST"
            if not signing_in:
                token = request.cookies.get(SESSION_COOKIE)
                if not token or not await run_in_threadpool(valid_cookie, token):
                    return JSONResponse({"detail": "Sign in required"}, status_code=401)
            if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("origin") != settings.origin:
                return JSONResponse({"detail": "Expected the configured Origin"}, status_code=403)
            response = await call_next(request)
            response.headers["Cache-Control"] = "private, no-store"
            return response
        return await call_next(request)

    @app.post("/api/session", status_code=204)
    def sign_in(login: Login, request: Request, response: Response):
        if not secrets.compare_digest(login.password.get_secret_value().encode(), settings.password.encode()):
            raise HTTPException(401, "Invalid owner credential")
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with store.transaction() as db:
            db.execute("DELETE FROM sessions WHERE expires_at<=? OR digest=?",
                       (now, session_digest(request.cookies.get(SESSION_COOKIE, ""))))
            db.execute("INSERT INTO sessions(digest,expires_at) VALUES(?,?)",
                       (session_digest(token), now + SESSION_SECONDS))
        response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                            secure=settings.origin.startswith("https://"), samesite="strict", path="/")

    @app.delete("/api/session", status_code=204)
    def sign_out(request: Request, response: Response):
        with store.transaction() as db:
            db.execute("DELETE FROM sessions WHERE digest=?", (session_digest(request.cookies[SESSION_COOKIE]),))
        response.delete_cookie(SESSION_COOKIE, httponly=True, samesite="strict", secure=settings.origin.startswith("https://"))

    @app.get("/api/settings")
    def public_settings():
        with store.transaction() as db:
            page = db.execute("SELECT value FROM preferences WHERE key='opening_page'").fetchone()
        return {"opening_page": page[0] if page else "auto",
                "services": {name: "configured" if name in settings.services else "disabled"
                             for name in ("jellyfin", "plex", "tdarr", "seerr")}}

    @app.patch("/api/preferences")
    def save_preferences(preferences: Preferences):
        with store.transaction() as db:
            db.execute("INSERT INTO preferences(key,value) VALUES('opening_page',?) "
                       "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (preferences.opening_page,))
        return preferences

    from . import catalog, previews, storage, queue, replacement, integrations
    app.include_router(integrations.router)
    app.include_router(queue.router)
    app.include_router(replacement.router)

    app.include_router(catalog.router)
    app.include_router(storage.router)
    app.include_router(previews.router)
    from pathlib import Path
    from fastapi.staticfiles import StaticFiles
    client = Path(__file__).resolve().parent.parent / "web" / "dist"
    if client.is_dir():
        app.mount("/", StaticFiles(directory=str(client), html=True), name="client")
    return app
