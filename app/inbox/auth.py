"""Inbox login: named users with scrypt-hashed passwords, signed session cookies, lockout.

Users come from INBOX_USERS = "wafaa:<hash>;team:<hash>" (make a hash with
`python -m app.inbox.passwd`). The session cookie is HMAC-signed with INBOX_SECRET (or, if that is
not set, a key derived from BOT_INTERNAL_KEY), HttpOnly, Secure, SameSite=Strict, 12 hours.
Every state-changing request must also carry the X-Requested-With header (CSRF belt and braces).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections import defaultdict
from dataclasses import dataclass

from fastapi import HTTPException, Request

COOKIE = "lily_inbox"
SESSION_SECONDS = 12 * 3600
MAX_FAILURES = 5
LOCKOUT_SECONDS = 15 * 60
_N, _R, _P = 2**14, 8, 1  # scrypt cost


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


def check_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_b64, digest_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt, digest = base64.b64decode(salt_b64), base64.b64decode(digest_b64)
    except (ValueError, TypeError):
        return False
    test = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=len(digest))
    return hmac.compare_digest(test, digest)


def parse_users(raw: str | None) -> dict[str, str]:
    users = {}
    for part in (raw or "").split(";"):
        name, sep, stored = part.strip().partition(":")
        if sep and name.strip() and stored.strip():
            users[name.strip()] = stored.strip()
    return users


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@dataclass
class InboxAuth:
    users: dict[str, str]
    secret: bytes
    clock: callable = time.time

    def __post_init__(self) -> None:
        self._failures: dict[str, list[float]] = defaultdict(list)

    @property
    def enabled(self) -> bool:
        return bool(self.users and self.secret)

    # ---- sessions -------------------------------------------------------------------------
    def issue(self, user: str) -> str:
        body = _b64(json.dumps({"u": user, "exp": int(self.clock()) + SESSION_SECONDS}).encode())
        sig = _b64(hmac.new(self.secret, body.encode(), hashlib.sha256).digest())
        return f"{body}.{sig}"

    def verify(self, token: str | None) -> str | None:
        if not token or "." not in token or not self.enabled:
            return None
        body, sig = token.rsplit(".", 1)
        good = _b64(hmac.new(self.secret, body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, good):
            return None
        try:
            data = json.loads(_unb64(body))
        except ValueError:
            return None
        if data.get("exp", 0) < self.clock() or data.get("u") not in self.users:
            return None  # expired, or the user was removed
        return data["u"]

    # ---- login with lockout ---------------------------------------------------------------
    def locked_for(self, ip: str) -> int:
        now = self.clock()
        recent = [t for t in self._failures[ip] if now - t < LOCKOUT_SECONDS]
        self._failures[ip] = recent
        if len(recent) >= MAX_FAILURES:
            return int(LOCKOUT_SECONDS - (now - recent[0])) + 1
        return 0

    def login(self, ip: str, user: str, password: str) -> str | None:
        stored = self.users.get(user.strip())
        # always hash once, so a wrong user name is not faster than a wrong password
        ok = check_password(password, stored or "scrypt$AAAAAAAAAAAAAAAAAAAAAA==$AAAA")
        if stored and ok:
            self._failures.pop(ip, None)
            return user.strip()
        self._failures[ip].append(self.clock())
        return None


def session_user(request: Request) -> str:
    """Dependency: the logged-in Inbox user, or 401. POSTs also need X-Requested-With."""
    auth: InboxAuth = request.app.state.inbox_auth
    user = auth.verify(request.cookies.get(COOKIE))
    if user is None:
        raise HTTPException(401, "please log in")
    if (
        request.method not in ("GET", "HEAD")
        and request.headers.get("x-requested-with") != "lily-inbox"
    ):
        raise HTTPException(403, "missing request header")
    request.state.actor = user
    return user


def build_auth(settings) -> InboxAuth:
    users = parse_users(settings.inbox_users)
    if settings.inbox_secret:
        secret = settings.inbox_secret.get_secret_value().encode()
    elif settings.bot_internal_key:
        secret = hmac.new(settings.bot_internal_key.get_secret_value().encode(), b"lily-inbox-session",
                          hashlib.sha256).digest()  # fmt: skip
    else:
        secret = b""
    return InboxAuth(users, secret)
