"""Host health: "how is my PC doing?" — live CPU, memory, disk, battery, GPU and the heaviest apps.

Read-only (tier 0). Numbers come from the shared host sampler (aria.telemetry.hostmetrics), so asking twice in a row
costs nothing and the Deck panel, alerts and this tool always agree."""
from __future__ import annotations

import asyncio
import re
from typing import Any

from ...telemetry import hostmetrics
from .base import ToolContext, ToolResult, tool

_EXE = re.compile(r"\.(exe|bin|app)$", re.I)
FRIENDLY = {"msedge": "Edge", "chrome": "Chrome", "firefox": "Firefox", "code": "VS Code", "explorer": "File Explorer",
            "teams": "Teams", "ms-teams": "Teams", "msteams": "Teams", "winword": "Word", "excel": "Excel",
            "powerpnt": "PowerPoint", "outlook": "Outlook", "olk": "Outlook", "spotify": "Spotify",
            "discord": "Discord", "slack": "Slack", "python": "Python", "pythonw": "Python", "node": "Node.js",
            "java": "Java", "javaw": "Java", "memcompression": "Memory compression", "vmmem": "WSL / virtual machine",
            "vmmemwsl": "WSL", "dwm": "Desktop window manager", "searchhost": "Windows Search",
            "msmpeng": "Defender antivirus", "steam": "Steam", "obs64": "OBS", "zoom": "Zoom", "whatsapp": "WhatsApp",
            "brave": "Brave", "opera": "Opera", "notepad": "Notepad", "idea64": "IntelliJ", "pycharm64": "PyCharm"}


def friendly_name(proc: str) -> str:
    base = _EXE.sub("", (proc or "").strip())
    if not base:
        return "an unknown app"
    return FRIENDLY.get(base.lower(), base[:1].upper() + base[1:])


def fmt_gb(n: float | None) -> str:
    if n is None:
        return "?"
    gb = n / 1024 ** 3
    return f"{gb:.0f} GB" if gb >= 10 or abs(gb - round(gb)) < 0.05 else f"{gb:.1f} GB"


def _p(v: float | None) -> str:
    return f"{round(v):d}%"


def spoken_summary(s: dict[str, Any] | None) -> str:
    """One or two short sentences a voice can say: the vital signs, then the heaviest app."""
    if not s or (s.get("cpuPct") is None and s.get("ramPct") is None):
        return "I can't read this computer's health from here."
    bits: list[str] = []
    if s.get("cpuPct") is not None:
        bits.append(f"CPU {_p(s['cpuPct'])}")
    if s.get("ramPct") is not None:
        total = s.get("ramTotalBytes")
        bits.append(f"memory {_p(s['ramPct'])}" + (f" of {fmt_gb(total)}" if total else ""))
    if s.get("diskPct") is not None:
        drive = str(s.get("diskPath") or "").rstrip("\\/") or "disk"
        bits.append(f"{drive} drive {_p(s['diskPct'])} full")
    if s.get("gpuUtilPct") is not None:
        g = f"GPU {_p(s['gpuUtilPct'])}"
        if s.get("gpuTempC") is not None:
            g += f" at {round(s['gpuTempC'])}°C"
        bits.append(g)
    if s.get("batteryPct") is not None:
        bits.append(f"battery {_p(s['batteryPct'])}" + (", charging" if s.get("batteryPlugged") else ""))
    text = ", ".join(bits)
    text = text[:1].upper() + text[1:] + "."
    top_mem = (s.get("topMem") or [None])[0]
    top_cpu = (s.get("topCpu") or [None])[0]
    if top_cpu and (top_cpu.get("cpuPct") or 0) >= 15 and (not top_mem or top_cpu["name"] != top_mem["name"]):
        text += f" {friendly_name(top_cpu['name'])} is using the most CPU"
        text += f", and {friendly_name(top_mem['name'])} the most memory." if top_mem else "."
    elif top_mem:
        text = text[:-1] + f"; {friendly_name(top_mem['name'])} uses the most memory."
    return text


def _verdict(s: dict[str, Any]) -> str:
    hot = [k for k, lim in (("cpuPct", 85), ("ramPct", 90), ("diskPct", 95)) if (s.get(k) or 0) >= lim]
    if s.get("batteryPct") is not None and not s.get("batteryPlugged") and s["batteryPct"] <= 15:
        hot.append("batteryPct")
    return "strained" if hot else "healthy"


@tool("system.health")
async def system_health(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    sampler = hostmetrics.get_sampler()
    snap = await asyncio.to_thread(sampler.snapshot)
    if not snap or (snap.get("cpuPct") is None and snap.get("ramPct") is None):
        return ToolResult(summary="I can't read this computer's health from here — the host metrics aren't available.",
                          data={"available": False})
    data = {k: v for k, v in snap.items() if args.get("include_processes", True) or k not in {"topCpu", "topMem"}}
    data["available"] = True
    data["verdict"] = _verdict(snap)
    return ToolResult(summary=spoken_summary(snap), data=data)
