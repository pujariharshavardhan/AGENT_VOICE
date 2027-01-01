"""Drive the QA corpus (scripts/qa/corpus.py) through the real app in-process, live web on, host actions off.
Usage (from services/orchestrator): .venv/Scripts/python scripts/qa/run_corpus.py out.jsonl [domain,...]
See docs/qa/backend-report.md."""
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

SVC = Path(__file__).resolve().parents[2]
tmp = Path(tempfile.mkdtemp(prefix="aria-qa-"))
shutil.copytree(SVC / "data" / "corpus", tmp / "corpus")
os.environ.update({"ARIA_CORPUS_DIR": str(tmp / "corpus"), "ARIA_DATABASE_URL": f"sqlite:///{(tmp / 'qa.db').as_posix()}",
                   "ARIA_LLM_PROVIDER": "local", "ARIA_ENV": "test", "ARIA_HOST_ACTIONS": "off",
                   "ARIA_WEB_OFFLINE": os.environ.get("QA_OFFLINE", "0"), "ANTHROPIC_API_KEY": "", "OPENAI_API_KEY": ""})
sys.path.insert(0, str(SVC))
sys.path.insert(0, str(Path(__file__).parent))
import logging
logging.disable(logging.WARNING)
from fastapi.testclient import TestClient  # noqa
from aria.main import app  # noqa
from corpus import C  # noqa

out = Path(sys.argv[1])
only = set(sys.argv[2].split(",")) if len(sys.argv) > 2 else None


def judge(rec, e):
    probs = []
    low = rec["reply"].lower()
    tools = [t for t in rec["tools"]]
    if e.get("tool") and e["tool"] not in tools:
        probs.append(f"tool {tools} != {e['tool']}")
    if e.get("notool") and tools:
        probs.append(f"unexpected tools {tools}")
    for h in e.get("has", []):
        if h.lower() not in low:
            probs.append(f"missing '{h}'")
    for h in e.get("lead", []):
        if h.lower() not in low[:80]:
            probs.append(f"'{h}' not leading")
    if e.get("card") and e["card"] not in rec["cards"]:
        probs.append(f"card {rec['cards']} lacks {e['card']}")
    if not rec["reply"]:
        probs.append("empty reply")
    if re.search(r"[.!?]\s*[.!?]|\.\.(?!\.)|,\.|\s\.", rec["reply"]):
        probs.append("punctuation")
    if re.search(r"didn't work|internal error|Something went wrong|web access is switched off|can't do that|"
                 r"unavailable right now|isn.t responding|rate limit|a lot in the last minute|local://", rec["reply"].replace("so I can't do that here", "")):
        probs.append("error-ish")
    return probs


with TestClient(app) as c, out.open("w", encoding="utf-8") as f:
    n = 0
    for domain, turns in C:
        if only and domain not in only:
            continue
        from aria.orchestration import policy as _pol
        _pol.rate.calls.clear()
        s = c.post("/v1/sessions", json={"surface": "qa"}).json()
        with c.websocket_connect(s["wsUrl"]) as ws:
            for u, e in turns:
                t0 = time.time()
                tid = c.post(f"/v1/sessions/{s['sessionId']}/text", json={"text": u, "modality": "voice"}).json()["turnId"]
                evs = []
                while True:
                    ev = ws.receive_json()
                    evs.append(ev)
                    if ev["t"] == "turn.end" and ev.get("turnId") == tid:
                        break
                rec = {"domain": domain, "u": u, "ms": round((time.time() - t0) * 1000),
                       "agent": next((x["agentId"] for x in evs if x["t"] == "agent"), None),
                       "tools": [x["tool"] for x in evs if x["t"] == "tool.start"],
                       "args": [x.get("args") for x in evs if x["t"] == "tool.start"],
                       "toolend": [x.get("summary") for x in evs if x["t"] == "tool.end"],
                       "reply": "".join(x["delta"] for x in evs if x["t"] == "llm.token").strip(),
                       "cards": [x["card"]["kind"] for x in evs if x["t"] == "card"],
                       "errors": [x.get("message") for x in evs if x["t"] == "error"]}
                rec["problems"] = judge(rec, e)
                rec["pass"] = not rec["problems"]
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                f.flush()
                n += 1
                print(("OK  " if rec["pass"] else "FAIL"), domain, "|", u[:50], "|", rec["agent"], rec["tools"], rec["ms"], "ms |",
                      rec["reply"][:160].replace("\n", " "), "|", "; ".join(rec["problems"]), flush=True)
    print("TOTAL", n)
