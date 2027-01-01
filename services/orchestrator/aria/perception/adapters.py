"""Perception plane contract (§3): audio-in / audio-out + transcript. Stateless per utterance.

The interface is deliberately the same for every implementation so that a cascaded pipeline, a different ASR,
or a speech-to-speech omni model can be dropped in behind it (§3.1 decision).

Implementations by deployment:
  browser   (dev / web surface)  Web Speech API ASR + speechSynthesis TTS run in the client; the server receives
                                 partial/final transcripts over the session WebSocket. No audio leaves the device.
  server    (pilot and above)    LiveKit Agents / Pipecat worker: Silero VAD → semantic turn detector →
                                 Parakeet-class streaming ASR → this orchestrator → Qwen3-TTS-class streaming TTS,
                                 Piper as the CPU fallback voice (§8.5 'TTS unavailable').
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import AsyncIterator, Protocol


@dataclass
class Partial:
    text: str
    stable: bool
    confidence: float


class StreamingASR(Protocol):
    def transcribe(self, frames: AsyncIterator[bytes], bias_phrases: list[str]) -> AsyncIterator[Partial]: ...


class StreamingTTS(Protocol):
    def synthesize(self, clauses: AsyncIterator[str], voice: str) -> AsyncIterator[bytes]: ...

    async def cancel(self) -> None: ...


@dataclass
class PerceptionStatus:
    mode: str = "browser"
    asr: str = "Web Speech API (client)"
    tts: str = "speechSynthesis (client) · house voice"
    vad: str = "client"
    wake_word: str = "client (push-to-talk / phrase check)"

    def to_dict(self) -> dict[str, str]:
        return {"mode": self.mode, "asr": self.asr, "tts": self.tts, "vad": self.vad, "wakeWord": self.wake_word}
