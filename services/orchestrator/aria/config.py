"""Runtime configuration. Every model slot is a config value (Blueprint Risk 4: swapping a model is a
config change plus a regression run, not a project)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVICE_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ARIA_", env_file=(str(SERVICE_ROOT / ".env"), ".env"), extra="ignore")

    env: str = "dev"
    version: str = "1.0.0"
    host: str = "0.0.0.0"
    port: int = 8000
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # --- stores (Rule 4: state lives in one place per kind) ---
    database_url: str = f"sqlite:///{(SERVICE_ROOT / 'data' / 'aria.db').as_posix()}"
    redis_url: str | None = None          # working memory; in-process when unset
    qdrant_url: str | None = None         # vector index; in-process hybrid index when unset
    nats_url: str | None = None           # event bus; in-process when unset

    # --- cognition (§4) ---
    # provider: "local" (built-in deterministic engine, no GPU) | "openai" (vLLM / Ollama / LM Studio / any
    # OpenAI-compatible server inside the perimeter)
    llm_provider: str = "auto"            # auto | local | openai | anthropic
    llm_base_url: str = "http://localhost:8001/v1"
    llm_api_key: str = "not-needed"
    model_t0: str = "aria-local-reflex"
    model_t1: str = "aria-local-conversational"
    model_t2: str = "aria-local-reasoning"
    model_t3: str = "aria-local-deep"
    # --- API keys and model slots (put them in services/orchestrator/.env; never sent to the browser) ---
    # LLM — the brain. auto = Claude if ANTHROPIC_API_KEY, else OpenAI-compatible if OPENAI_API_KEY / ARIA_LLM_API_KEY
    anthropic_api_key: str = Field(default="", validation_alias=AliasChoices("ANTHROPIC_API_KEY", "ARIA_ANTHROPIC_API_KEY"))
    openai_api_key: str = Field(default="", validation_alias=AliasChoices("OPENAI_API_KEY", "ARIA_OPENAI_API_KEY"))
    openai_base_url: str = Field(default="https://api.openai.com/v1",
                                 validation_alias=AliasChoices("OPENAI_BASE_URL", "ARIA_OPENAI_BASE_URL"))
    llm_model: str = ""                   # e.g. claude-opus-5-5, or the OpenAI-compatible model id you were given
    llm_fast_model: str = ""              # optional quicker model for spoken turns (e.g. gemini-3.5-flash-lite)
    llm_reasoning_effort: str = ""        # OpenAI-compatible "reasoning_effort" (none | low | medium | high); empty = default
    llm_preset: str = ""                  # OpenAI-compatible preset id (ollama | lmstudio | groq | openrouter | … | custom)
    llm_fallbacks: str = "openai-compatible,gemini,local"   # failover rungs after the primary (anthropic, openai-compatible, gemini, local)
    llm_fallback_model: str = ""          # model id for the OpenAI-compatible fallback rung; empty = derive
    llm_strip_reasoning: bool = True      # hide <think>…</think> blocks from OpenAI-compatible reasoning models
    llm_max_tool_rounds: int = 6          # tool rounds per turn before a tools-free summary
    # STT — speech to text. auto = deepgram if DEEPGRAM_API_KEY, else openai if OPENAI_API_KEY, else browser
    stt_provider: str = "auto"            # auto | deepgram | openai | browser
    stt_model: str = ""                   # deepgram: nova-3 · openai: whisper-1 (defaults when empty)
    deepgram_api_key: str = Field(default="", validation_alias=AliasChoices("DEEPGRAM_API_KEY", "ARIA_DEEPGRAM_API_KEY"))
    # TTS — text to speech. auto = elevenlabs if ELEVENLABS_API_KEY, else openai if OPENAI_API_KEY, else piper (local)
    tts_provider: str = "auto"            # auto | elevenlabs | openai | piper
    tts_model: str = ""                   # elevenlabs: eleven_flash_v2_5 · openai: tts-1 (defaults when empty)
    tts_voice: str = ""                   # elevenlabs voice_id / openai voice name / piper voice id
    elevenlabs_api_key: str = Field(default="", validation_alias=AliasChoices("ELEVENLABS_API_KEY", "ARIA_ELEVENLABS_API_KEY"))
    # Self-hosted speech gateway (OpenAI-compatible /audio/transcriptions + /audio/speech). Env names as issued.
    asr_model: str = Field(default="", validation_alias=AliasChoices("ASR_MODEL"))
    asr_base_url: str = Field(default="", validation_alias=AliasChoices("ASR_BASE_URL"))
    asr_api_key: str = Field(default="", validation_alias=AliasChoices("ASR_API_KEY"))
    nemotron_stt_model: str = Field(default="", validation_alias=AliasChoices("NEMOTRON_STT_MODEL"))
    nemotron_stt_url: str = Field(default="", validation_alias=AliasChoices("NEMOTRON_STT_URL"))
    nemotron_stt_api_key: str = Field(default="", validation_alias=AliasChoices("NEMOTRON_STT_API_KEY"))
    kyutai_stt_url: str = Field(default="", validation_alias=AliasChoices("KYUTAI_STT_URL"))
    kyutai_stt_gateway_key: str = Field(default="", validation_alias=AliasChoices("KYUTAI_STT_GATEWAY_KEY"))
    gw_tts_model: str = Field(default="", validation_alias=AliasChoices("TTS_MODEL"))
    gw_tts_base_url: str = Field(default="", validation_alias=AliasChoices("TTS_BASE_URL"))
    gw_tts_api_key: str = Field(default="", validation_alias=AliasChoices("TTS_API_KEY"))
    gw_tts_language: str = Field(default="English", validation_alias=AliasChoices("TTS_LANGUAGE"))
    gw_tts_task_type: str = Field(default="", validation_alias=AliasChoices("TTS_TASK_TYPE"))
    gw_tts_voice: str = Field(default="", validation_alias=AliasChoices("TTS_VOICE"))
    maya_tts_model: str = Field(default="", validation_alias=AliasChoices("MAYA_TTS_MODEL"))
    maya_tts_url: str = Field(default="", validation_alias=AliasChoices("MAYA_TTS_URL"))
    maya_tts_api_key: str = Field(default="", validation_alias=AliasChoices("MAYA_TTS_API_KEY"))
    speech_tls_verify: str = "auto"       # auto: skip verification only for private-IP gateways | 1 | 0
    # Image generation. auto = openai if OPENAI_API_KEY, else pollinations (free, prompt leaves the machine)
    image_provider: str = "auto"          # auto | openai | pollinations
    image_model: str = ""                 # openai: gpt-image-1 (default when empty)
    # YouTube Data API key — only needed for "what's trending on YouTube"
    youtube_api_key: str = Field(default="", validation_alias=AliasChoices("YOUTUBE_API_KEY", "ARIA_YOUTUBE_API_KEY"))
    embedding_provider: str = "local"     # "local" hashing embedder | "openai"
    embedding_model: str = "aria-hash-384"
    llm_timeout_s: float = 60.0

    # --- orchestration budgets (§5.3) ---
    step_budget: int = 12
    max_concurrent_turns: int = 8     # admission control (§8.5)
    shed_at_active: int = 6           # above this, T2 turns are shed to T1
    turn_wallclock_s: float = 180.0       # building a whole website can take a minute or two
    approval_ttl_s: int = 120
    undo_window_s: int = 30
    proactive_daily_cap: int = 3
    tasks_max_parallel: int = 2           # model-driven background tasks running at once

    # --- latency budget (§1.4) ---
    latency_budget_ms: int = 800
    latency_p50_target_ms: int = 650
    latency_p95_target_ms: int = 1100

    # --- memory (§6) ---
    retrieval_budget_ms: int = 120
    context_chunks: int = 6
    rerank_candidates: int = 50
    grounding_min_score: float = 0.18
    memory_extractor: str = "hybrid"      # rule | llm | hybrid — how facts are pulled out of conversation
    session_summary_idle_s: float | None = None   # idle seconds before a session is summarised; None = 300 (0 in test)

    # --- identity (§10.3). Dev uses a header; prod uses OIDC in front of the gateway ---
    default_user: str = "u_harsha"
    auth_mode: str = "dev-header"         # "dev-header" | "oidc"

    # --- paths ---
    skills_dir: Path = SERVICE_ROOT / "skills"
    corpus_dir: Path = SERVICE_ROOT / "data" / "corpus"
    seed_demo_data: bool = True

    @property
    def cors_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
