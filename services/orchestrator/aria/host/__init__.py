"""Host desktop awareness (package desktop-apps-windows): running apps, window matching and window management.

All OS access goes through `aria.host.win32.get_api()`, a small replaceable object — tests inject a fake table,
non-Windows hosts get a NullApi that sees no windows and changes nothing."""
from .win32 import HostApi, NullApi, ProcStats, WindowInfo, get_api, set_api

__all__ = ["HostApi", "NullApi", "ProcStats", "WindowInfo", "get_api", "set_api"]
