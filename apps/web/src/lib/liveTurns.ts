/**
 * LiveTurns — who holds the floor in a live call. This is the "decoder decides <silence> / <turn>" box of the duplex
 * design, done with real signals instead of a fixed timer:
 *
 *   speech present?   Silero neural VAD on the echo-cancelled mic (energy level only if the model can't load)
 *   words so far      the ASR head (streaming recogniser) — text only, it never decides on its own
 *   finished?         a language model judges the words: "could you please…" → keep listening (up to ~3 s of
 *                     quiet), "play Believer" → reply now
 *   barge-in          voice clearly ABOVE AYRA's own echo level while it talks → AYRA stops instantly
 *
 * It emits start/end of the user's turn; the speech model only listens inside a turn, so AYRA's echo and the room
 * between turns are never taken as the user. Pure logic + timers — unit-tested with fake signals.
 */

export interface TurnSignals {
  /** is speech present right now (neural VAD)? */
  voiced: () => boolean;
  /** mic level 0–1 */
  level: () => number;
  /** is AYRA's voice playing right now? */
  agentSpeaking: () => boolean;
  /** what the user has said in this turn so far (ASR head) */
  words: () => string;
  /** semantic end-of-turn: true finished, false mid-thought, null unknown */
  judge: (text: string) => Promise<boolean | null>;
}

export interface TurnEvents {
  onStart: (bargeIn: boolean) => void;
  onEnd: () => void;
}

export const START_MS = 120;            // this much continuous speech opens a turn (ignores clicks and coughs)
export const BARGE_MS = 260;            // talking over AYRA must last this long (and be above its echo)
export const ECHO_MARGIN = 0.12;        // how far above AYRA's echo level the mic must be to count as the user
export const ECHO_WARMUP_MS = 300;      // at the start of each reply: learn the echo level before allowing barge-in
export const JUDGE_AFTER_MS = 250;      // ask "finished?" once the user has been quiet this long
export const DONE_MS = 650;             // judged finished: reply after this much quiet
export const UNSURE_MS = 1400;          // no words yet / judge unavailable: reply after this much quiet
export const PENDING_MS = 1700;         // the judge is still deciding: give it time before replying
export const THINKING_MS = 3200;        // judged mid-thought: wait this long for them to continue
export const MAX_TURN_MS = 60_000;      // a single turn can't run forever (TV left on)

export class LiveTurns {
  inTurn = false;
  private voicedSince = 0;
  private quietSince = 0;
  private turnStart = 0;
  private echoFloor = 0;
  private agentSince = 0;
  private verdicts = new Map<string, boolean | null | "pending">();
  private timer: ReturnType<typeof setInterval> | null = null;

  constructor(private sig: TurnSignals, private ev: TurnEvents, private now: () => number = () => Date.now()) {}

  start(tickMs = 40) {
    this.stop();
    this.timer = setInterval(() => this.tick(), tickMs);
  }

  stop() {
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
  }

  /** 0 → 1 while the user is quiet and AYRA is about to reply; null while they talk or no turn is open. */
  progress(): number | null {
    if (!this.inTurn || !this.quietSince) return null;
    return Math.min(1, (this.now() - this.quietSince) / this.need());
  }

  private need(): number {
    const text = this.sig.words().trim();
    if (!text) return UNSURE_MS;
    const v = this.verdicts.get(text);
    return v === true ? DONE_MS : v === false ? THINKING_MS : v === "pending" ? PENDING_MS : UNSURE_MS;
  }

  tick() {
    const t = this.now();
    const voiced = this.sig.voiced();
    const level = this.sig.level();
    const agent = this.sig.agentSpeaking();

    if (!this.inTurn) {
      // AYRA's own voice leaks back through the speakers. Learn its level (a peak follower: up fast, down slowly),
      // with a short warm-up at the start of every reply; only voice clearly ABOVE it counts as the user.
      if (agent) this.agentSince ||= t;
      else {
        this.agentSince = 0;
        this.echoFloor *= 0.9;
      }
      const warming = agent && t - this.agentSince < ECHO_WARMUP_MS;
      const real = voiced && !warming && (!agent || level > this.echoFloor + ECHO_MARGIN);
      if (agent && !real) this.echoFloor += (level - this.echoFloor) * (level > this.echoFloor ? 0.3 : 0.02);
      if (!real) {
        this.voicedSince = 0;
        return;
      }
      this.voicedSince ||= t;
      if (t - this.voicedSince >= (agent ? BARGE_MS : START_MS)) {
        this.inTurn = true;
        this.turnStart = t;
        this.quietSince = 0;
        this.verdicts.clear();
        this.ev.onStart(agent);
      }
      return;
    }

    // inside the user's turn
    if (voiced) {
      this.quietSince = 0;
    } else {
      this.quietSince ||= t;
      const quiet = t - this.quietSince;
      const text = this.sig.words().trim();
      if (quiet >= JUDGE_AFTER_MS && text && !this.verdicts.has(text)) {
        this.verdicts.set(text, "pending");
        this.sig.judge(text).then(
          (v) => this.verdicts.get(text) === "pending" && this.verdicts.set(text, v),
          () => this.verdicts.get(text) === "pending" && this.verdicts.set(text, null),
        );
      }
      if (quiet >= this.need()) return this.end();
    }
    if (t - this.turnStart > MAX_TURN_MS) this.end();
  }

  private end() {
    this.inTurn = false;
    this.voicedSince = 0;
    this.quietSince = 0;
    this.verdicts.clear();
    this.ev.onEnd();
  }

  /** Mute / hang-up: close any open turn without sending it. */
  reset() {
    this.inTurn = false;
    this.voicedSince = 0;
    this.quietSince = 0;
    this.verdicts.clear();
  }
}
