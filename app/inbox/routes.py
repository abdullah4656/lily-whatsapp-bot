"""The AI Inbox web app at /inbox (served by the bot itself; no change to the existing website).

GET  /inbox                    the app (login screen until signed in)
GET  /inbox/static/*           its CSS / JS / icon / manifest (no third-party code, no CDN)
POST /inbox/api/login          {username, password} → session cookie
POST /inbox/api/logout
GET  /inbox/api/me
*    /inbox/api/...            every owner action (app/owner/routes.py), as the logged-in user
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.inbox.auth import COOKIE, SESSION_SECONDS, InboxAuth, session_user
from app.owner.routes import api as owner_api

STATIC = Path(__file__).parent / "static"
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
FILES = {
    "app.js": "text/javascript",
    "app.css": "text/css",
    "icon.svg": "image/svg+xml",
    "manifest.webmanifest": "application/manifest+json",
}

pages = APIRouter(tags=["inbox"])


@pages.get("/inbox", include_in_schema=False)
async def inbox_page() -> FileResponse:
    return FileResponse(STATIC / "index.html", media_type="text/html", headers=SECURITY_HEADERS)


@pages.get("/inbox/static/{name}", include_in_schema=False)
async def inbox_static(name: str) -> FileResponse:
    if name not in FILES:
        raise HTTPException(404)
    return FileResponse(STATIC / name, media_type=FILES[name],
                        headers={**SECURITY_HEADERS, "Cache-Control": "no-cache"})  # fmt: skip


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=60)
    password: str = Field(min_length=1, max_length=200)


def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@pages.post("/inbox/api/login")
async def login(body: LoginBody, request: Request, response: Response) -> dict:
    auth: InboxAuth = request.app.state.inbox_auth
    if not auth.enabled:
        raise HTTPException(503, "the Inbox is not set up yet (INBOX_USERS)")
    wait = auth.locked_for(_ip(request))
    if wait:
        raise HTTPException(429, f"too many attempts; try again in {wait // 60 + 1} minutes")
    user = auth.login(_ip(request), body.username, body.password)
    if user is None:
        raise HTTPException(401, "wrong name or password")
    secure = request.app.state.settings.app_env != "dev"
    response.set_cookie(COOKIE, auth.issue(user), max_age=SESSION_SECONDS, httponly=True,
                        secure=secure, samesite="strict", path="/inbox")  # fmt: skip
    return {"user": user}


@pages.post("/inbox/api/logout")
async def logout(response: Response) -> dict:
    response.delete_cookie(COOKIE, path="/inbox")
    return {"ok": True}


@pages.get("/inbox/api/me")
async def me(user: str = Depends(session_user)) -> dict:
    return {"user": user}


router = APIRouter()
router.include_router(pages)
router.include_router(owner_api, prefix="/inbox/api", dependencies=[Depends(session_user)])
