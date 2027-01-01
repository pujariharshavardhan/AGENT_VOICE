"""One trace per turn, spanning every plane (§11.1). Span names follow the blueprint's span tree:

turn ├─ perception.asr ├─ perception.endpoint ├─ memory.retrieve ├─ cognition.route ├─ cognition.generate
     ├─ policy.evaluate ├─ tool.invoke ├─ perception.tts └─ client.playback (first_audio_ms ← the number)

Spans are stored on the turn row (GET /v1/turns/{id}/trace). When opentelemetry-sdk is installed and
OTEL_EXPORTER_OTLP_ENDPOINT is set, the same spans are exported via OTLP to Tempo."""
from __future__ import annotations

import logging
import os
import time
from contextlib import contextmanager
from typing import Any, Iterator

log = logging.getLogger("aria.trace")

_otel_tracer = None
if os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"):  # pragma: no cover - infra dependent
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider = TracerProvider(resource=Resource.create({"service.name": "aria-orchestrator"}))
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        trace.set_tracer_provider(provider)
        _otel_tracer = trace.get_tracer("aria")
    except Exception as e:
        log.warning("OTel export disabled: %s", e)


class TurnTrace:
    def __init__(self, turn_id: str, attrs: dict[str, Any] | None = None) -> None:
        self.turn_id = turn_id
        self.t0 = time.perf_counter()
        self.spans: list[dict[str, Any]] = []
        self.root_attrs = attrs or {}

    def now_ms(self) -> float:
        return round((time.perf_counter() - self.t0) * 1000, 2)

    @contextmanager
    def span(self, name: str, **attrs: Any) -> Iterator[dict[str, Any]]:
        start = self.now_ms()
        rec: dict[str, Any] = {"name": name, "startMs": start, "durationMs": 0.0, "attrs": dict(attrs)}
        otel_cm = _otel_tracer.start_as_current_span(name) if _otel_tracer else None
        if otel_cm:  # pragma: no cover
            otel_cm.__enter__()
        try:
            yield rec["attrs"]
        except Exception as e:
            rec["attrs"]["error"] = str(e)[:200]
            raise
        finally:
            rec["durationMs"] = round(self.now_ms() - start, 2)
            self.spans.append(rec)
            if otel_cm:  # pragma: no cover
                otel_cm.__exit__(None, None, None)

    def add(self, name: str, start_ms: float, duration_ms: float, **attrs: Any) -> None:
        self.spans.append({"name": name, "startMs": start_ms, "durationMs": duration_ms, "attrs": attrs})

    def export(self) -> list[dict[str, Any]]:
        root = {"name": "turn", "startMs": 0.0, "durationMs": self.now_ms(), "attrs": self.root_attrs}
        return [root, *sorted(self.spans, key=lambda s: s["startMs"])]


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    v = sorted(values)
    k = (len(v) - 1) * p
    f, c = int(k), min(int(k) + 1, len(v) - 1)
    return round(v[f] + (v[c] - v[f]) * (k - f), 1)
