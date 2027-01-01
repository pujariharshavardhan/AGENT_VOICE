import { create } from "zustand";
import { initialSessionState, sessionReducer, type SessionAction, type SessionState } from "./sessionReducer";

/** Session state lives in one Zustand store, but is only ever changed through the pure reducer. */
export const useSession = create<SessionState>(() => initialSessionState());

export function dispatch(action: SessionAction): void {
  useSession.setState((s) => sessionReducer(s, action), true);
}

export function dispatchMany(actions: SessionAction[]): void {
  if (actions.length === 0) return;
  useSession.setState((s) => actions.reduce(sessionReducer, s), true);
}

/* Dev-only hook for demos/visual checks: window.__aria.dispatch({...SessionEvent}). Stripped from production builds. */
if (import.meta.env.DEV && typeof window !== "undefined") {
  void import("./ui").then(({ useUi }) => {
    (window as unknown as { __aria: unknown }).__aria = { dispatch, getState: useSession.getState, ui: useUi };
  });
}
