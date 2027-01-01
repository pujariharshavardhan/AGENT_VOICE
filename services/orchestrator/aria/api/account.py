"""Settings back end: account, preferences, usage, data export, and API-key management for the four model slots.

Key management writes to the server's `.env` (never to the browser or the database), is accepted only from the
machine AYRA runs on, never echoes a key back (only a 4-character hint), and hot-reloads the providers."""
from __future__ import annotations

import re
from collections import Counter
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import preferences
from ..config import SERVICE_ROOT, get_settings
from ..db import (AuditRecord, Memory, Note, Task, ToolCall, Turn, User, Watcher, db, iso, utcnow)
from ..memory.store import memory_to_dict
from ..security import audit
from ..telemetry.tracing import percentile
from .deps import current_user

router = APIRouter(prefix="/v1", tags=["settings"])
ENV_PATH = SERVICE_ROOT / ".env"


# ------------------------------------------------------------------------------------------------ account
class MePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    email: str | None = Field(default=None, max_length=200, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    timezone: str | None = Field(default=None, max_length=64)


def _me(u: User) -> dict[str, Any]:
    return {"id": u.id, "name": u.name, "email": u.email, "timezone": u.timezone, "groups": u.groups}


@router.get("/me")
async def me(user: User = Depends(current_user)):
    return _me(user)


@router.patch("/me")
async def patch_me(body: MePatch, user: User = Depends(current_user)):
    if body.timezone:
        from zoneinfo import ZoneInfo
        try:
            ZoneInfo(body.timezone)
        except Exception:
            raise HTTPException(422, "unknown timezone")
    with db() as s:
        u = s.get(User, user.id)
        if u is None:
            raise HTTPException(404, "user not found")
        for k in ("name", "email", "timezone"):
            v = getattr(body, k)
            if v is not None:
                setattr(u, k, str(v))
        out = _me(u)
    return out


@router.get("/me/preferences")
async def get_prefs(user: User = Depends(current_user)):
    return preferences.get(user.id)


@router.patch("/me/preferences")
async def patch_prefs(body: dict[str, Any], user: User = Depends(current_user)):
    return preferences.update(user.id, body)


@router.get("/me/export")
async def export(user: User = Depends(current_user)):
    """Data portability: everything AYRA holds about the caller (DPDP / GDPR access request)."""
    with db() as s:
        mems = [memory_to_dict(m) for m in s.execute(select(Memory).where(Memory.subject == user.id)).scalars()]
        turns = [{"id": t.id, "at": iso(t.created_at), "you": t.user_text, "aria": t.reply_text, "modality": t.modality}
                 for t in s.execute(select(Turn).where(Turn.user_id == user.id).order_by(Turn.created_at)).scalars()]
        notes = [{"text": n.text, "kind": n.kind, "due": iso(n.due_at), "at": iso(n.created_at)}
                 for n in s.execute(select(Note).where(Note.owner == user.id, Note.deleted.is_(False))).scalars()]
        watchers = [{"description": w.description, "channel": w.channel, "enabled": w.enabled}
                    for w in s.execute(select(Watcher).where(Watcher.subject == user.id)).scalars()]
        tasks = [{"title": t.title, "status": t.status, "at": iso(t.created_at), "result": t.result}
                 for t in s.execute(select(Task).where(Task.user_id == user.id)).scalars()]
        actions = [{"tool": a.tool, "decision": a.decision, "at": iso(a.ts), "summary": a.result_summary}
                   for a in s.execute(select(AuditRecord).where(AuditRecord.actor == user.id)).scalars()]
    return {"exportedAt": iso(utcnow()), "account": _me(user), "preferences": preferences.get(user.id),
            "memories": mems, "conversations": turns, "notesAndReminders": notes, "watchers": watchers,
            "tasks": tasks, "actions": actions}


# ------------------------------------------------------------------------------------------------ usage
@router.get("/usage")
async def usage(days: int = 30, user: User = Depends(current_user)):
    from .. import providers
    since = utcnow() - timedelta(days=max(1, min(days, 365)))
    with db() as s:
        turns = s.execute(select(Turn).where(Turn.user_id == user.id, Turn.created_at >= since)).scalars().all()
        tools = s.execute(select(ToolCall.tool).where(ToolCall.user_id == user.id, ToolCall.created_at >= since)).all()
    per_day: dict[str, dict[str, int]] = {}
    for t in turns:
        d = iso(t.created_at)[:10]
        e = per_day.setdefault(d, {"date": d, "turns": 0, "tokens": 0})
        e["turns"] += 1
        e["tokens"] += (t.tokens_in or 0) + (t.tokens_out or 0)
    lat = [t.first_audio_ms for t in turns if t.first_audio_ms]
    summ = providers.summary()
    return {"days": days, "turns": len(turns), "voiceTurns": sum(1 for t in turns if t.modality == "voice"),
            "textTurns": sum(1 for t in turns if t.modality != "voice"),
            "tokensIn": sum(t.tokens_in or 0 for t in turns), "tokensOut": sum(t.tokens_out or 0 for t in turns),
            "toolCalls": len(tools),
            "topTools": [{"tool": k, "count": v} for k, v in Counter(r[0] for r in tools).most_common(8)],
            "latency": {"p50": percentile(lat, 0.5), "p95": percentile(lat, 0.95)},
            "perDay": sorted(per_day.values(), key=lambda x: x["date"]),
            "providers": {k: v["provider"] for k, v in summ.items()}}


# ------------------------------------------------------------------------------------------------ API keys
SLOT_PROVIDERS = {"llm": {"anthropic", "openai", "openai-compatible", "local"},
                  "stt": {"deepgram", "openai", "browser"},
                  "tts": {"elevenlabs", "openai", "piper"},
                  "image": {"openai", "pollinations"}}
KEY_VARS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "deepgram": "DEEPGRAM_API_KEY",
            "elevenlabs": "ELEVENLABS_API_KEY", "openai-compatible": "ARIA_LLM_API_KEY"}


class KeyIn(BaseModel):
    provider: str
    apiKey: str | None = Field(default=None, max_length=400)
    model: str | None = Field(default=None, max_length=120)
    voice: str | None = Field(default=None, max_length=120)
    baseUrl: str | None = Field(default=None, max_length=300, pattern=r"^https?://")
    preset: str | None = Field(default=None, max_length=40)   # openai-compatible: which server (see cognition.presets)


def _local_only(request: Request) -> None:
    host = request.client.host if request.client else ""
    if host not in {"127.0.0.1", "::1", "localhost", "testclient"}:
        raise HTTPException(403, "API keys can only be changed from the computer AYRA runs on")


_SAFE = re.compile(r"^[\x21-\x7e]*$")   # printable ASCII, no spaces/newlines: nothing can inject extra .env lines


def write_env(updates: dict[str, str]) -> None:
    for k, v in updates.items():
        if not _SAFE.fullmatch(v):
            raise HTTPException(422, f"{k} contains characters that aren't allowed")
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
    done: set[str] = set()
    out = []
    for line in lines:
        m = re.match(r"^\s*#?\s*([A-Z0-9_]+)\s*=", line)
        if m and m.group(1) in updates and m.group(1) not in done:
            out.append(f"{m.group(1)}={updates[m.group(1)]}")
            done.add(m.group(1))
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in updates.items() if k not in done]
    ENV_PATH.write_text("\n".join(out) + "\n", encoding="utf-8")


def reload_providers() -> None:
    get_settings.cache_clear()
    from ..orchestration import turn
    turn.portfolio.__init__(get_settings())


def _resolve_llm_choice(body: KeyIn) -> tuple[str, str]:
    """Map what the UI sent onto (provider, preset). Old Settings builds send a server name ('ollama', 'vllm') as the
    provider; those are presets of the OpenAI-compatible provider."""
    from ..cognition import presets
    p = (body.provider or "").strip().lower()
    if p in SLOT_PROVIDERS["llm"]:
        preset = (body.preset or "").strip().lower()
        if p == "openai-compatible" and preset and presets.get(preset) is None:
            raise HTTPException(422, f"unknown preset {preset!r}")
        return p, preset if p == "openai-compatible" else ""
    alias = presets.LEGACY_PROVIDER_ALIASES.get(p) or (p if presets.get(p) else None)
    if alias:
        return "openai-compatible", alias
    raise HTTPException(422, "unknown provider for llm")


@router.get("/providers/presets")
async def provider_presets():
    """Everything the provider picker needs, so the UI never hard-codes a list that drifts from the back end."""
    from ..cognition import presets
    return {"presets": presets.public_list(),
            "slots": {k: sorted(v) for k, v in SLOT_PROVIDERS.items()},
            "aliases": dict(presets.LEGACY_PROVIDER_ALIASES)}


@router.put("/providers/{slot}")
async def set_provider(slot: str, body: KeyIn, request: Request, user: User = Depends(current_user)):
    _local_only(request)
    if slot not in SLOT_PROVIDERS:
        raise HTTPException(422, f"unknown provider for {slot}")
    if slot == "llm":
        p, preset_id = _resolve_llm_choice(body)
    else:
        p, preset_id = body.provider, ""
        if p not in SLOT_PROVIDERS[slot]:
            raise HTTPException(422, f"unknown provider for {slot}")
    up: dict[str, str] = {}
    if body.apiKey:
        if p not in KEY_VARS:
            raise HTTPException(422, f"{p} doesn't use an API key")
        up[KEY_VARS[p]] = body.apiKey.strip()
    if slot == "llm":
        from ..cognition import presets
        up["ARIA_LLM_PROVIDER"] = {"anthropic": "anthropic", "openai": "openai", "openai-compatible": "openai",
                                   "local": "local"}[p]
        up["ARIA_LLM_PRESET"] = preset_id
        if p == "openai-compatible":
            preset = presets.get(preset_id)
            base = presets.normalise_base_url(body.baseUrl) or (preset or {}).get("base_url", "")
            if not base and not preset_id:
                base = ""          # legacy: no preset and no URL -> keep whatever base URL is configured
            elif not base:
                raise HTTPException(422, "this preset needs a base URL")
            if base:
                up["ARIA_LLM_BASE_URL"] = base
                # The saved ARIA_LLM_API_KEY belongs to the endpoint it was entered for: switching to another host
                # without typing a new key must not ship the old one there on the next turn.
                from .. import providers
                cur = providers.llm(get_settings())
                cur_base = presets.normalise_base_url(cur.get("base_url")) \
                    if cur.get("provider") == "openai-compatible" else ""
                if not body.apiKey and cur_base != base:
                    up["ARIA_LLM_API_KEY"] = "not-needed"
        if p == "openai":
            up["ARIA_LLM_BASE_URL"] = "http://127.0.0.1:8001/v1"   # sentinel -> use OPENAI_BASE_URL
            if body.apiKey:
                up["ARIA_LLM_API_KEY"] = "not-needed"
        if body.model is not None:
            up["ARIA_LLM_MODEL"] = body.model.strip()
    else:
        up[f"ARIA_{slot.upper()}_PROVIDER"] = p
        if body.model is not None:
            up[f"ARIA_{slot.upper()}_MODEL"] = body.model.strip()
        if slot == "tts" and body.voice is not None:
            up["ARIA_TTS_VOICE"] = body.voice.strip()
    write_env(up)
    reload_providers()
    audit.write(actor=user.id, agent="human", tool="settings.providers", decision="allow", rule_id="local_admin",
                args={"slot": slot, "provider": p, "preset": preset_id or None, "keyChanged": bool(body.apiKey),
                      "model": body.model}, ok=True)
    from .. import providers
    return providers.summary()[slot]


class ProbeIn(BaseModel):
    provider: str = Field(max_length=40)
    preset: str | None = Field(default=None, max_length=40)
    baseUrl: str | None = Field(default=None, max_length=300, pattern=r"^https?://")
    apiKey: str | None = Field(default=None, max_length=400)
    model: str | None = Field(default=None, max_length=120)
    capabilities: bool = True


def _stored_llm_key(provider: str, preset_id: str, base: str) -> str:
    """Reuse the saved key only for the endpoint it was saved for, so testing a new URL can't leak it elsewhere."""
    from .. import providers
    from ..cognition import presets
    s = get_settings()
    if provider == "anthropic":
        return s.anthropic_api_key
    if preset_id == "openai" or provider == "openai":
        openai_bases = {presets.normalise_base_url(s.openai_base_url),
                        presets.normalise_base_url((presets.get("openai") or {}).get("base_url"))}
        if base not in openai_bases:          # a typed URL must never receive the saved OpenAI key
            return ""
        return s.openai_api_key or (s.llm_api_key if s.llm_api_key != "not-needed" else "")
    cur = providers.llm(s)
    if cur.get("provider") == "openai-compatible" and presets.normalise_base_url(cur.get("base_url")) == base:
        k = cur.get("key") or ""
        return "" if k == "not-needed" else k
    return ""


@router.post("/providers/llm/test")
async def test_llm_provider(body: ProbeIn, request: Request, user: User = Depends(current_user)):
    """Test connection: reachability, model list, and vision / tool support. Never echoes the key."""
    _local_only(request)
    from ..cognition import presets, probe
    if body.provider.strip().lower() == "local":
        return probe.result(True, "The built-in local engine is always available.", latency_ms=0,
                            models=["aria-local"], vision=False, tools=True)
    p, preset_id = _resolve_llm_choice(KeyIn(provider=body.provider, preset=body.preset))
    key = (body.apiKey or "").strip()
    if p == "anthropic":
        key = key or _stored_llm_key(p, "", "")
        out = await probe.probe_anthropic(key, body.model)
    else:
        if p == "openai":
            preset_id = "openai"
        preset = presets.get(preset_id)
        base = presets.normalise_base_url(body.baseUrl) or (preset or {}).get("base_url", "")
        if p == "openai" and not body.baseUrl:
            base = presets.normalise_base_url(get_settings().openai_base_url)
        if not base:
            from .. import providers
            base = presets.normalise_base_url(providers.llm(get_settings()).get("base_url", ""))
        key = key or _stored_llm_key(p, preset_id, base)
        out = await probe.probe_openai_compatible(base, key, body.model, capabilities=body.capabilities,
                                                  preferred=(preset or {}).get("default_model_hint") or None)
    out["message"] = probe.scrub(out.get("message", ""), key)
    audit.write(actor=user.id, agent="human", tool="settings.providers.test", decision="allow",
                rule_id="local_admin", ok=bool(out.get("ok")),
                args={"provider": p, "preset": preset_id or None, "model": body.model,
                      "keySupplied": bool(body.apiKey)},
                result_summary=out.get("message", ""))
    return out
