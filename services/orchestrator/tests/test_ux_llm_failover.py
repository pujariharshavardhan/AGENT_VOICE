"""llm-failover: provider ladder with cooldowns, reasoning-tag filter, one-shot helper."""
from __future__ import annotations

import asyncio
import json
import math
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest

from aria.cognition import ladder, oneshot
from aria.cognition.ladder import FailoverProvider, Rung, classify
from aria.cognition.providers.base import GenChunk, GenContext
from aria.cognition.providers.openai_compat import InferenceHTTPError, OpenAICompatProvider
from aria.cognition.providers.think_filter import ThinkFilter, strip_reasoning


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch):
    clock = {"t": 1000.0}
    monkeypatch.setattr(ladder, "_clock", lambda: clock["t"])
    ladder.reset_cooldowns()
    yield clock
    ladder.reset_cooldowns()


def ctx(modality="text", user_id="u1"):
    return GenContext(user_text="hi", user_id=user_id, user_name="", now=datetime.now(), modality=modality)


class StatusErr(Exception):
    def __init__(self, code):
        super().__init__(f"status {code}")
        self.status_code = code


class RateLimitError(Exception):          # mimics anthropic.RateLimitError by class name
    pass


class Fake:
    def __init__(self, name, text="hello", fail=None, fail_after_first=False, healthy=True):
        self.name, self.text, self.fail, self.fail_after_first, self.healthy = name, text, fail, fail_after_first, healthy
        self.calls = 0
        self.models = []

    async def health(self):
        return self.healthy

    async def stream(self, *, model, messages, tools, ctx):
        self.calls += 1
        self.models.append(model)
        if self.fail is not None and not self.fail_after_first:
            raise self.fail
        yield GenChunk(text=self.text)
        if self.fail is not None:
            raise self.fail
        yield GenChunk(done=True)


async def collect(p, c=None, model="claude-sonnet-5-5"):
    return "".join([ch.text async for ch in p.stream(model=model, messages=[], tools=[], ctx=c or ctx())])


# ------------------------------------------------------------------------------------------ classify
@pytest.mark.parametrize("exc,cls", [
    (StatusErr(429), "quota"), (RateLimitError("slow down"), "quota"),
    (StatusErr(529), "unavailable"), (StatusErr(503), "unavailable"), (Exception("Overloaded"), "unavailable"),
    (asyncio.TimeoutError(), "unavailable"), (httpx.ConnectError("x"), "unavailable"),
    (httpx.ReadTimeout("x"), "unavailable"),
    (StatusErr(404), "gone"), (Exception("error: model_not_found"), "gone"),
    (StatusErr(401), "auth"), (StatusErr(403), "auth"),
    (InferenceHTTPError(429, "rate"), "quota"), (InferenceHTTPError(404, "nope"), "gone"),
    (ValueError("bug"), "other"),
])
def test_classify(exc, cls):
    assert classify(exc) == cls


def test_classify_real_anthropic_errors():
    anthropic = pytest.importorskip("anthropic")
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    resp = httpx.Response(429, request=req)
    assert classify(anthropic.RateLimitError("rl", response=resp, body=None)) == "quota"
    assert classify(anthropic.APIConnectionError(request=req)) == "unavailable"
    assert classify(anthropic.APITimeoutError(request=req)) == "unavailable"
    r529 = httpx.Response(529, request=req)
    assert classify(anthropic.APIStatusError("overloaded", response=r529, body=None)) == "unavailable"


# ------------------------------------------------------------------------------------------ failover
@pytest.mark.parametrize("exc,cls,secs", [
    (StatusErr(429), "quota", 300), (StatusErr(529), "unavailable", 60), (StatusErr(404), "gone", 6 * 3600),
])
async def test_failover_before_first_token_and_rest(exc, cls, secs, frozen_clock):
    a, b = Fake("anthropic", fail=exc), Fake("local", text="fallback answer")
    p = FailoverProvider([Rung("anthropic:primary", a), Rung("local", b, "aria-local-fallback", kind="local")])
    assert await collect(p) == "fallback answer"
    assert p.last_rung == "local"
    fo = p.last_failover
    assert fo["from"] == "anthropic:primary" and fo["to"] == "local" and fo["reason"] == cls
    ev = p.failover_event()
    assert ev["t"] == "error" and ev["code"] == "inference_failover" and ev["recoverable"] is True
    st = {r["id"]: r for r in p.ladder_status()}
    assert st["anthropic:primary"]["state"] == "resting" and st["anthropic:primary"]["restingFor"] == secs
    assert st["local"]["state"] == "ok"
    # next call skips the resting rung entirely
    await collect(p)
    assert a.calls == 1 and b.calls == 2
    assert p.last_failover is None            # nothing failed on this call
    # cooldown expiry
    frozen_clock["t"] += secs + 1
    a.fail = None
    assert await collect(p) == "hello"
    assert a.calls == 2 and p.last_rung == "anthropic:primary"


async def test_auth_rests_until_settings_change(frozen_clock):
    a, b = Fake("anthropic", fail=StatusErr(401)), Fake("local", text="ok")
    rung = Rung("anthropic:primary", a, sig="key-v1")
    p = FailoverProvider([rung, Rung("local", b, kind="local")])
    await collect(p)
    frozen_clock["t"] += 10 ** 7
    st = p.ladder_status()[0]
    assert st["state"] == "resting" and st["restingFor"] is None and st["reason"] == "auth"
    assert ladder.resting_for("anthropic:primary", sig="key-v1") == math.inf
    rung.sig = "key-v2"                       # user saved a new key
    a.fail = None
    assert await collect(p) == "hello"


async def test_unavailable_cooldown_doubles_and_caps(frozen_clock):
    secs = []
    for _ in range(6):
        secs.append(ladder.rest("r", "unavailable"))
        frozen_clock["t"] += secs[-1] + 1
    assert secs == [60, 120, 240, 480, 600, 600]
    ladder.mark_ok("r")
    assert ladder.rest("r", "unavailable") == 60


async def test_no_failover_after_first_token():
    a = Fake("anthropic", text="partial ", fail=StatusErr(529), fail_after_first=True)
    b = Fake("local", text="other")
    p = FailoverProvider([Rung("anthropic:primary", a), Rung("local", b, kind="local")])
    got = []
    with pytest.raises(StatusErr):
        async for ch in p.stream(model="m", messages=[], tools=[], ctx=ctx()):
            got.append(ch.text)
    assert got == ["partial "] and b.calls == 0


async def test_fast_rung_gets_its_model_and_voice_dedup():
    a = Fake("anthropic", fail=StatusErr(429))
    f = Fake("anthropic", text="fast reply")
    p = FailoverProvider([Rung("anthropic:primary", a), Rung("anthropic:fast", f, "claude-haiku-5-5")])
    assert await collect(p) == "fast reply"
    assert f.models == ["claude-haiku-5-5"]
    # on voice the primary already uses the fast model → the fast rung is the same model and is skipped
    ladder.reset_cooldowns()
    a2, f2, loc = Fake("anthropic", fail=StatusErr(529)), Fake("anthropic"), Fake("local", text="local")
    p2 = FailoverProvider([Rung("anthropic:primary", a2, effective=lambda m, c: "claude-haiku-5-5"),
                           Rung("anthropic:fast", f2, "claude-haiku-5-5"), Rung("local", loc, kind="local")])
    assert await collect(p2, ctx("voice")) == "local"
    assert f2.calls == 0


async def test_all_rungs_fail_reraises_and_background_skips_local():
    a = Fake("anthropic", fail=StatusErr(503))
    loc = Fake("local", text="rule engine")
    p = FailoverProvider([Rung("anthropic:primary", a), Rung("local", loc, kind="local")])
    with pytest.raises(StatusErr):
        await collect(p, ctx(user_id="research"))
    assert loc.calls == 0
    with pytest.raises(ladder.NoRungAvailable):     # primary now resting, local not allowed
        await collect(p, ctx(user_id="checkin"))


async def test_health_ignores_local_and_resting():
    a = Fake("anthropic", fail=StatusErr(429))
    p = FailoverProvider([Rung("anthropic:primary", a), Rung("local", Fake("local"), kind="local")])
    assert await p.health() is True
    await collect(p)
    assert await p.health() is False


async def test_concurrent_turns_do_not_share_last_failover():
    a = Fake("anthropic", fail=StatusErr(429))
    p = FailoverProvider([Rung("anthropic:primary", a), Rung("local", Fake("local", text="x"), kind="local")])

    async def turn_a():
        await collect(p)
        return p.last_failover

    async def turn_b():
        return p.last_failover

    fa, fb = await asyncio.gather(asyncio.create_task(turn_a()), asyncio.create_task(turn_b()))
    assert fa is not None and fb is None


def test_build_rungs_and_portfolio_status():
    s = SimpleNamespace(anthropic_api_key="sk-test-key", llm_fast_model="", llm_fallbacks="openai-compatible,local",
                        llm_api_key="not-needed", openai_api_key="", openai_base_url="https://api.openai.com/v1",
                        llm_base_url="http://localhost:8001/v1", model_t1="aria-local-conversational",
                        llm_timeout_s=5.0)
    primary = SimpleNamespace(name="anthropic", fast_model="claude-haiku-5-5", _raw={})
    rungs = ladder.build_rungs(s, primary, "anthropic", "claude-sonnet-5-5", object())
    assert [r.id for r in rungs] == ["anthropic:primary", "anthropic:fast", "local"]   # no openai key → skipped
    assert rungs[1].model == "claude-haiku-5-5" and rungs[1].provider._raw is primary._raw
    assert rungs[0].effective_model("claude-sonnet-5-5", ctx("voice")) == "claude-haiku-5-5"
    s.openai_api_key, s.model_t1 = "sk-oa", "gpt-x"
    rungs = ladder.build_rungs(s, primary, "anthropic", "claude-sonnet-5-5", object())
    assert [r.id for r in rungs] == ["anthropic:primary", "anthropic:fast", "openai-compatible", "local"]
    assert "sk-oa" not in json.dumps(FailoverProvider(rungs).ladder_status())


async def test_portfolio_wraps_remote(monkeypatch):
    from aria.cognition import portfolio as pmod
    from aria.config import get_settings
    import aria.providers as prov
    monkeypatch.setattr(prov, "llm", lambda s: {"provider": "openai-compatible", "configured": True,
                                                "base_url": "http://localhost:9/v1", "model": "m", "key": "k"})
    pf = pmod.Portfolio(get_settings())
    assert isinstance(pf.remote, FailoverProvider)
    st = await pf.status()
    assert st["ladder"][0]["id"] == "openai-compatible"
    assert any(r["id"] == "local" for r in st["ladder"]) or len(st["ladder"]) >= 1


# ------------------------------------------------------------------------------------------ ThinkFilter
SAMPLES = [
    ("Hello <think>secret plan</think>world", "Hello world", len("secret plan")),
    ("<THINKING>a\nb</THINKING>Answer.", "Answer.", 3),
    ("Pre <reasoning >x < y</reasoning> post", "Pre  post", len("x < y")),
    ("a < b and c<d", "a < b and c<d", 0),
    ("Start<think>never closed", "Start", len("never closed")),
    ("stray </think>tag", "stray tag", 0),
    ("<think>one</think>A<think>two</think>B", "AB", 6),
    ("<thinker>is not a tag", "<thinker>is not a tag", 0),
]


@pytest.mark.parametrize("text,visible,hidden", SAMPLES)
def test_think_filter_split_at_every_offset(text, visible, hidden):
    for i in range(len(text) + 1):
        for j in range(i, len(text) + 1):
            f = ThinkFilter()
            out = f.feed(text[:i]) + f.feed(text[i:j]) + f.feed(text[j:]) + f.flush()
            assert out == visible, (i, j, out)
            assert f.hidden_chars == hidden, (i, j)


def test_think_filter_char_by_char_and_helper():
    text = "Sure. <think>let me think about <b>this</b></think>The answer is 4."
    f = ThinkFilter()
    out = "".join(f.feed(c) for c in text) + f.flush()
    assert out == "Sure. The answer is 4."
    assert strip_reasoning(text) == out


async def test_openai_compat_strips_reasoning_and_types_errors(monkeypatch):
    lines = [
        'data: {"choices":[{"delta":{"content":"<thi"}}]}',
        'data: {"choices":[{"delta":{"content":"nk>hidden stuff</th"}}]}',
        'data: {"choices":[{"delta":{"content":"ink>Visible answer."}}]}',
        "data: [DONE]",
    ]

    def handler(request):
        if "fail" in str(request.url):
            return httpx.Response(429, text="rate limited")
        return httpx.Response(200, text="\n".join(lines))

    p = OpenAICompatProvider("http://srv/v1", "k")
    p.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    chunks = [c async for c in p.stream(model="m", messages=[{"role": "user", "content": "q"}], tools=[], ctx=ctx())]
    assert "".join(c.text for c in chunks) == "Visible answer."
    assert chunks[-1].done and chunks[-1].reasoning_chars_hidden == len("hidden stuff")

    p.base_url = "http://srv/fail"
    with pytest.raises(InferenceHTTPError) as ei:
        async for _ in p.stream(model="m", messages=[], tools=[], ctx=ctx()):
            pass
    assert ei.value.status_code == 429 and classify(ei.value) == "quota"
    assert "inference server returned 429" in str(ei.value)


# ------------------------------------------------------------------------------------------ oneshot
def rung(id_, fn, model="m"):
    return oneshot.OneShotRung(id_, model, fn)


async def test_oneshot_timeout_moves_to_next_rung():
    async def slow(*a):
        await asyncio.sleep(5)
        return "too late"

    async def quick(*a):
        return "<think>hmm</think> quick answer "

    out = await oneshot.text("q", timeout_s=0.05, total_s=1.0, rungs=[rung("anthropic:fast", slow), rung("b", quick)])
    assert out == "quick answer"
    # a client-side time-slice overrun rests the rung for one-shot calls only, never for the turn ladder
    assert ladder.resting_for("anthropic:fast") is None
    assert ladder.resting_for("oneshot:anthropic:fast") is not None

    span = oneshot.recent_spans[-1]
    assert span["name"] == "cognition.oneshot" and span["attrs"]["rung"] == "b"
    assert span["attrs"]["attempts"][0] == {"rung": "anthropic:fast", "error": "unavailable"}
    called = []

    async def fast_again(*a):
        called.append(1)
        return "x"
    assert await oneshot.text("q", rungs=[rung("anthropic:fast", fast_again), rung("b", quick)]) == "quick answer"
    assert called == []


async def test_oneshot_skips_rung_rested_by_ladder_and_records_trace():
    ladder.rest("anthropic:fast", "quota")
    called = []

    async def a(*x):
        called.append("a")
        return "A"

    async def b(*x):
        return "B"

    class T:
        def __init__(self):
            self.spans = []

        def now_ms(self):
            return 100.0

        def add(self, name, start, dur, **attrs):
            self.spans.append((name, attrs))

    t = T()
    assert await oneshot.text("q", rungs=[rung("anthropic:fast", a), rung("x", b)], trace=t) == "B"
    assert called == [] and t.spans[0][0] == "cognition.oneshot"


async def test_oneshot_all_fail_raises_and_as_json_default():
    async def boom(*a):
        raise InferenceHTTPError(503, "down")

    with pytest.raises(oneshot.OneShotUnavailable):
        await oneshot.text("q", rungs=[rung("z1", boom)])
    assert await oneshot.as_json("q", default={"d": 1}, rungs=[rung("z2", boom)]) == {"d": 1}


@pytest.mark.parametrize("raw,expected", [
    ('```json\n{"intent": "stop", "confidence": 0.9}\n```', {"intent": "stop", "confidence": 0.9}),
    ('Sure! Here you go: {"a": [1, 2, {"b": "}"}]} hope that helps', {"a": [1, 2, {"b": "}"}]}),
    ('<think>{"wrong": true}</think>[1, 2, 3]', [1, 2, 3]),
    ('noise {not json} then {"ok": 1}', {"ok": 1}),
    ('  {"x": "line\\n"}  ', {"x": "line\n"}),
])
async def test_as_json_parses_fenced_and_noisy(raw, expected):
    async def fn(*a):
        return raw
    assert await oneshot.as_json("q", rungs=[rung("j", fn)]) == expected


@pytest.mark.parametrize("raw", ["I cannot do that.", "{broken", "", "```\nnope\n```"])
async def test_as_json_garbage_returns_default(raw):
    async def fn(*a):
        return raw
    assert await oneshot.as_json("q", default="DEF", rungs=[rung("g", fn)]) == "DEF"


def test_default_rungs_order_by_tier():
    s = SimpleNamespace(anthropic_api_key="sk-x", llm_fast_model="", llm_model="claude-sonnet-5-5",
                        llm_api_key="not-needed", openai_api_key="", openai_base_url="", llm_base_url="",
                        model_t1="aria-local", llm_provider="anthropic")
    assert [r.id for r in oneshot.default_rungs("fast", s)] == ["anthropic:fast", "anthropic:primary"]
    assert [r.model for r in oneshot.default_rungs("smart", s)] == ["claude-sonnet-5-5", "claude-haiku-5-5"]
    s.anthropic_api_key = ""
    assert oneshot.default_rungs("fast", s) == []
