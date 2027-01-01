"""Strip model reasoning from a streamed reply.

Open-weight models served through OpenAI-compatible endpoints (DeepSeek-R1, QwQ, Qwen3 and friends) often write
their chain of thought inline, wrapped in <think>…</think>, <thinking>…</thinking> or <reasoning>…</reasoning>.
None of that may be spoken or shown. ThinkFilter is fed the stream chunk by chunk and returns only the visible
text. A tag can be split across chunks ("<thi" + "nk>"), so a short tail that might be the start of a tag is held
back until the next chunk decides it. A block still open when the stream ends is dropped."""
from __future__ import annotations

import re

NAMES = ("thinking", "think", "reasoning")
_TAG = re.compile(r"<(/?)(thinking|think|reasoning)\s*>", re.IGNORECASE)
_PARTIAL = re.compile(r"</?([A-Za-z]*)(\s*)$")
_MAX_TAG = 24          # longest tag we would ever hold back ("</reasoning   >")


def _could_be_tag(tail: str) -> bool:
    m = _PARTIAL.fullmatch(tail)
    if not m or len(tail) > _MAX_TAG:
        return False
    name = m.group(1).lower()
    if m.group(2):                       # "<think   " — only a complete name may be followed by spaces
        return name in NAMES
    return any(n.startswith(name) for n in NAMES)


class ThinkFilter:
    def __init__(self) -> None:
        self._buf = ""
        self._open: str | None = None    # name of the open reasoning tag
        self.hidden_chars = 0

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        self._buf += chunk
        out: list[str] = []
        while True:
            m = _TAG.search(self._buf)
            if self._open is None:
                if m is None:
                    break
                out.append(self._buf[:m.start()])
                if m.group(1):           # stray closing tag outside a block: drop it
                    pass
                else:
                    self._open = m.group(2).lower()
                self._buf = self._buf[m.end():]
            else:
                # inside a block: look for its closing tag; other tags inside are part of the hidden text
                close = None
                for cm in _TAG.finditer(self._buf):
                    if cm.group(1) and cm.group(2).lower() == self._open:
                        close = cm
                        break
                if close is None:
                    break
                self.hidden_chars += close.start()
                self._buf = self._buf[close.end():]
                self._open = None
        # hold back a tail that might be the beginning of a tag
        lt = self._buf.rfind("<")
        keep = self._buf[lt:] if lt != -1 and _could_be_tag(self._buf[lt:]) else ""
        emit = self._buf[:len(self._buf) - len(keep)]
        self._buf = keep
        if self._open is None:
            out.append(emit)
        else:
            self.hidden_chars += len(emit)
        return "".join(out)

    def flush(self) -> str:
        rest, self._buf = self._buf, ""
        if self._open is not None:       # unclosed reasoning at end of stream: drop it
            self.hidden_chars += len(rest)
            self._open = None
            return ""
        return rest


def strip_reasoning(text: str) -> str:
    """One-shot convenience: the visible part of a complete text."""
    f = ThinkFilter()
    return f.feed(text) + f.flush()
