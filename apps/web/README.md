# ARIA — web client (`apps/web`)

Voice-first web surface for Project ARIA (Blueprint Part 7). React 19 + TypeScript (strict) + Vite,
Tailwind v4 with a token layer, Zustand, a typed reducer over the `SessionEvent` stream, and a
Three.js / React Three Fiber "Core" orb.

## Run

```bash
npm install
npm run dev        # http://localhost:5173  (proxies /v1 + /healthz + WS → http://localhost:8000)
npm run typecheck  # tsc --noEmit
npm test           # vitest: session reducer, display-state rules, clause chunker
npm run build      # typecheck + production bundle in dist/
```

The orchestrator is expected at `http://localhost:8000` (override the dev proxy target with
`ARIA_BACKEND=http://host:port npm run dev`). If the web app is served from a different origin than
the orchestrator, set `VITE_API_BASE` (see `.env.example`). When the core is down the UI shows
"Cannot reach ARIA core — retrying" with a countdown and a *Retry now* button; screens still render.

Screens are deep-linkable: `#/core`, `#/chat`, `#/deck`, `#/memory`, `#/skills`, `#/settings`.

## Layout

```
src/
  app/         App shell: rail, top bar, offline banner, live region, notices, Space-to-talk
  core/        The Core: OrbGL (R3F + custom shader, lazy), OrbCanvas2D (no-WebGL), OrbStatic
               (reduced motion), per-state params, audio level refs
  screens/     Ambient, Conversation, Deck, Memory, Skills, Settings
  components/  Primitives (Panel, Button, Switch, RiskBadge, Tabs), ToolCard, ApprovalCard,
               Citations, TraceWaterfall, VoiceControls, SVG charts (Sparkline, HBar, LevelMeter)
  lib/         api (REST), connection (session + WS + resync + backoff), asr (Web Speech),
               tts (speechSynthesis streaming), chunker, audio (mic analyser + output envelope),
               voice (controller wiring it all together), hooks, format
  store/       sessionReducer (pure, tested), session (Zustand wrapper), ui (Zustand), displayState
  contracts/   events.ts = copy of /contracts/session-events.ts (keep in sync), rest.ts = REST read models
  styles/      index.css: Tailwind v4 @theme tokens (§7.2)
```

## How the important bits work

- **Session state** is only ever changed by `sessionReducer(state, action)`: server events (deduped by
  `seq`) plus a few local actions (optimistic user line, browser ASR partials, client first-audio).
- **Connection**: `POST /v1/sessions {surface:"web"}` → WebSocket at `wsUrl` (resolved against
  `window.location` or `VITE_API_BASE`). On reconnect or a `seq` gap it calls
  `GET /v1/sessions/{id}/events?after=seq`; replayed events update state but are never spoken.
  A 404 on resync (server restarted) starts a fresh session. Backoff 0.5 → 15 s with jitter; ping every 20 s.
- **Voice (dev mode, browser)**: Web Speech API for ASR (push-to-talk: hold Space or the mic button;
  optional hands-free with an in-browser "Hey ARIA" text match). Partials are shown dimmed and sent as
  `asr.partial`; finals are sent as `asr.final` over WS (fallback `POST /text`). In Chromium the Web
  Speech API sends audio to the browser vendor's service — the UI says so.
- **TTS**: `llm.token` deltas → `ClauseChunker` (flush at `, . ; : ? !` + whitespace; the first chunk
  ASAP, later chunks merged to ≥40 chars) → `speechSynthesis`. `ack` and `proactive(speak)` are spoken
  immediately. First-audio latency = first `utterance.onstart` of the turn − end of user speech / submit;
  sent as `{t:"metric"}` and shown in the turn telemetry and top bar.
- **Barge-in**: speaking or pressing PTT while ARIA talks cancels `speechSynthesis` at once, zeroes the
  output level, flips the orb out of *speaking* (a stale server `speaking` is suppressed until the next
  `state` event) and sends `{t:"interrupt", heardText}` with the text actually spoken so far.
- **The Core**: state = semantic layer (colour, form, behaviour); level = motion layer. Mic RMS
  (AnalyserNode) and a synthetic speech envelope live in separate refs read inside `useFrame` — no React
  re-render per frame. 180 ms exponential cross-fade between states; per-session deterministic noise
  seed. Fallbacks: Canvas2D bars (no WebGL / GL crash) and a static gradient (reduced motion). A text
  state label is always shown, and state changes are announced via an ARIA live region.
- **Approvals** are inline cards with a live countdown; they resolve only from `approval.resolved`
  (button POST, a spoken "yes" for tier ≤ 2, or expiry). Tier-3 / `uiOnly` cards say voice cannot approve.
- **Undo**: tool cards whose `tool.end` summary contains "undo for Ns" and Deck rows with
  `undoable: true` show an Undo button → `POST /v1/tools/{callId}/undo`.

## v1.2 / v1.3 features

- **Rich result cards** (`card` events, `components/ResultCards.tsx`): entity (photo + facts), web results
  (Read / Open in Chrome via `POST /v1/actions/open`, falling back to a new tab), page reader (quarantine
  banner), generated image (shimmer, download, full size), image gallery with lightbox, weather, news,
  video (opens in Chrome, marks the playing one), definition, conversion, action chips. Cards attach under
  the ARIA answer of their turn; `turnId: null` cards appear as ARIA-initiated. The latest card is shown
  large on Ambient as a dismissible "Now showing" panel.
- **Voice output** (`lib/tts.ts`): engine "auto" prefers server neural TTS (`POST /v1/tts` per clause,
  next clause prefetched, played through Web Audio with an AnalyserNode so the orb's output level is real)
  and falls back to `speechSynthesis` (best voice auto-picked) for 60 s after a server failure.
  Settings: engine, server voice (`/v1/tts/voices`), browser voice, rate, Preview voice.
- **Hands-free**: continuous recognition, sends only utterances starting with "Hey ARIA" / "ARIA" /
  "Hey Jarvis" / "Jarvis" (stripped), with a 6 s follow-up window after each reply.
- Command palette (Ctrl/⌘+K), light theme, morning brief, artefact charts, task drawer, document upload,
  reminders/timers, history drawer, notification centre, `#/approvals` mobile surface, "What can I say?".

## Round 4 — Assistant-first UI

- `#/` **Assistant** is the home: one centred column, greeting + orb when empty, rich markdown answers
  (own safe parser in `lib/markdown.ts` → React elements, no HTML injection), result cards under the
  answer, per-message Copy / Speak again / Regenerate / Details. Tool work collapses into one line
  ("Searched the web · 3 sources"). Settings → General → *Developer view* restores the engineering panels
  (and `#/chat` then shows the old Conversation screen).
- Minimal top bar (logo, docked mini-orb + state, notifications, menu). Menu: New chat, History, Approvals,
  Ambient display (`#/core`), Command Deck, Memory, Skills, Settings, Commands.
- Composer: auto-growing pill; mic = hold to talk or click to start/stop; live waveform + partial transcript.
  If `GET /v1/providers` reports `stt.configured`, push-to-talk records with MediaRecorder and transcribes via
  `POST /v1/stt` (falls back to Web Speech on 503).
- Settings is a modal (`#/settings/<section>`, full-screen sheet on phones) with search: General, Account,
  Privacy, Billing, Usage, Capabilities, Memory, Personalization, Notifications, Your AI key, Shortcuts,
  Get the apps, About. Keys are sent once to `PUT /v1/providers/{slot}` and never kept in the page.
- Shortcuts: hold Space talk · Ctrl/⌘+K palette · Enter/Ctrl+Enter send · Esc stop speaking · Ctrl+Shift+N new
  chat · Ctrl/⌘+, settings · Ctrl+Shift+H hands-free.
- PWA: `public/manifest.webmanifest`, icons, and `public/sw.js` (app shell only; never caches `/v1`),
  registered in production builds only.
- Note (Windows): run `npm test` from a `C:\` (upper-case drive) working directory; a lower-case `c:\` cwd
  makes vitest load two copies of itself.

## Accessibility & design notes

- Colours come only from `@theme` tokens. `dim` (#5F7088) is below 4.5:1 on the base background, so it is
  used only for decorative marks, never for text; secondary text uses `muted`.
- Risk tiers always carry a text label (`T2 · external`), states always carry text, never colour-only.
- Full keyboard operation: rail, tabs (arrow keys), switches, cards; visible `:focus-visible` ring;
  Space anywhere outside a control = push-to-talk; Enter or ⌘/Ctrl+Enter sends.
- Motion uses 120/200/280 ms with `cubic-bezier(.2,.8,.2,1)`; `prefers-reduced-motion` disables
  animation and swaps the orb for the static gradient.
