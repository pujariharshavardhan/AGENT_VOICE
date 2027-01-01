/** Settings → Voice: the pronunciation dictionary. Words AYRA should say differently ("Koramangala" → "Kora-mung-ala"),
 *  applied by every voice engine. Same list the voice command "pronounce X as Y" writes to.
 *  Endpoints: GET/PUT/DELETE /v1/tts/lexicon, POST /v1/tts (play). */
import { useCallback, useEffect, useRef, useState } from "react";
import { API_BASE } from "../../lib/api";
import { currentSpeechLang } from "../../lib/speechLang";
import { cx } from "../ui";
import { Card, Unavailable, inputCls } from "./kit";

interface Entry {
  word: string;
  sayAs: string;
  voice: string | null;
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(API_BASE + path, {
    method,
    headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  let data: unknown = undefined;
  try {
    data = text ? JSON.parse(text) : undefined;
  } catch {
    data = text;
  }
  if (!res.ok) {
    const detail = data && typeof data === "object" && "detail" in data ? (data as { detail: unknown }).detail : res.statusText;
    throw new Error(typeof detail === "string" ? detail : `${res.status}`);
  }
  return data as T;
}

const btn =
  "h-8 rounded-[8px] px-2.5 text-[13px] text-muted transition-colors duration-[120ms] hover:bg-raised hover:text-ink disabled:opacity-50";

export function PronunciationCard() {
  const [entries, setEntries] = useState<Entry[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [word, setWord] = useState("");
  const [sayAs, setSayAs] = useState("");
  const [editing, setEditing] = useState<{ key: string; word: string; sayAs: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [playing, setPlaying] = useState<string | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);

  const load = useCallback(async () => {
    try {
      const r = await call<{ entries: Entry[] }>("GET", "/v1/tts/lexicon");
      setEntries(r.entries ?? []);
      setLoadError(null);
    } catch (e) {
      setLoadError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    void load();
    return () => audioRef.current?.pause();
  }, [load]);

  const save = async (w: string, s: string, voice: string | null, replaces?: Entry) => {
    const ww = w.trim();
    const ss = s.trim();
    if (!ww || !ss) {
      setError("Enter the word and how to say it.");
      return false;
    }
    setBusy(true);
    setError(null);
    try {
      if (replaces && replaces.word.toLowerCase() !== ww.toLowerCase()) {
        const q = new URLSearchParams({ word: replaces.word, ...(replaces.voice ? { voice: replaces.voice } : {}) });
        await call("DELETE", `/v1/tts/lexicon?${q}`);
      }
      await call("PUT", "/v1/tts/lexicon", { word: ww, sayAs: ss, ...(voice ? { voice } : {}) });
      await load();
      return true;
    } catch (e) {
      setError(`Couldn’t save: ${(e as Error).message}`);
      return false;
    } finally {
      setBusy(false);
    }
  };

  const remove = async (e: Entry) => {
    setBusy(true);
    setError(null);
    try {
      const q = new URLSearchParams({ word: e.word, ...(e.voice ? { voice: e.voice } : {}) });
      await call("DELETE", `/v1/tts/lexicon?${q}`);
      await load();
    } catch (err) {
      setError(`Couldn’t delete: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  /** Speak the word through the server voice (the lexicon is applied there); browser speech of the respelling if not. */
  const play = async (e: Entry) => {
    const key = `${e.voice ?? ""}|${e.word}`;
    audioRef.current?.pause();
    setPlaying(key);
    const lang = currentSpeechLang();
    try {
      const res = await fetch(`${API_BASE}/v1/tts`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: e.word, ...(e.voice ? { voice: e.voice } : {}), ...(lang ? { lang } : {}) }),
      });
      if (!res.ok) throw new Error(String(res.status));
      const url = URL.createObjectURL(await res.blob());
      const a = new Audio(url);
      audioRef.current = a;
      a.onended = () => {
        URL.revokeObjectURL(url);
        setPlaying((p) => (p === key ? null : p));
      };
      await a.play();
    } catch {
      if (typeof window !== "undefined" && "speechSynthesis" in window) {
        const u = new SpeechSynthesisUtterance(e.sayAs);
        u.onend = () => setPlaying((p) => (p === key ? null : p));
        window.speechSynthesis.cancel();
        window.speechSynthesis.speak(u);
      } else setPlaying(null);
    }
  };

  if (loadError) return <Unavailable what="The pronunciation list" error={loadError} />;

  return (
    <Card title="Pronunciation">
      <p className="px-4 pt-3 text-[13px] leading-5 text-muted sm:px-5">
        Teach AYRA how to say names and words. You can also say “pronounce Koramangala as Kora-mung-ala”.
      </p>
      <div className="overflow-x-auto px-4 pb-2 pt-3 sm:px-5">
        <table className="w-full text-left text-[14px]">
          <thead>
            <tr className="text-[12px] text-muted">
              <th className="pb-2 font-medium">Word</th>
              <th className="pb-2 font-medium">Say it as</th>
              <th className="pb-2 font-medium">Voice</th>
              <th className="pb-2 text-right font-medium">
                <span className="sr-only">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {entries === null && (
              <tr>
                <td colSpan={4} className="py-3 text-[13px] text-muted">
                  Loading…
                </td>
              </tr>
            )}
            {entries?.length === 0 && (
              <tr>
                <td colSpan={4} className="py-3 text-[13px] text-muted">
                  No custom pronunciations yet.
                </td>
              </tr>
            )}
            {entries?.map((e) => {
              const key = `${e.voice ?? ""}|${e.word}`;
              const isEditing = editing?.key === key;
              return (
                <tr key={key} className="border-t border-line align-middle">
                  <td className="py-2 pr-3 text-ink">
                    {isEditing ? (
                      <input
                        aria-label="Word"
                        value={editing.word}
                        maxLength={60}
                        onChange={(ev) => setEditing({ ...editing, word: ev.target.value })}
                        className={cx(inputCls, "h-8 sm:w-40")}
                      />
                    ) : (
                      e.word
                    )}
                  </td>
                  <td className="py-2 pr-3 text-ink">
                    {isEditing ? (
                      <input
                        aria-label="Say it as"
                        value={editing.sayAs}
                        maxLength={120}
                        onChange={(ev) => setEditing({ ...editing, sayAs: ev.target.value })}
                        onKeyDown={(ev) => {
                          if (ev.key === "Enter") void save(editing.word, editing.sayAs, e.voice, e).then((ok) => ok && setEditing(null));
                          if (ev.key === "Escape") setEditing(null);
                        }}
                        className={cx(inputCls, "h-8 sm:w-48")}
                      />
                    ) : (
                      e.sayAs
                    )}
                  </td>
                  <td className="py-2 pr-3 text-[13px] text-muted">{e.voice ?? "All voices"}</td>
                  <td className="whitespace-nowrap py-2 text-right">
                    <button
                      type="button"
                      className={btn}
                      onClick={() => void play(e)}
                      aria-label={`Play ${e.word}`}
                      disabled={playing === key}
                    >
                      {playing === key ? "Playing…" : "▶ Play"}
                    </button>
                    {isEditing ? (
                      <>
                        <button
                          type="button"
                          className={btn}
                          disabled={busy}
                          onClick={() => void save(editing.word, editing.sayAs, e.voice, e).then((ok) => ok && setEditing(null))}
                        >
                          Save
                        </button>
                        <button type="button" className={btn} onClick={() => setEditing(null)}>
                          Cancel
                        </button>
                      </>
                    ) : (
                      <>
                        <button type="button" className={btn} disabled={busy} onClick={() => setEditing({ key, word: e.word, sayAs: e.sayAs })}>
                          Edit
                        </button>
                        <button
                          type="button"
                          className={cx(btn, "hover:text-danger")}
                          disabled={busy}
                          onClick={() => void remove(e)}
                          aria-label={`Delete ${e.word}`}
                        >
                          Delete
                        </button>
                      </>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <form
        className="flex flex-wrap items-center gap-2 border-t border-line px-4 py-3 sm:px-5"
        onSubmit={(ev) => {
          ev.preventDefault();
          void save(word, sayAs, null).then((ok) => {
            if (ok) {
              setWord("");
              setSayAs("");
            }
          });
        }}
      >
        <input
          aria-label="New word"
          placeholder="Word, e.g. Koramangala"
          value={word}
          maxLength={60}
          onChange={(e) => setWord(e.target.value)}
          className={cx(inputCls, "sm:w-48")}
        />
        <input
          aria-label="Say it as"
          placeholder="Say it as, e.g. Kora-mung-ala"
          value={sayAs}
          maxLength={120}
          onChange={(e) => setSayAs(e.target.value)}
          className={cx(inputCls, "sm:w-56")}
        />
        <button
          type="submit"
          disabled={busy || !word.trim() || !sayAs.trim()}
          className="h-10 rounded-[10px] bg-ink px-3.5 text-[14px] font-medium text-bg transition-opacity duration-[120ms] hover:opacity-90 disabled:opacity-50"
        >
          Add
        </button>
        {error && (
          <p role="alert" className="w-full text-[12px] text-danger">
            {error}
          </p>
        )}
      </form>
    </Card>
  );
}

export default PronunciationCard;
