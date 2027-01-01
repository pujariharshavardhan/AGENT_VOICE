/** REST client for the memory-continuity endpoints (aria/api/memory_ext.py). Kept separate from lib/api.ts. */
import type { Memory } from "../contracts/rest";
import { API_BASE, ApiError } from "./api";
import type { MemoryCategory, Recap } from "./memoryCategories";

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(API_BASE + path, {
      method,
      headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new ApiError(0, "Cannot reach AYRA core");
  }
  const text = await res.text();
  let data: unknown;
  try {
    data = text ? JSON.parse(text) : undefined;
  } catch {
    data = text;
  }
  if (!res.ok) {
    const detail = data && typeof data === "object" && "detail" in data ? String((data as { detail: unknown }).detail) : res.statusText;
    throw new ApiError(res.status, `${res.status} ${detail}`, data);
  }
  return data as T;
}

export interface ImportResult {
  imported: number;
  duplicates: number;
  rejected: number;
  capped: number;
  total: number;
  dryRun: boolean;
}

export const memoryExtApi = {
  add: (content: string, category?: MemoryCategory) =>
    call<{ memory: Memory; duplicate: boolean }>("POST", "/v1/memory", { content, ...(category ? { category } : {}) }),
  import: (payload: unknown, dryRun = false) =>
    call<ImportResult>("POST", `/v1/memory/import${dryRun ? "?dryRun=true" : ""}`, payload),
  setCategory: (id: string, category: MemoryCategory) =>
    call<Memory>("PATCH", `/v1/memory/${encodeURIComponent(id)}/category`, { category }),
  recap: () => call<{ recap: Recap | null }>("GET", "/v1/memory/recap"),
  dismissRecap: () => call<{ dismissed: boolean }>("POST", "/v1/memory/recap/dismiss"),
};
