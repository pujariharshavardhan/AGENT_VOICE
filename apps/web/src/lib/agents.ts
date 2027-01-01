/** Agent catalogue (GET /v1/agents), cached for the session. */
import { useEffect, useState } from "react";
import type { AgentInfo } from "../contracts/rest";
import { api } from "./api";

let cache: AgentInfo[] | null = null;
let inflight: Promise<AgentInfo[]> | null = null;

export function loadAgents(): Promise<AgentInfo[]> {
  if (cache) return Promise.resolve(cache);
  inflight ??= api
    .agents()
    .then((a) => (cache = a))
    .finally(() => (inflight = null));
  return inflight;
}

export function useAgents(): { agents: AgentInfo[]; error: string | null; loading: boolean } {
  const [agents, setAgents] = useState<AgentInfo[]>(cache ?? []);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(!cache);
  useEffect(() => {
    let alive = true;
    loadAgents()
      .then((a) => alive && setAgents(a))
      .catch((e: Error) => alive && setError(e.message))
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, []);
  return { agents, error, loading };
}
