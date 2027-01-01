# ARIA web — design brief (round 6)

Written from working knowledge of current assistant products (ChatGPT, Claude, Gemini, Perplexity, Pi) — no live research this round.
Round 6 goal: make the default experience feel like a consumer product, not an engineering dashboard.

## What the best assistants do, and what we take

| Product | Pattern | Adopted as |
|---|---|---|
| ChatGPT | Collapsible sidebar (new chat, search, history by recency, user chip); one centred column; pill composer with attach + tools + voice | `Sidebar` with Today / Yesterday / Previous 7 days / Older, hover menu, tooltips on truncated titles; composer with attach, agent picker, mic, Voice |
| ChatGPT Voice / Gemini Live | Full-screen voice: one living visual, captions, mute / end | `VoiceMode` overlay (owned by the voice team) |
| Claude | Warm, quiet typography; answers are prose, not bubbles; user turns are soft right-aligned bubbles; actions fade in on hover | Assistant replies have no bubble; 16/27 body; user bubble `raised`, 20 px radius; hover action row |
| Claude Artifacts / ChatGPT Canvas | Generated code/docs open in a side panel with versions and preview | `Canvas` right panel; artifact chip in the thread |
| Perplexity | Numbered source chips with favicons above the answer; sources first, then prose | `Citations` — compact numbered favicon chips with a hover/press preview |
| Gemini | Rich cards (weather, entity, images) blend with the answer — no heavy chrome | One card shell: 16 px radius, hairline border, quiet 12 px label, no shadow stacking |

## Checklist (every screen must pass)

**Type**
- [ ] One scale only: 12 caption · 13 meta · 14 UI · 16 reading · 20 title · 28/36 display. Line-height 1.5–1.7 for reading text, 1.25 for titles.
- [ ] Titles use −0.02em tracking; no uppercase letter-spaced labels in the default experience (only tiny section labels in dense screens).
- [ ] Max reading width 720 px (≈ 70 ch).

**Spacing & shape**
- [ ] 4/8 spacing grid; gaps between turns 32 px, inside a card 16 px, between card sections 12 px.
- [ ] Radii: controls 8 px, cards 16 px, composer/pills full or 24 px, bubbles 20 px. No other radii.
- [ ] Hairlines are 1 px `line`; one shadow level for floating things (`shadow-pop`), cards get at most `shadow-card`.

**Colour**
- [ ] Monochrome + one accent (#2563EB) used only for links, live/listening state and focus.
- [ ] Text ≥ 4.5:1 on its surface in both themes; `dim` only for ≥ 18 px or decorative text.
- [ ] Dark theme is designed, not inverted: surfaces step #0B0B0C → #141416 → #1C1C1F; hairlines #27272A.

**Components**
- [ ] Composer: 24 px pill, auto-grow to 220 px, attach left, agent chip, mic, primary action right (Voice when empty, Send when typed); focus ring on the whole pill.
- [ ] Sidebar: 260 px, rows 36 px, 8 px radius, active = `raised` + medium weight, hover = `raised/60`, title tooltips, group labels 12 px muted.
- [ ] Source chips: number + favicon + domain, 28 px tall, max 220 px, overflow "+N".
- [ ] Cards: entity, weather, news, images, video, web, page, code_run, browser share the same shell and label.
- [ ] Skeletons (shimmer) for images and pending answers; never a blank box.
- [ ] Toasts/notices: panel surface, hairline, `shadow-pop`, 12 px radius, icon + text + dismiss.
- [ ] Focus: 2 px accent-tinted ring, offset 2 px, on every interactive element.

**Motion**
- [ ] 150–250 ms, ease-out `cubic-bezier(0.2, 0.8, 0.2, 1)`; enter = fade + 6 px rise; no motion on keyboard actions.
- [ ] `prefers-reduced-motion` turns every animation off.

**Layout**
- [ ] 1440 × 900 and 390 × 844, light and dark: no horizontal scroll, no overlap, no clipped text.
- [ ] Phone: sidebar is a drawer, canvas is full-screen, composer docked with safe-area padding, tap targets ≥ 40 px.
- [ ] Engineering detail (latency, tokens, provider, tier) lives behind "Details" or Developer view — never on the default surface.

## Principles
1. **One column, one focus.** Conversation is the product; everything else is a sidebar, a panel or a sheet.
2. **Monochrome + one accent.** White (light, default) / near-black (dark); blue only for live state, links and focus.
3. **Show the work quietly.** Tool work is one line; agents are a small label; details on demand.
4. **Security is visible.** Secrets go into a dedicated modal; code runs only after an approval.
5. **Voice is first-class.** Voice mode is one tap away and feels like a call, not a form.
6. **Every surface works at 390 px.**
