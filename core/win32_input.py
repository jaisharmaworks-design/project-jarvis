"""Win32 low-level input, process, clipboard, and system primitives.

Pure Win32 ``SendInput`` and direct process execution (no shell invocation).
Designed for Windows 11 ARM64/x64 with Per-Monitor DPI Awareness v2 and 64-bit
``INPUT`` structs.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import fnmatch
import math
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from typing import Any, Callable

try:
    import psutil
except Exception:  # pragma: no cover
    psutil = None


_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Protected processes that JARVIS must NEVER terminate via close_app()
PROTECTED_PROCESSES = frozenset(
    {
        "pythonw.exe",
        "python.exe",
        "electron.exe",
        "explorer.exe",
        "csrss.exe",
        "dwm.exe",
        "wininit.exe",
        "lsass.exe",
        "services.exe",
        "smss.exe",
        "winlogon.exe",
    }
)

TERMINAL_PROCESSES = frozenset(
    {
        "windowsterminal.exe",
        "cmd.exe",
        "powershell.exe",
        "pwsh.exe",
        "conhost.exe",
        "mintty.exe",
        "alacritty.exe",
        "wezterm-gui.exe",
    }
)

# ============================================================================
# Win32 Constants & 64-bit INPUT Structs (sizeof(INPUT) == 40 on Win64/ARM64)
# ============================================================================
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
INPUT_HARDWARE = 2

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

WHEEL_DELTA = 120

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
SM_CXSCREEN = 0
SM_CYSCREEN = 1

CF_UNICODETEXT = 13
# GDI / non-HGLOBAL formats to skip during raw memory clipboard snapshots
_NON_HGLOBAL_CLIPBOARD_FORMATS = frozenset({2, 3, 9, 14, 0x0082, 0x0083, 0x008E})
GMEM_MOVEABLE = 0x0002
GMEM_ZEROINIT = 0x0040


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wt.DWORD),
        ("wParamL", wt.WORD),
        ("wParamH", wt.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wt.DWORD),
        ("union", _INPUT_UNION),
    ]


if sys.platform == "win32" and ctypes.sizeof(ctypes.c_void_p) == 8:
    assert ctypes.sizeof(INPUT) == 40, f"Unexpected 64-bit INPUT size: {ctypes.sizeof(INPUT)}"


# Virtual-Key codes
_VK_MAP = {
    "backspace": 0x08,
    "back": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "shift": 0x10,
    "lshift": 0xA0,
    "rshift": 0xA1,
    "ctrl": 0x11,
    "control": 0x11,
    "lctrl": 0xA2,
    "rctrl": 0xA3,
    "alt": 0x12,
    "menu": 0x12,
    "lalt": 0xA4,
    "ralt": 0xA5,
    "pause": 0x13,
    "capslock": 0x14,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "printscreen": 0x2C,
    "prtsc": 0x2C,
    "insert": 0x2D,
    "ins": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "win": 0x5B,
    "lwin": 0x5B,
    "super": 0x5B,
    "rwin": 0x5C,
    "apps": 0x5D,
    "volumemute": 0xAD,
    "mute": 0xAD,
    "volumedown": 0xAE,
    "volumeup": 0xAF,
    "nexttrack": 0xB0,
    "prevtrack": 0xB1,
    "mediastop": 0xB2,
    "stop": 0xB2,
    "playpause": 0xB3,
    "plus": 0xBB,
    "equal": 0xBB,
    "comma": 0xBC,
    "minus": 0xBD,
    "period": 0xBE,
    "slash": 0xBF,
    "grave": 0xC0,
    "semicolon": 0xBA,
    "quote": 0xDE,
    "lbracket": 0xDB,
    "backslash": 0xDC,
    "rbracket": 0xDD,
}
for _i in range(1, 25):
    _VK_MAP[f"f{_i}"] = 0x6F + _i
for _ch in "abcdefghijklmnopqrstuvwxyz":
    _VK_MAP[_ch] = ord(_ch.upper())
for _d in "0123456789":
    _VK_MAP[_d] = ord(_d)

_EXTENDED_VKS = frozenset(
    {
        0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,
        0x2C, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D,
        0xA3, 0xA5, 0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB2, 0xB3,
    }
)

# ============================================================================
# Win32 DLL bindings & Cursor Suppression Window State
# ============================================================================
_user32 = None
_kernel32 = None
_shcore = None
_powrprof = None
_dpi_configured = False

_cursor_lock = threading.Lock()
_expected_cursor_pos: tuple[int, int] | None = None
_cursor_suppress_until: float = 0.0
_DEFAULT_SUPPRESS_SEC = 0.080


def _get_user32():
    global _user32
    if _user32 is None and sys.platform == "win32":
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        u.SendInput.restype = wt.UINT
        u.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
        u.GetCursorPos.restype = wt.BOOL
        u.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        u.SetCursorPos.restype = wt.BOOL
        u.GetSystemMetrics.argtypes = [ctypes.c_int]
        u.GetSystemMetrics.restype = ctypes.c_int
        u.GetForegroundWindow.argtypes = []
        u.GetForegroundWindow.restype = wt.HWND
        u.GetWindowTextLengthW.argtypes = [wt.HWND]
        u.GetWindowTextLengthW.restype = ctypes.c_int
        u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        u.GetWindowTextW.restype = ctypes.c_int
        u.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        u.GetWindowThreadProcessId.restype = wt.DWORD
        u.OpenClipboard.argtypes = [wt.HWND]
        u.OpenClipboard.restype = wt.BOOL
        u.CloseClipboard.argtypes = []
        u.CloseClipboard.restype = wt.BOOL
        u.EmptyClipboard.argtypes = []
        u.EmptyClipboard.restype = wt.BOOL
        u.EnumClipboardFormats.argtypes = [wt.UINT]
        u.EnumClipboardFormats.restype = wt.UINT
        u.GetClipboardData.argtypes = [wt.UINT]
        u.GetClipboardData.restype = wt.HANDLE
        u.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
        u.SetClipboardData.restype = wt.HANDLE
        u.IsClipboardFormatAvailable.argtypes = [wt.UINT]
        u.IsClipboardFormatAvailable.restype = wt.BOOL
        u.LockWorkStation.argtypes = []
        u.LockWorkStation.restype = wt.BOOL
        if hasattr(u, "SetProcessDpiAwarenessContext"):
            u.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            u.SetProcessDpiAwarenessContext.restype = wt.BOOL
        _user32 = u
    return _user32


def _get_kernel32():
    global _kernel32
    if _kernel32 is None and sys.platform == "win32":
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
        k.GlobalAlloc.restype = wt.HGLOBAL
        k.GlobalFree.argtypes = [wt.HGLOBAL]
        k.GlobalFree.restype = wt.HGLOBAL
        k.GlobalLock.argtypes = [wt.HGLOBAL]
        k.GlobalLock.restype = ctypes.c_void_p
        k.GlobalUnlock.argtypes = [wt.HGLOBAL]
        k.GlobalUnlock.restype = wt.BOOL
        k.GlobalSize.argtypes = [wt.HGLOBAL]
        k.GlobalSize.restype = ctypes.c_size_t
        _kernel32 = k
    return _kernel32


def ensure_dpi_aware() -> bool:
    """Enable Per-Monitor DPI Awareness v2 on Windows 10/11 (safe on older builds)."""
    global _dpi_configured, _shcore
    if sys.platform != "win32":
        return False
    if _dpi_configured:
        return True
    u = _get_user32()
    # 1. Per-Monitor v2 via SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4)
    try:
        if hasattr(u, "SetProcessDpiAwarenessContext"):
            u.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            u.SetProcessDpiAwarenessContext.restype = wt.BOOL
            if u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                _dpi_configured = True
                return True
            # Note: returns False with ERROR_ACCESS_DENIED (5) if already set via manifest/earlier call
            err = ctypes.get_last_error()
            if err == 5:
                _dpi_configured = True
                return True
    except Exception:
        pass
    # 2. Fallback: shcore.SetProcessDpiAwareness(PROCESS_PER_MONITOR_DPI_AWARE = 2)
    try:
        if _shcore is None:
            _shcore = ctypes.WinDLL("shcore", use_last_error=True)
            _shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
            _shcore.SetProcessDpiAwareness.restype = ctypes.c_long
        hr = _shcore.SetProcessDpiAwareness(2)
        if hr in (0, -2147024891):  # S_OK or E_ACCESSDENIED (already set)
            _dpi_configured = True
            return True
    except Exception:
        pass
    # 3. Legacy fallback: user32.SetProcessDPIAware()
    try:
        if hasattr(u, "SetProcessDPIAware") and u.SetProcessDPIAware():
            _dpi_configured = True
            return True
    except Exception:
        pass
    return False


def set_expected_cursor(x: int, y: int, duration_s: float = _DEFAULT_SUPPRESS_SEC) -> None:
    """Record JARVIS's expected cursor position & 80 ms suppression window."""
    global _expected_cursor_pos, _cursor_suppress_until
    with _cursor_lock:
        _expected_cursor_pos = (int(x), int(y))
        _cursor_suppress_until = time.monotonic() + max(0.0, float(duration_s))


def get_suppression_state() -> tuple[tuple[int, int] | None, bool]:
    """Return ``(expected_pos, in_suppression_window)``."""
    with _cursor_lock:
        return _expected_cursor_pos, (time.monotonic() < _cursor_suppress_until)


def clear_expected_cursor() -> None:
    global _expected_cursor_pos, _cursor_suppress_until
    with _cursor_lock:
        _expected_cursor_pos = None
        _cursor_suppress_until = 0.0


def _send_inputs(inputs: list[INPUT]) -> int:
    if not inputs or sys.platform != "win32":
        return 0
    u = _get_user32()
    arr = (INPUT * len(inputs))(*inputs)
    return int(u.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)))


def get_cursor_pos() -> tuple[int, int]:
    """Return current physical cursor position ``(x, y)``."""
    if sys.platform != "win32":
        return (0, 0)
    ensure_dpi_aware()
    u = _get_user32()
    pt = wt.POINT()
    if u.GetCursorPos(ctypes.byref(pt)):
        return (int(pt.x), int(pt.y))
    return (0, 0)


def get_screen_size() -> tuple[int, int]:
    """Return primary monitor physical dimensions ``(width, height)``."""
    if sys.platform != "win32":
        return (1920, 1080)
    ensure_dpi_aware()
    u = _get_user32()
    w = int(u.GetSystemMetrics(SM_CXSCREEN)) or 1920
    h = int(u.GetSystemMetrics(SM_CYSCREEN)) or 1080
    return (w, h)


def move_cursor_physical(x: int, y: int) -> tuple[int, int]:
    """Move cursor to exact physical pixel ``(x, y)`` using ``SendInput``."""
    ensure_dpi_aware()
    tx, ty = int(round(x)), int(round(y))
    set_expected_cursor(tx, ty, _DEFAULT_SUPPRESS_SEC)
    if sys.platform != "win32":
        return (tx, ty)

    u = _get_user32()
    vx = int(u.GetSystemMetrics(SM_XVIRTUALSCREEN))
    vy = int(u.GetSystemMetrics(SM_YVIRTUALSCREEN))
    vw = max(1, int(u.GetSystemMetrics(SM_CXVIRTUALSCREEN)))
    vh = max(1, int(u.GetSystemMetrics(SM_CYVIRTUALSCREEN)))

    abs_x = int(round(((tx - vx) * 65535.0) / max(1, vw - 1)))
    abs_y = int(round(((ty - vy) * 65535.0) / max(1, vh - 1)))
    abs_x = max(0, min(65535, abs_x))
    abs_y = max(0, min(65535, abs_y))

    inp = INPUT(
        type=INPUT_MOUSE,
        union=_INPUT_UNION(
            mi=MOUSEINPUT(
                dx=abs_x,
                dy=abs_y,
                mouseData=0,
                dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                time=0,
                dwExtraInfo=0,
            )
        ),
    )
    _send_inputs([inp])
    # Verify placement (virtual-desktop integer scaling can be off by 1px on odd DPIs)
    cur_x, cur_y = get_cursor_pos()
    if abs(cur_x - tx) > 1 or abs(cur_y - ty) > 1:
        u.SetCursorPos(tx, ty)
        cur_x, cur_y = get_cursor_pos()
    set_expected_cursor(cur_x, cur_y, _DEFAULT_SUPPRESS_SEC)
    return (cur_x, cur_y)


def _send_mouse_abs_step(tx: int, ty: int) -> tuple[int, int]:
    """Single low-level SendInput absolute mouse move without double-read overhead."""
    ix, iy = int(round(tx)), int(round(ty))
    set_expected_cursor(ix, iy, 0.14)
    if sys.platform != "win32":
        return (ix, iy)
    u = _get_user32()
    vx = int(u.GetSystemMetrics(SM_XVIRTUALSCREEN))
    vy = int(u.GetSystemMetrics(SM_YVIRTUALSCREEN))
    vw = max(1, int(u.GetSystemMetrics(SM_CXVIRTUALSCREEN)))
    vh = max(1, int(u.GetSystemMetrics(SM_CYVIRTUALSCREEN)))
    abs_x = max(0, min(65535, int(round(((ix - vx) * 65535.0) / max(1, vw - 1)))))
    abs_y = max(0, min(65535, int(round(((iy - vy) * 65535.0) / max(1, vh - 1)))))
    inp = INPUT(
        type=INPUT_MOUSE,
        union=_INPUT_UNION(
            mi=MOUSEINPUT(
                dx=abs_x,
                dy=abs_y,
                mouseData=0,
                dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                time=0,
                dwExtraInfo=0,
            )
        ),
    )
    _send_inputs([inp])
    return (ix, iy)


def _minimum_jerk_ease(t: float) -> float:
    """Human-like quintic minimum-jerk easing curve (smooth start & settle)."""
    u = max(0.0, min(1.0, float(t)))
    return u * u * u * (10.0 + u * (-15.0 + 6.0 * u))


def _mouse_button_flags(button: str = "left") -> tuple[int, int, str]:
    btn = (button or "left").strip().lower()
    if btn == "right":
        return (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, "right")
    if btn == "middle":
        return (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, "middle")
    return (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, "left")


def mouse_down_physical(button: str = "left") -> str:
    """Press and hold the specified mouse button via SendInput."""
    ensure_dpi_aware()
    down_flag, _, norm_btn = _mouse_button_flags(button)
    if sys.platform == "win32":
        pos = get_cursor_pos()
        set_expected_cursor(pos[0], pos[1], 0.14)
        _send_inputs([INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=MOUSEINPUT(0, 0, 0, down_flag, 0, 0)))])
    return norm_btn


def mouse_up_physical(button: str = "left") -> str:
    """Release the specified mouse button via SendInput."""
    ensure_dpi_aware()
    _, up_flag, norm_btn = _mouse_button_flags(button)
    if sys.platform == "win32":
        pos = get_cursor_pos()
        set_expected_cursor(pos[0], pos[1], _DEFAULT_SUPPRESS_SEC)
        _send_inputs([INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=MOUSEINPUT(0, 0, 0, up_flag, 0, 0)))])
    return norm_btn


def move_cursor_human(
    x: int,
    y: int,
    duration_s: float | None = None,
    natural_arc: bool = True,
    abort_fn: Callable[[], bool] | None = None,
    on_step: Callable[[int, int], None] | None = None,
) -> tuple[int, int]:
    """Glide the real OS cursor along a brisk, human-like minimum-jerk trajectory.

    Updates ``set_expected_cursor`` on every step (~125 Hz) so JARVIS's own
    smooth motion never trips the physical mouse-takeover guard.
    """
    ensure_dpi_aware()
    tx, ty = int(round(x)), int(round(y))
    sx, sy = get_cursor_pos()
    dx, dy = tx - sx, ty - sy
    dist = math.hypot(dx, dy)

    if dist < 2.0:
        actual = move_cursor_physical(tx, ty)
        if on_step is not None:
            on_step(actual[0], actual[1])
        return actual

    if duration_s is None:
        # Brisk human touchpad speed: ~100 ms short hop, ~235 ms for 500 px, max 380 ms across screen
        dur = max(0.10, min(0.38, 0.08 + dist / 3200.0))
    else:
        dur = max(0.04, min(1.5, float(duration_s)))

    # Subtle perpendicular quadratic Bezier bow for natural non-robotic glides
    arc_mag = min(22.0, dist * 0.045) if (natural_arc and dist > 45.0) else 0.0
    if arc_mag > 0.0:
        inv_d = 1.0 / dist
        nx_perp, ny_perp = -dy * inv_d, dx * inv_d
        ctrl_x = (sx + tx) * 0.5 + nx_perp * arc_mag
        ctrl_y = (sy + ty) * 0.5 + ny_perp * arc_mag
    else:
        ctrl_x = (sx + tx) * 0.5
        ctrl_y = (sy + ty) * 0.5

    step_dt = 0.008  # ~125 Hz OS pointer updates
    steps = max(4, int(round(dur / step_dt)))
    t0 = time.perf_counter()
    last_cb_ts = 0.0
    cur_x, cur_y = sx, sy

    for i in range(1, steps + 1):
        if abort_fn is not None and abort_fn():
            return (cur_x, cur_y)
        p = _minimum_jerk_ease(i / steps)
        omp = 1.0 - p
        px = omp * omp * sx + 2.0 * omp * p * ctrl_x + p * p * tx
        py = omp * omp * sy + 2.0 * omp * p * ctrl_y + p * p * ty
        cur_x, cur_y = _send_mouse_abs_step(int(round(px)), int(round(py)))
        now = time.perf_counter()
        if on_step is not None and (i == steps or (now - last_cb_ts) >= 0.016):
            last_cb_ts = now
            try:
                on_step(cur_x, cur_y)
            except Exception:
                pass
        target_t = t0 + (dur * (i / steps))
        rem = target_t - now
        if rem > 0.0:
            time.sleep(rem)

    actual = move_cursor_physical(tx, ty)
    if on_step is not None:
        try:
            on_step(actual[0], actual[1])
        except Exception:
            pass
    return actual


def generate_shape_points(
    shape: str,
    cx: float,
    cy: float,
    rx: float,
    ry: float | None = None,
    x2: float | None = None,
    y2: float | None = None,
    segments: int = 72,
) -> tuple[list[tuple[int, int]], bool]:
    """Generate physical-pixel polyline points for common 2D shapes.

    Returns ``(points, is_closed)``.
    """
    kind = (shape or "circle").strip().lower()
    r_x = max(6.0, float(rx))
    r_y = max(6.0, float(ry if ry is not None else rx))

    if kind in ("circle", "round"):
        r = max(6.0, (r_x + r_y) * 0.5)
        n = max(36, int(segments))
        pts = [
            (int(round(cx + r * math.cos(2.0 * math.pi * i / n))), int(round(cy + r * math.sin(2.0 * math.pi * i / n))))
            for i in range(n + 1)
        ]
        return (pts, True)

    if kind in ("oval", "ellipse"):
        n = max(36, int(segments))
        pts = [
            (int(round(cx + r_x * math.cos(2.0 * math.pi * i / n))), int(round(cy + r_y * math.sin(2.0 * math.pi * i / n))))
            for i in range(n + 1)
        ]
        return (pts, True)

    if kind == "square":
        r = max(6.0, (r_x + r_y) * 0.5)
        return (
            [
                (int(round(cx - r)), int(round(cy - r))),
                (int(round(cx + r)), int(round(cy - r))),
                (int(round(cx + r)), int(round(cy + r))),
                (int(round(cx - r)), int(round(cy + r))),
                (int(round(cx - r)), int(round(cy - r))),
            ],
            True,
        )

    if kind in ("rectangle", "rect", "box"):
        return (
            [
                (int(round(cx - r_x)), int(round(cy - r_y))),
                (int(round(cx + r_x)), int(round(cy - r_y))),
                (int(round(cx + r_x)), int(round(cy + r_y))),
                (int(round(cx - r_x)), int(round(cy + r_y))),
                (int(round(cx - r_x)), int(round(cy - r_y))),
            ],
            True,
        )

    if kind == "triangle":
        return (
            [
                (int(round(cx)), int(round(cy - r_y))),
                (int(round(cx + r_x)), int(round(cy + r_y))),
                (int(round(cx - r_x)), int(round(cy + r_y))),
                (int(round(cx)), int(round(cy - r_y))),
            ],
            True,
        )

    if kind == "star":
        outer = max(10.0, (r_x + r_y) * 0.5)
        inner = outer * 0.42
        pts: list[tuple[int, int]] = []
        for i in range(11):
            ang = -math.pi * 0.5 + i * (math.pi / 5.0)
            rad = outer if (i % 2 == 0) else inner
            pts.append((int(round(cx + rad * math.cos(ang))), int(round(cy + rad * math.sin(ang)))))
        return (pts, True)

    if kind == "heart":
        scale_x = r_x / 16.0
        scale_y = r_y / 14.5
        n = max(48, int(segments))
        pts = []
        for i in range(n + 1):
            t = (2.0 * math.pi * i) / n
            hx = 16.0 * (math.sin(t) ** 3)
            hy = -(13.0 * math.cos(t) - 5.0 * math.cos(2.0 * t) - 2.0 * math.cos(3.0 * t) - math.cos(4.0 * t))
            pts.append((int(round(cx + hx * scale_x)), int(round(cy + hy * scale_y))))
        return (pts, True)

    if kind == "line":
        ex = cx + r_x if x2 is None else float(x2)
        ey = cy if y2 is None else float(y2)
        return ([(int(round(cx)), int(round(cy))), (int(round(ex)), int(round(ey)))], False)

    if kind == "arrow":
        ex = cx + r_x if x2 is None else float(x2)
        ey = cy if y2 is None else float(y2)
        ang = math.atan2(ey - cy, ex - cx)
        head_len = max(14.0, min(36.0, math.hypot(ex - cx, ey - cy) * 0.22))
        wing1 = (int(round(ex - head_len * math.cos(ang - 0.5))), int(round(ey - head_len * math.sin(ang - 0.5))))
        wing2 = (int(round(ex - head_len * math.cos(ang + 0.5))), int(round(ey - head_len * math.sin(ang + 0.5))))
        end_pt = (int(round(ex)), int(round(ey)))
        return ([(int(round(cx)), int(round(cy))), end_pt, wing1, end_pt, wing2], False)

    # Default fallback: circle
    return generate_shape_points("circle", cx, cy, r_x, r_y, segments=segments)


def _resample_polyline(points: list[tuple[int, int]], total_samples: int) -> list[tuple[int, int]]:
    """Resample a polyline evenly by arc length for smooth, even brush strokes."""
    if len(points) < 2:
        return list(points)
    cum = [0.0]
    for i in range(1, len(points)):
        d = math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1])
        cum.append(cum[-1] + d)
    total_len = cum[-1]
    if total_len < 1.0:
        return [points[0], points[-1]]

    n = max(4, int(total_samples))
    out: list[tuple[int, int]] = []
    seg = 0
    for i in range(n + 1):
        target_d = total_len * (i / n)
        while seg < len(cum) - 2 and cum[seg + 1] < target_d:
            seg += 1
        seg_len = cum[seg + 1] - cum[seg]
        if seg_len <= 1e-6:
            out.append(points[seg])
        else:
            frac = max(0.0, min(1.0, (target_d - cum[seg]) / seg_len))
            px = points[seg][0] + frac * (points[seg + 1][0] - points[seg][0])
            py = points[seg][1] + frac * (points[seg + 1][1] - points[seg][1])
            out.append((int(round(px)), int(round(py))))
    return out


def drag_physical(
    start_x: int,
    start_y: int,
    end_x: int,
    end_y: int,
    button: str = "left",
    duration_s: float | None = None,
    abort_fn: Callable[[], bool] | None = None,
    on_step: Callable[[int, int], None] | None = None,
) -> tuple[int, int]:
    """Smoothly glide to ``(start_x, start_y)``, hold button, drag straight to ``(end_x, end_y)``, and always release."""
    return draw_path_physical(
        [(int(round(start_x)), int(round(start_y))), (int(round(end_x)), int(round(end_y)))],
        button=button,
        duration_s=duration_s,
        closed=False,
        abort_fn=abort_fn,
        on_step=on_step,
    )


def draw_path_physical(
    points: list[tuple[int, int]],
    button: str = "left",
    duration_s: float | None = None,
    closed: bool = False,
    abort_fn: Callable[[], bool] | None = None,
    on_step: Callable[[int, int], None] | None = None,
) -> tuple[int, int]:
    """Trace a polyline smoothly with the mouse button held down.

    Always emits ``mouse_up`` inside ``finally:`` even on abort or error so the
    OS mouse button can never remain stuck down.
    """
    ensure_dpi_aware()
    pts = [(int(round(p[0])), int(round(p[1]))) for p in points if p is not None and len(p) >= 2]
    if not pts:
        return get_cursor_pos()
    if closed and len(pts) >= 2 and pts[0] != pts[-1]:
        pts.append(pts[0])
    if len(pts) == 1:
        return move_cursor_human(pts[0][0], pts[0][1], abort_fn=abort_fn, on_step=on_step)

    # 1. Smoothly glide to stroke start before pressing button down
    sx, sy = move_cursor_human(pts[0][0], pts[0][1], natural_arc=True, abort_fn=abort_fn, on_step=on_step)
    if abort_fn is not None and abort_fn():
        return (sx, sy)
    time.sleep(0.025)  # Let Paint/canvas register cursor hover before mouse down

    total_len = sum(math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]) for i in range(1, len(pts)))
    if duration_s is None:
        dur = max(0.28, min(1.35, 0.22 + total_len / 1450.0))
    else:
        dur = max(0.10, min(4.0, float(duration_s)))

    samples = max(24, min(220, int(round(dur / 0.008))))
    sampled = _resample_polyline(pts, samples)

    cur_x, cur_y = sx, sy
    pressed = False
    try:
        mouse_down_physical(button)
        pressed = True
        time.sleep(0.020)  # Ensure app registers button press at exact start pixel
        t0 = time.perf_counter()
        last_cb_ts = 0.0
        n = len(sampled) - 1
        for i in range(1, len(sampled)):
            if abort_fn is not None and abort_fn():
                break
            tx, ty = sampled[i]
            cur_x, cur_y = _send_mouse_abs_step(tx, ty)
            now = time.perf_counter()
            if on_step is not None and (i == n or (now - last_cb_ts) >= 0.016):
                last_cb_ts = now
                try:
                    on_step(cur_x, cur_y)
                except Exception:
                    pass
            target_t = t0 + (dur * (i / max(1, n)))
            rem = target_t - now
            if rem > 0.0:
                time.sleep(rem)
        time.sleep(0.025)  # Ensure final stroke segment settles before release
    finally:
        if pressed:
            mouse_up_physical(button)
    return (cur_x, cur_y)


def click_physical(
    x: int | None = None,
    y: int | None = None,
    button: str = "left",
    clicks: int = 1,
    smooth: bool = True,
    abort_fn: Callable[[], bool] | None = None,
    on_step: Callable[[int, int], None] | None = None,
) -> tuple[int, int]:
    """Click mouse button at optional physical coordinates ``(x, y)``."""
    ensure_dpi_aware()
    if x is not None and y is not None:
        if smooth:
            pos = move_cursor_human(int(x), int(y), abort_fn=abort_fn, on_step=on_step)
            if abort_fn is not None and abort_fn():
                return pos
            time.sleep(0.018)
        else:
            pos = move_cursor_physical(int(x), int(y))
    else:
        pos = get_cursor_pos()
        set_expected_cursor(pos[0], pos[1], _DEFAULT_SUPPRESS_SEC)

    btn = (button or "left").strip().lower()
    count = max(1, int(clicks or 1))
    if btn == "double":
        btn = "left"
        count = max(2, count)

    if btn == "right":
        down_flag, up_flag = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
    elif btn == "middle":
        down_flag, up_flag = MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
    else:
        down_flag, up_flag = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP

    if sys.platform == "win32":
        events: list[INPUT] = []
        for _ in range(count):
            events.append(
                INPUT(
                    type=INPUT_MOUSE,
                    union=_INPUT_UNION(mi=MOUSEINPUT(0, 0, 0, down_flag, 0, 0)),
                )
            )
            events.append(
                INPUT(
                    type=INPUT_MOUSE,
                    union=_INPUT_UNION(mi=MOUSEINPUT(0, 0, 0, up_flag, 0, 0)),
                )
            )
        _send_inputs(events)
        set_expected_cursor(pos[0], pos[1], _DEFAULT_SUPPRESS_SEC)
    return pos


def scroll_physical(amount: int) -> int:
    """Scroll mouse wheel vertically (positive=up, negative=down)."""
    ensure_dpi_aware()
    amt = int(amount or 0)
    if amt == 0:
        return 0
    # Accept small notch counts (e.g. 3 / -5) or raw wheel deltas
    delta = amt * WHEEL_DELTA if abs(amt) < 60 else amt
    if sys.platform == "win32":
        inp = INPUT(
            type=INPUT_MOUSE,
            union=_INPUT_UNION(
                mi=MOUSEINPUT(
                    dx=0,
                    dy=0,
                    mouseData=ctypes.c_uint32(delta).value,
                    dwFlags=MOUSEEVENTF_WHEEL,
                    time=0,
                    dwExtraInfo=0,
                )
            ),
        )
        _send_inputs([inp])
    return amt


def _make_vk_input(vk: int, key_up: bool = False) -> INPUT:
    flags = KEYEVENTF_KEYUP if key_up else 0
    if vk in _EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    return INPUT(
        type=INPUT_KEYBOARD,
        union=_INPUT_UNION(ki=KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)),
    )


def _resolve_vk(token: str) -> int | None:
    t = token.strip().lower()
    if t in _VK_MAP:
        return _VK_MAP[t]
    if len(t) == 1:
        u = _get_user32()
        if u is not None and hasattr(u, "VkKeyScanW"):
            vk_res = ctypes.c_short(u.VkKeyScanW(ord(t))).value
            if vk_res != -1:
                return vk_res & 0xFF
    return None


def press_key_combo(combo: str) -> bool:
    """Simulate a single key or ``+``-separated hotkey combo via ``SendInput``."""
    raw = (combo or "").strip()
    if not raw:
        return False
    parts = [p.strip() for p in raw.split("+") if p.strip()]
    if not parts:
        return False
    vks: list[int] = []
    for p in parts:
        vk = _resolve_vk(p)
        if vk is None:
            return False
        vks.append(vk)

    if sys.platform != "win32":
        return True

    inputs: list[INPUT] = [_make_vk_input(vk, key_up=False) for vk in vks]
    inputs.extend(_make_vk_input(vk, key_up=True) for vk in reversed(vks))
    sent = _send_inputs(inputs)
    return sent == len(inputs)


def _send_unicode_text(text: str) -> None:
    """Type text character-by-character using ``KEYEVENTF_UNICODE``."""
    if sys.platform != "win32" or not text:
        return
    inputs: list[INPUT] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\r":
            if i + 1 < n and text[i + 1] == "\n":
                i += 1
            inputs.append(_make_vk_input(0x0D, key_up=False))
            inputs.append(_make_vk_input(0x0D, key_up=True))
        elif ch == "\n":
            inputs.append(_make_vk_input(0x0D, key_up=False))
            inputs.append(_make_vk_input(0x0D, key_up=True))
        elif ch == "\t":
            inputs.append(_make_vk_input(0x09, key_up=False))
            inputs.append(_make_vk_input(0x09, key_up=True))
        else:
            # Encode as UTF-16LE code units so surrogate pairs work properly
            raw_u16 = ch.encode("utf-16-le")
            for j in range(0, len(raw_u16), 2):
                code_unit = int.from_bytes(raw_u16[j : j + 2], "little")
                inputs.append(
                    INPUT(
                        type=INPUT_KEYBOARD,
                        union=_INPUT_UNION(
                            ki=KEYBDINPUT(0, code_unit, KEYEVENTF_UNICODE, 0, 0)
                        ),
                    )
                )
                inputs.append(
                    INPUT(
                        type=INPUT_KEYBOARD,
                        union=_INPUT_UNION(
                            ki=KEYBDINPUT(0, code_unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0)
                        ),
                    )
                )
        i += 1
        if len(inputs) >= 200:
            _send_inputs(inputs)
            inputs.clear()
    if inputs:
        _send_inputs(inputs)


def _open_clipboard_retry(retries: int = 12, delay_s: float = 0.008) -> bool:
    if sys.platform != "win32":
        return False
    u = _get_user32()
    for _ in range(max(1, retries)):
        if u.OpenClipboard(None):
            return True
        time.sleep(delay_s)
    return False


def _snapshot_clipboard_locked() -> list[tuple[int, bytes]]:
    """Snapshot clipboard memory formats while clipboard is open."""
    u = _get_user32()
    k = _get_kernel32()
    saved: list[tuple[int, bytes]] = []
    fmt = 0
    while True:
        fmt = int(u.EnumClipboardFormats(fmt))
        if fmt == 0:
            break
        if fmt in _NON_HGLOBAL_CLIPBOARD_FORMATS:
            continue
        handle = u.GetClipboardData(fmt)
        if not handle:
            continue
        size = int(k.GlobalSize(handle))
        if size <= 0 or size > 16 * 1024 * 1024:
            continue
        ptr = k.GlobalLock(handle)
        if not ptr:
            continue
        try:
            buf = ctypes.string_at(ptr, size)
            saved.append((fmt, buf))
        finally:
            k.GlobalUnlock(handle)
    return saved


def _write_clipboard_format_locked(fmt: int, data: bytes) -> bool:
    u = _get_user32()
    k = _get_kernel32()
    hmem = k.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, max(1, len(data)))
    if not hmem:
        return False
    ptr = k.GlobalLock(hmem)
    if not ptr:
        k.GlobalFree(hmem)
        return False
    try:
        ctypes.memmove(ptr, data, len(data))
    finally:
        k.GlobalUnlock(hmem)
    if not u.SetClipboardData(fmt, hmem):
        k.GlobalFree(hmem)
        return False
    return True


def _restore_clipboard_snapshot(saved: list[tuple[int, bytes]]) -> None:
    if sys.platform != "win32":
        return
    u = _get_user32()
    if not _open_clipboard_retry():
        return
    try:
        u.EmptyClipboard()
        for fmt, raw in saved:
            _write_clipboard_format_locked(fmt, raw)
    finally:
        u.CloseClipboard()


def clipboard_copy(text: str) -> bool:
    """Copy ``text`` to the Windows clipboard as ``CF_UNICODETEXT``."""
    if sys.platform != "win32":
        return False
    u = _get_user32()
    if not _open_clipboard_retry():
        return False
    try:
        u.EmptyClipboard()
        encoded = (str(text) + "\x00").encode("utf-16-le")
        return _write_clipboard_format_locked(CF_UNICODETEXT, encoded)
    finally:
        u.CloseClipboard()


def get_clipboard_text() -> str | None:
    """Read ``CF_UNICODETEXT`` from the Windows clipboard if available."""
    if sys.platform != "win32":
        return None
    u = _get_user32()
    k = _get_kernel32()
    if not u.IsClipboardFormatAvailable(CF_UNICODETEXT):
        return None
    if not _open_clipboard_retry():
        return None
    try:
        handle = u.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = k.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr)
        finally:
            k.GlobalUnlock(handle)
    finally:
        u.CloseClipboard()


def get_foreground_window_info() -> dict[str, Any]:
    """Return ``{hwnd, pid, process, title}`` for the active foreground window."""
    if sys.platform != "win32":
        return {"hwnd": 0, "pid": 0, "process": "unknown", "title": ""}
    u = _get_user32()
    hwnd = int(u.GetForegroundWindow() or 0)
    if not hwnd:
        return {"hwnd": 0, "pid": 0, "process": "unknown", "title": ""}
    length = int(u.GetWindowTextLengthW(hwnd))
    title = ""
    if length > 0:
        buf = ctypes.create_unicode_buffer(length + 1)
        u.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value
    pid_val = wt.DWORD(0)
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
    pid = int(pid_val.value)
    proc_name = "unknown"
    if pid and psutil is not None:
        try:
            proc_name = psutil.Process(pid).name()
        except Exception:
            proc_name = "unknown"
    return {"hwnd": hwnd, "pid": pid, "process": proc_name, "title": title}


def type_text_fast(text: str) -> str:
    """Type text fast using ``KEYEVENTF_UNICODE`` or clipboard paste+restore.

    Short (``<= 24`` char) ASCII strings or terminal windows use direct
    ``KEYEVENTF_UNICODE`` ``SendInput``. Longer text saves clipboard formats
    (including non-text blobs / ``CF_UNICODETEXT``), sets ``CF_UNICODETEXT``,
    sends ``Ctrl+V``, waits ``~60 ms`` to settle, and restores the clipboard.
    """
    if not text:
        return "Typed empty text."
    if sys.platform != "win32":
        return "Typed text (non-win32)."

    fg = get_foreground_window_info()
    proc_lower = str(fg.get("process") or "").lower()
    is_terminal = proc_lower in TERMINAL_PROCESSES

    if is_terminal or (len(text) <= 24 and text.isascii()):
        _send_unicode_text(text)
        return "Typed text."

    u = _get_user32()
    if not _open_clipboard_retry():
        # Clipboard busy -> fall back to Unicode SendInput
        _send_unicode_text(text)
        return "Typed text (unicode fallback)."

    saved: list[tuple[int, bytes]] = []
    try:
        saved = _snapshot_clipboard_locked()
        u.EmptyClipboard()
        encoded = (text + "\x00").encode("utf-16-le")
        ok = _write_clipboard_format_locked(CF_UNICODETEXT, encoded)
    finally:
        u.CloseClipboard()

    if not ok:
        _restore_clipboard_snapshot(saved)
        _send_unicode_text(text)
        return "Typed text (unicode fallback)."

    try:
        press_key_combo("ctrl+v")
        time.sleep(0.060)  # ~60 ms post-paste settle before restoring clipboard
    finally:
        _restore_clipboard_snapshot(saved)
    return "Typed text."


# ============================================================================
# Application, URL, Folder, File Search & System Controls (Direct Subprocess)
# ============================================================================
_APP_LAUNCH_MAP = {
    "notepad": ("notepad.exe", False),
    "calculator": ("calc.exe", False),
    "calc": ("calc.exe", False),
    "chrome": ("chrome.exe", False),
    "google chrome": ("chrome.exe", False),
    "edge": ("msedge.exe", False),
    "microsoft edge": ("msedge.exe", False),
    "explorer": ("explorer.exe", False),
    "file explorer": ("explorer.exe", False),
    "paint": ("mspaint.exe", False),
    "mspaint": ("mspaint.exe", False),
    "cmd": ("cmd.exe", True),
    "command prompt": ("cmd.exe", True),
    "powershell": ("powershell.exe", True),
    "task manager": ("taskmgr.exe", False),
    "taskmgr": ("taskmgr.exe", False),
    "terminal": ("wt.exe", True),
    "windows terminal": ("wt.exe", True),
    "vscode": ("code.cmd", False),
    "vs code": ("code.cmd", False),
    "visual studio code": ("code.cmd", False),
    "spotify": ("spotify.exe", False),
    "discord": ("discord.exe", False),
    "word": ("winword.exe", False),
    "microsoft word": ("winword.exe", False),
    "excel": ("excel.exe", False),
    "microsoft excel": ("excel.exe", False),
    "powerpoint": ("powerpnt.exe", False),
    "ppt": ("powerpnt.exe", False),
    "outlook": ("outlook.exe", False),
    "teams": ("msteams.exe", False),
    "onenote": ("onenote.exe", False),
    "snipping tool": ("snippingtool.exe", False),
    "snip": ("snippingtool.exe", False),
    "brave": ("brave.exe", False),
    "firefox": ("firefox.exe", False),
    "opera": ("opera.exe", False),
    "vlc": ("vlc.exe", False),
    "media player": ("wmplayer.exe", False),
    "control panel": ("control.exe", False),
    "device manager": ("devmgmt.msc", False),
    "photos": ("ms-photos:", False),
    "camera": ("microsoft.windows.camera:", False),
    "clock": ("ms-clock:", False),
    "alarms": ("ms-clock:", False),
    "store": ("ms-windows-store:", False),
    "microsoft store": ("ms-windows-store:", False),
    "settings": ("ms-settings:", False),
    "mail": ("outlookmail:", False),
    "maps": ("bingmaps:", False),
    "weather": ("bingweather:", False),
    "xbox": ("xbox:", False),
    "recorder": ("ms-screenclip:", False),
}

_APP_CLOSE_MAP = {
    "notepad": "notepad.exe",
    "calculator": "CalculatorApp.exe",
    "calc": "CalculatorApp.exe",
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "edge": "msedge.exe",
    "microsoft edge": "msedge.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "paint": "mspaint.exe",
    "cmd": "cmd.exe",
    "command prompt": "cmd.exe",
    "powershell": "powershell.exe",
    "task manager": "taskmgr.exe",
    "terminal": "WindowsTerminal.exe",
    "windows terminal": "WindowsTerminal.exe",
    "vscode": "Code.exe",
    "vs code": "Code.exe",
    "visual studio code": "Code.exe",
    "spotify": "Spotify.exe",
    "discord": "Discord.exe",
    "word": "WINWORD.EXE",
    "excel": "EXCEL.EXE",
    "powerpoint": "POWERPNT.EXE",
    "outlook": "OUTLOOK.EXE",
    "teams": "ms-teams.exe",
    "brave": "brave.exe",
    "firefox": "firefox.exe",
    "opera": "opera.exe",
    "vlc": "vlc.exe",
}


def open_app(name: str) -> str:
    """Launch a Windows application or URI safely via direct process execution."""
    raw = (name or "").strip()
    if not raw:
        return "No application name provided."
    key = raw.lower()
    target, is_terminal = _APP_LAUNCH_MAP.get(key, (raw, key in ("cmd.exe", "powershell.exe", "wt.exe")))

    if ":" in target and not os.path.exists(target) and not target.lower().endswith((".exe", ".cmd", ".bat", ".msc")):
        # Windows protocol URI (e.g. ms-settings:)
        try:
            os.startfile(target)  # type: ignore[attr-defined]
            return f"Opened {raw}."
        except Exception as e:
            return f"Failed to open {raw}: {e}"

    if target.lower().endswith(".msc"):
        try:
            os.startfile(target)  # type: ignore[attr-defined]
            return f"Opened {raw}."
        except Exception as e:
            return f"Failed to open {raw}: {e}"

    try:
        kwargs: dict[str, Any] = {}
        if not is_terminal:
            kwargs["creationflags"] = _CREATE_NO_WINDOW
        subprocess.Popen([target], **kwargs)
        return f"Opened {raw}."
    except FileNotFoundError:
        # Fallback for App Execution Aliases / Start-menu registered executables
        if sys.platform == "win32":
            try:
                os.startfile(target)  # type: ignore[attr-defined]
                return f"Opened {raw}."
            except Exception as e:
                return f"Failed to open {raw}: {e}"
        return f"Application not found: {raw}."
    except Exception as e:
        return f"Failed to open {raw}: {e}"


def close_app(name: str) -> str:
    """Close a running application while protecting critical OS and JARVIS processes."""
    raw = (name or "").strip()
    if not raw:
        return "No application name provided."
    key = raw.lower()
    proc = _APP_CLOSE_MAP.get(key, os.path.basename(raw))
    if not proc.lower().endswith(".exe"):
        proc += ".exe"

    if proc.lower() in PROTECTED_PROCESSES:
        return f"Refused to close protected process: {proc}."

    try:
        subprocess.Popen(
            ["taskkill", "/F", "/IM", proc],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_CREATE_NO_WINDOW,
        )
        return f"Closed {raw}."
    except Exception as e:
        return f"Failed to close {raw}: {e}"


def open_url(url: str) -> str:
    """Validate URL scheme (``http``, ``https``, ``mailto``) and open in browser."""
    raw = (url or "").strip()
    if not raw:
        return "No URL provided."
    # Preserve explicit schemes (including javascript:, data:, file:, mailto:) without mangling;
    # only prepend https:// for bare domains like "google.com" or "localhost:3000".
    if "://" not in raw and not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:(?!\d)", raw):
        raw = "https://" + raw
    parsed = urllib.parse.urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https", "mailto"):
        return f"Blocked unsafe URL scheme: {scheme or 'unknown'}."
    if scheme in ("http", "https") and not parsed.netloc:
        return "Invalid URL: missing host."
    try:
        webbrowser.open(raw)
        return f"Opened {raw}."
    except Exception as e:
        return f"Failed to open URL: {e}"


def _resolve_special_folder(folder_name: str, known_folder_attr: str) -> str:
    if sys.platform == "win32":
        try:
            from win32com.shell import shell, shellcon

            kf_id = getattr(shellcon, known_folder_attr, None)
            if kf_id is not None:
                resolved = shell.SHGetKnownFolderPath(kf_id, 0)
                if resolved and os.path.isdir(resolved):
                    return resolved
        except Exception:
            pass
    home = os.path.expanduser("~")
    direct = os.path.join(home, folder_name)
    if os.path.isdir(direct):
        return direct
    onedrive = os.path.join(home, "OneDrive", folder_name)
    if os.path.isdir(onedrive):
        return onedrive
    return direct


def open_folder(path: str) -> str:
    """Open a standard or explicit folder path in File Explorer."""
    raw = str(path or "").strip()
    home = os.path.expanduser("~")
    if not raw:
        raw = home
    folder_map = {
        "desktop": _resolve_special_folder("Desktop", "FOLDERID_Desktop"),
        "documents": _resolve_special_folder("Documents", "FOLDERID_Documents"),
        "downloads": _resolve_special_folder("Downloads", "FOLDERID_Downloads"),
        "pictures": _resolve_special_folder("Pictures", "FOLDERID_Pictures"),
        "music": _resolve_special_folder("Music", "FOLDERID_Music"),
        "videos": _resolve_special_folder("Videos", "FOLDERID_Videos"),
        "home": home,
    }
    target = folder_map.get(raw.lower(), raw)
    if not os.path.isdir(target):
        return f"Folder not found: {target}"
    try:
        if sys.platform == "win32":
            os.startfile(target)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", target])
        return f"Opened folder: {target}"
    except Exception as e:
        return f"Failed to open folder: {e}"


def get_system_info() -> str:
    """Return non-blocking system metrics (``psutil.cpu_percent(interval=None)``)."""
    info_parts: list[str] = []
    if psutil is not None:
        try:
            battery = psutil.sensors_battery()
            if battery:
                info_parts.append(
                    f"Battery: {battery.percent}% ({'Charging' if battery.power_plugged else 'Not charging'})"
                )
        except Exception:
            pass
        try:
            cpu = psutil.cpu_percent(interval=None)
            info_parts.append(f"CPU: {cpu}%")
        except Exception:
            pass
        try:
            mem = psutil.virtual_memory()
            info_parts.append(
                f"RAM: {mem.used // (1024**3)}GB / {mem.total // (1024**3)}GB ({mem.percent}%)"
            )
        except Exception:
            pass
        try:
            disk = psutil.disk_usage("C:\\")
            info_parts.append(
                f"Disk C: {disk.used // (1024**3)}GB / {disk.total // (1024**3)}GB ({disk.percent}%)"
            )
        except Exception:
            pass
    else:
        info_parts.append("psutil not installed")

    try:
        res = subprocess.run(
            ["netsh", "wlan", "show", "interfaces"],
            capture_output=True,
            text=True,
            timeout=2.0,
            creationflags=_CREATE_NO_WINDOW,
        )
        for line in (res.stdout or "").splitlines():
            if "SSID" in line and "BSSID" not in line and ":" in line:
                ssid = line.split(":", 1)[1].strip()
                if ssid:
                    info_parts.append(f"WiFi: {ssid}")
                break
    except Exception:
        pass
    return " | ".join(info_parts) if info_parts else "No system info available."


def search_files(
    query: str,
    location: str | None = None,
    max_depth: int = 4,
    timeout_s: float = 2.0,
) -> str:
    """Bounded-depth, bounded-time filename search (no full-disk stall)."""
    q = (query or "").strip()
    if not q:
        return "No search query provided."
    base = (location or "").strip() or os.path.expanduser("~")
    if not os.path.isdir(base):
        return f"Folder not found: {base}"

    base_depth = base.rstrip("\\/").count(os.sep)
    deadline = time.monotonic() + max(0.2, float(timeout_s))
    pattern = f"*{q.lower()}*"
    skip_dirs = {"node_modules", "appdata", "__pycache__", ".git", ".venv", "venv_stable"}
    matches: list[str] = []

    for root, dirs, files in os.walk(base):
        if time.monotonic() > deadline:
            break
        cur_depth = root.rstrip("\\/").count(os.sep) - base_depth
        if cur_depth >= max_depth:
            dirs[:] = []
        else:
            dirs[:] = [d for d in dirs if not d.startswith(".") and d.lower() not in skip_dirs]
        for fname in files:
            if fnmatch.fnmatch(fname.lower(), pattern):
                matches.append(os.path.join(root, fname))
                if len(matches) >= 10:
                    break
        if len(matches) >= 10:
            break

    if matches:
        return f"Found {len(matches)} files: " + ", ".join(matches)
    return f"No files found matching '{q}'."


def set_volume(level: int) -> str:
    """Set master system volume (0..100) using pycaw with COM initialization guard."""
    try:
        lvl = max(0, min(100, int(level)))
    except (ValueError, TypeError):
        lvl = 50

    com_inited = False
    try:
        if sys.platform == "win32":
            hr = ctypes.windll.ole32.CoInitializeEx(None, 0)
            com_inited = hr in (0, 1)
        from pycaw.pycaw import AudioUtilities

        speakers = AudioUtilities.GetSpeakers()
        volume_ctrl = speakers.EndpointVolume
        volume_ctrl.SetMasterVolumeLevelScalar(lvl / 100.0, None)
        return f"Volume set to {lvl}%."
    except Exception as e:
        return f"Failed to set volume: {e}"
    finally:
        if com_inited:
            try:
                ctypes.windll.ole32.CoUninitialize()
            except Exception:
                pass


def set_brightness(level: int) -> str:
    """Set display brightness (0..100) using WMI/PowerShell direct args."""
    try:
        lvl = max(0, min(100, int(level)))
    except (ValueError, TypeError):
        lvl = 50

    try:
        import screen_brightness_control as sbc

        sbc.set_brightness(lvl)
        return f"Brightness set to {lvl}%."
    except Exception:
        pass

    try:
        ps_cmd = (
            f"(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods)"
            f".WmiSetBrightness(1, {lvl})"
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=6,
            creationflags=_CREATE_NO_WINDOW,
        )
        if res.returncode == 0:
            return f"Brightness set to {lvl}%."
        err_msg = (res.stderr or res.stdout or "").strip()
        if "Access" in err_msg or "denied" in err_msg.lower():
            return "Brightness adjustment was denied by Windows display permissions or is unsupported on this external display."
        return f"Brightness control is not supported on this display ({err_msg[:120] or 'WMI unavailable'})."
    except Exception as e:
        return f"Brightness control is unavailable on this display: {e}"


def lock_screen() -> str:
    """Lock the Windows workstation immediately using ``user32.LockWorkStation``."""
    if sys.platform != "win32":
        return "Lock screen is only supported on Windows."
    try:
        ok = bool(_get_user32().LockWorkStation())
        return "Screen locked." if ok else "Failed to lock screen."
    except Exception as e:
        return f"Failed to lock screen: {e}"


def system_power(action: str) -> str:
    """Execute system power actions (``sleep``, ``restart``, ``shutdown``, ``cancel``)."""
    act = (action or "").strip().lower()
    if sys.platform != "win32":
        return f"Power action '{act}' is only supported on Windows."

    try:
        if act == "sleep":
            global _powrprof
            if _powrprof is None:
                _powrprof = ctypes.WinDLL("powrprof", use_last_error=True)
                _powrprof.SetSuspendState.argtypes = [wt.BOOL, wt.BOOL, wt.BOOL]
                _powrprof.SetSuspendState.restype = wt.BOOL
            _powrprof.SetSuspendState(False, True, False)
            return "System going to sleep."
        elif act == "restart":
            subprocess.run(["shutdown", "/r", "/t", "5"], creationflags=_CREATE_NO_WINDOW, check=False)
            return "System restarting in 5 seconds."
        elif act == "shutdown":
            subprocess.run(["shutdown", "/s", "/t", "5"], creationflags=_CREATE_NO_WINDOW, check=False)
            return "System shutting down in 5 seconds."
        elif act in ("cancel", "abort"):
            subprocess.run(["shutdown", "/a"], creationflags=_CREATE_NO_WINDOW, check=False)
            return "Power action cancelled."
        return f"Unknown power action: {act}"
    except Exception as e:
        return f"Power action failed: {e}"
