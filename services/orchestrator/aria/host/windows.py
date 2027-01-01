"""Window management on top of the HostApi: focus, minimise/maximise/restore, snap to half the monitor's work area,
"show desktop", and placement snapshots so every move can be undone exactly."""
from __future__ import annotations

from typing import Any

from .win32 import HostApi, WindowInfo, get_api

ACTIONS = ("focus", "minimize", "maximize", "restore", "snap_left", "snap_right", "minimize_all")


def get_placement(hwnd: int, api: HostApi | None = None) -> dict[str, Any] | None:
    api = api or get_api()
    try:
        return api.get_placement(hwnd)
    except Exception:
        return None


def set_placement(hwnd: int, placement: dict[str, Any], api: HostApi | None = None) -> bool:
    api = api or get_api()
    if not isinstance(placement, dict) or not api.is_window(hwnd):
        return False
    try:
        return bool(api.set_placement(hwnd, placement))
    except Exception:
        return False


def focus(hwnd: int, api: HostApi | None = None) -> bool:
    """Restore if minimised, then bring to the front (the HostApi handles Windows' foreground-lock workaround)."""
    api = api or get_api()
    if not api.is_window(hwnd):
        return False
    try:
        return bool(api.focus(hwnd))
    except Exception:
        return False


def minimize(hwnd: int, api: HostApi | None = None) -> bool:
    api = api or get_api()
    return api.is_window(hwnd) and bool(api.show(hwnd, "minimize"))


def maximize(hwnd: int, api: HostApi | None = None) -> bool:
    api = api or get_api()
    return api.is_window(hwnd) and bool(api.show(hwnd, "maximize"))


def restore(hwnd: int, api: HostApi | None = None) -> bool:
    api = api or get_api()
    return api.is_window(hwnd) and bool(api.show(hwnd, "restore"))


def half_rect(area: tuple[int, int, int, int], side: str) -> tuple[int, int, int, int]:
    """(x, y, w, h) of the left/right half of a work area (l, t, r, b)."""
    left, top, right, bottom = area
    width = (right - left) // 2
    x = left if side == "left" else left + width
    w = width if side == "left" else (right - left) - width
    return x, top, w, bottom - top


def snap(hwnd: int, side: str, api: HostApi | None = None) -> bool:
    api = api or get_api()
    if side not in {"left", "right"} or not api.is_window(hwnd):
        return False
    area = api.work_area(hwnd)
    if not area:
        return False
    api.show(hwnd, "restore")         # a maximised window ignores MoveWindow until restored
    return bool(api.move(hwnd, *half_rect(area, side)))


def snap_left(hwnd: int, api: HostApi | None = None) -> bool:
    return snap(hwnd, "left", api)


def snap_right(hwnd: int, api: HostApi | None = None) -> bool:
    return snap(hwnd, "right", api)


def minimize_all(windows: list[WindowInfo], api: HostApi | None = None) -> list[dict[str, Any]]:
    """Minimise each given window (callers pass the list without AYRA, so she stays visible). Returns the undo
    snapshots [{hwnd, placement}] for the windows that actually moved."""
    api = api or get_api()
    undo: list[dict[str, Any]] = []
    for w in windows:
        if w.minimized:
            continue
        before = get_placement(w.hwnd, api)
        if before is not None and minimize(w.hwnd, api):
            undo.append({"hwnd": w.hwnd, "placement": before})
    return undo


def apply(action: str, hwnd: int, api: HostApi | None = None) -> bool:
    api = api or get_api()
    fn = {"focus": focus, "minimize": minimize, "maximize": maximize, "restore": restore,
          "snap_left": snap_left, "snap_right": snap_right}.get(action)
    return bool(fn and fn(hwnd, api))
