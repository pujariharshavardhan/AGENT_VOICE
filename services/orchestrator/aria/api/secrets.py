"""v1.4 secure secret entry: POST /v1/secrets/{requestId}  {value} | {cancel: true}  → {ok}

The body is parsed by hand (not a pydantic model) so a validation error can never echo the secret back in a 422
response. The value is never logged, traced, audited or remembered; the audit trail says only
"secret provided for <site>"."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Request

from ..browser.secrets import SecretExpired, SecretForbidden, SecretNotFound, broker
from ..db import User
from ..security import audit
from .deps import current_user

router = APIRouter(prefix="/v1", tags=["v1.4"])
MAX_SECRET_BYTES = 1024


@router.post("/secrets/{request_id}")
async def provide_secret(request_id: str, request: Request, user: User = Depends(current_user)):
    raw = await request.body()
    if len(raw) > MAX_SECRET_BYTES + 200:
        raise HTTPException(413, "secret too long")
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        raise HTTPException(400, "body must be JSON: {value} or {cancel: true}") from None
    finally:
        del raw
    if not isinstance(body, dict):
        raise HTTPException(400, "body must be JSON: {value} or {cancel: true}")
    cancel = body.get("cancel") is True
    value = body.pop("value", None)
    if not cancel and (not isinstance(value, str) or not value or len(value.encode("utf-8")) > MAX_SECRET_BYTES):
        value = None
        raise HTTPException(422, "provide a non-empty string `value` (max 1 KB) or `cancel: true`")
    info = broker.info(request_id) or {}
    site = info.get("site") or "a website"
    try:
        status = await broker.resolve(request_id, user.id, None if cancel else value, cancel=cancel)
    except SecretNotFound:
        raise HTTPException(404, "no such secret request (it may have expired)") from None
    except SecretForbidden:
        raise HTTPException(403, "this secret request belongs to another user") from None
    except SecretExpired:
        raise HTTPException(410, "this secret request has expired") from None
    finally:
        value = None
        body.clear()
    audit.write(actor=user.id, agent="human", tool="secret.provide", args={"site": site},
                decision="allow", rule_id="secure_entry", ok=status == "provided",
                result_summary=f"secret provided for {site}" if status == "provided" else f"secret {status} for {site}")
    return {"ok": True}
