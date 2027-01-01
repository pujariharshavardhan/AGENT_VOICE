import type { AgentState } from "../contracts/events";
import { useSession } from "./session";
import { inFlightToolCount, pendingApprovals } from "./sessionReducer";
import { useUi } from "./ui";

/**
 * The state the Core shows. The client reacts before the server does:
 * local speech / PTT => listening immediately; local playback => speaking;
 * a cancelled playback is never shown as speaking.
 */
export function computeDisplayState(input: {
  serverState: AgentState;
  userSpeaking: boolean;
  ttsSpeaking: boolean;
  speakingSuppressed: boolean;
  toolsInFlight: number;
  approvalsPending: number;
  hasError: boolean;
}): AgentState {
  if (input.userSpeaking) return "listening";
  if (input.ttsSpeaking) return "speaking";
  let s = input.serverState;
  if (s === "speaking" && input.speakingSuppressed) s = "idle";
  if (s === "thinking" && input.toolsInFlight > 0) s = "acting";
  if (s === "idle" && (input.approvalsPending > 0 || input.hasError)) s = "attention";
  return s;
}

export function useDisplayState(): AgentState {
  const serverState = useSession((s) => s.serverState);
  const toolsInFlight = useSession(inFlightToolCount);
  const approvals = useSession((s) => pendingApprovals(s).length);
  const hasError = useSession((s) => s.lastError !== null && !s.lastError.recoverable);
  const userSpeaking = useUi((s) => s.userSpeaking);
  const ttsSpeaking = useUi((s) => s.ttsSpeaking);
  const speakingSuppressed = useUi((s) => s.speakingSuppressed);
  return computeDisplayState({
    serverState,
    userSpeaking,
    ttsSpeaking,
    speakingSuppressed,
    toolsInFlight,
    approvalsPending: approvals,
    hasError,
  });
}

export const STATE_LABEL: Record<AgentState, string> = {
  idle: "Idle",
  listening: "Listening",
  thinking: "Thinking",
  acting: "Working",
  speaking: "Speaking",
  attention: "Needs you",
};

export const STATE_DESCRIPTION: Record<AgentState, string> = {
  idle: "Ready. Hold Space or say the wake phrase.",
  listening: "Capturing your speech",
  thinking: "Generating a response",
  acting: "Running tools",
  speaking: "Speaking — start talking to interrupt",
  attention: "Needs your confirmation or attention",
};
