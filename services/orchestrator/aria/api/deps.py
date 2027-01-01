"""Identity for the HTTP surface (§10.3). Production puts the existing OIDC provider in front of the session gateway
and forwards a verified subject; dev mode accepts an `X-ARIA-User` header (default: the pilot user)."""
from __future__ import annotations

from fastapi import Header, HTTPException

from ..config import get_settings
from ..db import User
from ..orchestration.common import load_user

_s = get_settings()


def current_user(x_aria_user: str | None = Header(default=None), x_forwarded_user: str | None = Header(default=None)) -> User:
    if _s.auth_mode == "oidc":
        if not x_forwarded_user:
            raise HTTPException(401, "missing verified identity from the OIDC proxy")
        return load_user(x_forwarded_user)
    return load_user(x_aria_user or _s.default_user)
