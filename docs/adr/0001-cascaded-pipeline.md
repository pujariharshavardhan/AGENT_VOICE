# ADR 0001 — Cascaded streaming pipeline, not speech-to-speech

**Status:** accepted · **Source:** Blueprint §3.1, decision 1

ASR → LLM → TTS with every stage streamed and overlapped. We keep a readable transcript (memory and audit
depend on it), can route per turn, can guard-rail text at every boundary, and can swap any stage. The perception
contract is audio-in / audio-out + transcript, so an omni model can later implement the same contract for a
tool-less "casual chat" mode.
