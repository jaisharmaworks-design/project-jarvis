"""Adaptive, privacy-aware screen capture & [0..1000] coordinate normalization.

Owns a persistent capture thread with a single ``mss.MSS()`` instance,
performs downsampled ``[::16, ::16, :3]`` dirty-diff skipping, downsamples via
fast ``uint32`` strided NumPy slicing to ``960x540`` JPEG (``quality=62``), and
immediately purges cached frames on privacy pause or ``off`` mode.
"""

from __future__ import annotations

import ctypes
import inspect
import io
import queue
import sys
import threading
import time
from typing import Any, Callable

import mss
import mss.exception
import numpy as np
from PIL import Image, ImageDraw

from core.win32_input import ensure_dpi_aware, get_foreground_window_info


TARGET_WIDTH = 960
TARGET_HEIGHT = 540
JPEG_QUALITY = 62
DIRTY_DIFF_THRESHOLD = 2.5
DEFAULT_AUTO_FPS = 1.0

_PRIVACY_PROCESS_DENYLIST = frozenset(
    {
        "lockapp.exe",
        "logonui.exe",
        "credentialuibroker.exe",
        "consent.exe",
        "1password.exe",
        "bitwarden.exe",
        "keepass.exe",
        "keepassxc.exe",
        "lastpass.exe",
        "dashlane.exe",
    }
)

_PRIVACY_TITLE_KEYWORDS = (
    "1password",
    "bitwarden",
    "lastpass",
    "keepass",
    "dashlane",
    "password",
    "passcode",
    "incognito",
    "inprivate",
    "private browsing",
    "windows security",
    "netbanking",
    "online banking",
    "chase.com",
    "bankofamerica",
    "wellsfargo",
    "hdfcbank",
    "icicibank",
    "onlinesbi",
    "paypal",
    "stripe checkout",
    "credit card",
    "debit card",
    "cvv",
    "one-time password",
    "authenticator",
)


# ============================================================================
# Pure Coordinate Normalization & Dirty-Diff Helpers
# ============================================================================
def norm_to_physical(nx: float, ny: float, monitor: dict[str, Any]) -> tuple[int, int]:
    """Convert normalized ``[0..1000]`` coordinates to physical monitor pixels."""
    cx = max(0.0, min(1000.0, float(nx)))
    cy = max(0.0, min(1000.0, float(ny)))
    left = int(monitor["left"])
    top = int(monitor["top"])
    width = max(1, int(monitor["width"]) - 1)
    height = max(1, int(monitor["height"]) - 1)
    phys_x = left + int(round((cx / 1000.0) * width))
    phys_y = top + int(round((cy / 1000.0) * height))
    return (phys_x, phys_y)


def norm_rect_to_physical(
    ymin: float,
    xmin: float,
    ymax: float,
    xmax: float,
    monitor: dict[str, Any],
) -> dict[str, int]:
    """Convert normalized ``[0..1000]`` box ``(ymin, xmin, ymax, xmax)`` to physical rect."""
    y0, y1 = sorted((max(0.0, min(1000.0, float(ymin))), max(0.0, min(1000.0, float(ymax)))))
    x0, x1 = sorted((max(0.0, min(1000.0, float(xmin))), max(0.0, min(1000.0, float(xmax)))))
    left_px, top_px = norm_to_physical(x0, y0, monitor)
    right_px, bottom_px = norm_to_physical(x1, y1, monitor)

    mon_left = int(monitor["left"])
    mon_top = int(monitor["top"])
    mon_right = mon_left + max(0, int(monitor["width"]) - 1)
    mon_bottom = mon_top + max(0, int(monitor["height"]) - 1)

    return {
        "left": max(mon_left, min(mon_right, left_px)),
        "top": max(mon_top, min(mon_bottom, top_px)),
        "right": max(mon_left, min(mon_right, max(left_px, right_px))),
        "bottom": max(mon_top, min(mon_bottom, max(top_px, bottom_px))),
    }


def physical_to_norm(phys_x: int, phys_y: int, monitor: dict[str, Any]) -> tuple[float, float]:
    """Convert physical screen coordinates to normalized ``[0..1000]`` on ``monitor``."""
    left = int(monitor["left"])
    top = int(monitor["top"])
    width = max(1, int(monitor["width"]) - 1)
    height = max(1, int(monitor["height"]) - 1)
    nx = ((float(phys_x) - left) / width) * 1000.0
    ny = ((float(phys_y) - top) / height) * 1000.0
    nx = round(max(0.0, min(1000.0, nx)), 3)
    ny = round(max(0.0, min(1000.0, ny)), 3)
    return (nx, ny)


def compute_frame_diff(arr_a: np.ndarray | None, arr_b: np.ndarray | None) -> float:
    """Compute mean absolute difference on ``[::16, ::16, :3]`` downsampled frames."""
    if arr_a is None or arr_b is None:
        return 255.0
    if arr_a.shape != arr_b.shape:
        return 255.0
    if arr_a.ndim >= 3 and arr_a.shape[0] >= 32 and arr_a.shape[1] >= 32:
        sub_a = arr_a[::16, ::16, :3]
        sub_b = arr_b[::16, ::16, :3]
    elif arr_a.ndim >= 3:
        sub_a = arr_a[..., :3]
        sub_b = arr_b[..., :3]
    else:
        sub_a = arr_a
        sub_b = arr_b
    diff = np.abs(sub_a.astype(np.int16) - sub_b.astype(np.int16))
    return float(np.mean(diff))


def compute_diff_metrics(
    arr_a: np.ndarray | None,
    arr_b: np.ndarray | None,
    roi_rect: dict[str, int] | None = None,
    monitor: dict[str, Any] | None = None,
    sample_stride: int = 2,
) -> dict[str, Any]:
    """Compare two before/after screen samples (optionally inside ``roi_rect``).

    Returns ``{"global_diff": float, "roi_diff": float, "screen_changed": bool}``.
    ROI diff catches thin brush strokes or small button state toggles that move
    global mean diff by less than ``0.3``.
    """
    if arr_a is None or arr_b is None or arr_a.shape != arr_b.shape:
        return {"global_diff": 0.0, "roi_diff": 0.0, "screen_changed": False}
    # Global diff over sparse sub-grid (~120x68 on 1080p)
    g_step = max(1, 16 // max(1, int(sample_stride)))
    sub_a = arr_a[::g_step, ::g_step, :3] if (arr_a.ndim >= 3 and arr_a.shape[0] >= g_step * 2) else arr_a[..., :3]
    sub_b = arr_b[::g_step, ::g_step, :3] if (arr_b.ndim >= 3 and arr_b.shape[0] >= g_step * 2) else arr_b[..., :3]
    global_diff = float(np.mean(np.abs(sub_a.astype(np.int16) - sub_b.astype(np.int16))))
    roi_diff = global_diff

    if isinstance(roi_rect, dict) and arr_a.ndim >= 3:
        mon_left = int((monitor or {}).get("left", 0))
        mon_top = int((monitor or {}).get("top", 0))
        pad = 28
        sh, sw = int(arr_a.shape[0]), int(arr_a.shape[1])
        stride = max(1, int(sample_stride))
        x0 = max(0, min(sw - 1, (int(roi_rect.get("left", mon_left)) - mon_left - pad) // stride))
        y0 = max(0, min(sh - 1, (int(roi_rect.get("top", mon_top)) - mon_top - pad) // stride))
        x1 = max(x0 + 1, min(sw, (int(roi_rect.get("right", mon_left)) - mon_left + pad) // stride))
        y1 = max(y0 + 1, min(sh, (int(roi_rect.get("bottom", mon_top)) - mon_top + pad) // stride))
        ra = arr_a[y0:y1, x0:x1, :3]
        rb = arr_b[y0:y1, x0:x1, :3]
        if ra.size > 0 and ra.shape == rb.shape:
            roi_diff = float(np.mean(np.abs(ra.astype(np.int16) - rb.astype(np.int16))))

    changed = bool(global_diff >= 0.35 or roi_diff >= 0.70)
    return {
        "global_diff": round(global_diff, 3),
        "roi_diff": round(roi_diff, 3),
        "screen_changed": changed,
    }


def annotate_coord_grid(img: Image.Image) -> Image.Image:
    """Overlay subtle translucent ``[0..1000]`` ruler ticks & labels onto a snapshot image.

    Gives vision models direct visual grounding anchors without obscuring UI
    text or icons.
    """
    base = img.convert("RGBA")
    w, h = base.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    for v in range(100, 1000, 100):
        px = int(round((v / 1000.0) * (w - 1)))
        py = int(round((v / 1000.0) * (h - 1)))
        line_alpha = 52 if v == 500 else 30
        draw.line([(px, 0), (px, h)], fill=(0, 210, 240, line_alpha), width=1)
        draw.line([(0, py), (w, py)], fill=(0, 210, 240, line_alpha), width=1)

        label = str(v)
        # Compact pill tag at top edge
        tx0, ty0, tx1, ty1 = max(0, px - 13), 1, min(w, px + 14), 13
        draw.rectangle([tx0, ty0, tx1, ty1], fill=(8, 16, 28, 165))
        draw.text((tx0 + 3, ty0 + 1), label, fill=(140, 240, 255, 230))
        # Compact pill tag at left edge
        lx0, ly0, lx1, ly1 = 1, max(0, py - 6), 28, min(h, py + 7)
        draw.rectangle([lx0, ly0, lx1, ly1], fill=(8, 16, 28, 165))
        draw.text((lx0 + 3, ly0 + 1), label, fill=(140, 240, 255, 230))

    return Image.alpha_composite(base, overlay).convert("RGB")


_privacy_user32 = None


def _is_input_desktop_locked() -> bool:
    """Check whether the active input desktop is locked (Win+L / UAC)."""
    global _privacy_user32
    if sys.platform != "win32":
        return False
    try:
        if _privacy_user32 is None:
            u = ctypes.WinDLL("user32", use_last_error=True)
            u.OpenInputDesktop.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_uint32]
            u.OpenInputDesktop.restype = ctypes.c_void_p
            u.CloseDesktop.argtypes = [ctypes.c_void_p]
            u.CloseDesktop.restype = ctypes.c_bool
            _privacy_user32 = u
        hdesk = _privacy_user32.OpenInputDesktop(0, False, 0x0001)
        if not hdesk:
            return True
        _privacy_user32.CloseDesktop(hdesk)
        return False
    except Exception:
        return False


def default_privacy_check() -> tuple[bool, str]:
    """Return ``(is_sensitive, reason)`` for locked desktop or password/banking windows."""
    if _is_input_desktop_locked():
        return (True, "desktop_locked")
    fg = get_foreground_window_info()
    proc = str(fg.get("process") or "").strip().lower()
    title = str(fg.get("title") or "").strip().lower()
    if proc in _PRIVACY_PROCESS_DENYLIST:
        return (True, f"sensitive_process:{proc}")
    for kw in _PRIVACY_TITLE_KEYWORDS:
        if kw in title:
            return (True, f"sensitive_window:{kw}")
    return (False, "")


class ScreenStream:
    """Persistent threaded screen capture with adaptive dirty-diff & privacy purge."""

    VALID_MODES = ("auto", "on_demand", "off")

    def __init__(
        self,
        mode: str = "auto",
        on_frame: Callable[..., Any] | None = None,
        on_status: Callable[..., Any] | None = None,
        on_window_change: Callable[[dict[str, Any]], Any] | None = None,
        privacy_checker: Callable[[], tuple[bool, str] | bool] | None = None,
        fps: float = DEFAULT_AUTO_FPS,
        diff_threshold: float = DIRTY_DIFF_THRESHOLD,
        monitor_id: int = 1,
    ) -> None:
        self._mode = mode if mode in self.VALID_MODES else "auto"
        self._on_frame = on_frame
        self._on_status = on_status
        self._on_window_change = on_window_change
        self._privacy_checker = privacy_checker
        self._last_fg_sig: tuple[int, str] | None = None
        self._fps = max(0.1, min(2.0, float(fps or DEFAULT_AUTO_FPS)))
        self._diff_threshold = float(diff_threshold)
        self._monitor_id = max(0, int(monitor_id))

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._cmd_queue: queue.Queue[tuple[str, Any, threading.Event, dict[str, Any]]] = queue.Queue()
        self._thread: threading.Thread | None = None

        self._state: str = "off" if self._mode == "off" else "idle_skip"
        self._detail: str = ""
        self._latest_jpeg: bytes | None = None
        self._latest_ts: float = 0.0
        self._latest_monitor: dict[str, int] = {"id": 1, "left": 0, "top": 0, "width": 1920, "height": 1080}
        self._last_sample: np.ndarray | None = None
        self._monitors_cache: list[dict[str, int]] = []
        self._burst_remaining: int = 0
        self._burst_interval_s: float = 0.35

    @property
    def mode(self) -> str:
        with self._lock:
            return self._mode

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    def start(self) -> None:
        """Start the persistent screen capture thread."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._wake_event.clear()
            self._thread = threading.Thread(
                target=self._capture_loop,
                name="jarvis-screen-stream",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        """Stop the persistent capture thread and purge cached frames."""
        self._stop_event.set()
        self._wake_event.set()
        with self._lock:
            t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=timeout)
        with self._lock:
            self._thread = None
            self._purge_cache_locked()
            self._state = "off"

    def _purge_cache_locked(self) -> None:
        self._latest_jpeg = None
        self._latest_ts = 0.0
        self._last_sample = None

    def _emit_status(self, mode: str, state: str, detail: str = "") -> None:
        with self._lock:
            changed = (state != self._state) or (detail != self._detail) or (mode != self._mode)
            self._state = state
            self._detail = detail
        if not changed or self._on_status is None:
            return
        payload = {"mode": mode, "state": state, "detail": detail}
        try:
            sig = inspect.signature(self._on_status)
            params = [
                p for p in sig.parameters.values()
                if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
            ]
            has_varargs = any(p.kind == p.VAR_POSITIONAL for p in sig.parameters.values())
            if len(params) >= 3 or has_varargs:
                self._on_status(mode, state, detail)
            else:
                self._on_status(payload)
        except Exception:
            try:
                self._on_status(payload)
            except Exception:
                pass

    def _emit_frame(self, jpeg_bytes: bytes, meta: dict[str, Any]) -> None:
        if self._on_frame is None:
            return
        try:
            sig = inspect.signature(self._on_frame)
            params = [
                p for p in sig.parameters.values()
                if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
            ]
            has_varargs = any(p.kind == p.VAR_POSITIONAL for p in sig.parameters.values())
            if len(params) >= 2 or has_varargs:
                self._on_frame(jpeg_bytes, meta)
            else:
                self._on_frame(jpeg_bytes)
        except Exception:
            pass

    def set_mode(self, mode: str) -> str:
        """Switch screen streaming mode (``auto``, ``on_demand``, ``off``)."""
        norm = (mode or "auto").strip().lower()
        if norm not in self.VALID_MODES:
            norm = "auto"
        with self._lock:
            self._mode = norm
            if norm == "off":
                self._burst_remaining = 0
                self._purge_cache_locked()
            elif norm == "on_demand":
                self._burst_remaining = 0
        if norm == "off":
            self._emit_status("off", "off", "user_off")
        elif norm == "on_demand":
            self._emit_status("on_demand", "idle_skip", "on_demand_waiting")
        else:
            self._emit_status("auto", "streaming", "")
        self._wake_event.set()
        return norm

    def trigger_burst(self, count: int = 1, interval_s: float = 0.35) -> None:
        """Request ``count`` immediate captures (used in ``on_demand`` mode)."""
        with self._lock:
            if self._mode == "off":
                return
            self._burst_remaining = max(self._burst_remaining, max(1, int(count)))
            self._burst_interval_s = max(0.05, float(interval_s))
        self._wake_event.set()

    def get_latest_frame(self) -> tuple[bytes | None, float]:
        """Return ``(jpeg_bytes, timestamp)`` or ``(None, 0.0)`` when purged/empty."""
        with self._lock:
            return (self._latest_jpeg, self._latest_ts)

    def _check_privacy(self) -> tuple[bool, str]:
        if self._privacy_checker is not None:
            try:
                res = self._privacy_checker()
                if isinstance(res, tuple):
                    return (bool(res[0]), str(res[1] if len(res) > 1 else "privacy_checker"))
                return (bool(res), "privacy_checker" if res else "")
            except Exception:
                pass
        return default_privacy_check()

    def _resolve_monitor(self, sct: Any, monitor_id: int) -> dict[str, int]:
        monitors = list(sct.monitors)
        idx = int(monitor_id)
        if idx < 0 or idx >= len(monitors):
            idx = 1 if len(monitors) > 1 else 0
        raw = monitors[idx]
        return {
            "id": idx,
            "left": int(raw["left"]),
            "top": int(raw["top"]),
            "width": int(raw["width"]),
            "height": int(raw["height"]),
        }

    def _encode_jpeg(self, sct_img: Any, arr: np.ndarray | None = None, crisp: bool = False, grid: bool | None = None) -> bytes:
        w = int(sct_img.width)
        h = int(sct_img.height)
        if crisp:
            target_w, target_h, quality = (1024, 576, 76) if w >= 1024 and h >= 576 else (w, h, 76)
            img = Image.frombuffer("RGB", (w, h), sct_img.raw, "raw", "BGRX", 0, 1)
            if (w, h) != (target_w, target_h):
                img = img.resize((target_w, target_h), Image.Resampling.BILINEAR)
            if grid if grid is not None else True:
                img = annotate_coord_grid(img)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=quality, optimize=True)
            return buf.getvalue()
        if w == TARGET_WIDTH and h == TARGET_HEIGHT:
            img = Image.frombuffer("RGB", (w, h), sct_img.raw, "raw", "BGRX", 0, 1)
        else:
            if arr is None:
                arr = np.frombuffer(sct_img.raw, dtype=np.uint8).reshape((h, w, 4))
            elif not arr.flags["C_CONTIGUOUS"]:
                arr = np.ascontiguousarray(arr)
            # Fast uint32 strided downsample preserves BGRX byte order and avoids slow BILINEAR resize
            sy = max(1, h // TARGET_HEIGHT)
            sx = max(1, w // TARGET_WIDTH)
            if sy > 1 or sx > 1:
                u32 = np.ascontiguousarray(arr.view(np.uint32).reshape((h, w))[::sy, ::sx])
                img = Image.frombuffer(
                    "RGB",
                    (int(u32.shape[1]), int(u32.shape[0])),
                    u32,
                    "raw",
                    "BGRX",
                    0,
                    1,
                )
            else:
                img = Image.frombuffer("RGB", (w, h), sct_img.raw, "raw", "BGRX", 0, 1)
            if img.size != (TARGET_WIDTH, TARGET_HEIGHT):
                img = img.resize((TARGET_WIDTH, TARGET_HEIGHT), Image.Resampling.NEAREST)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=JPEG_QUALITY, optimize=True)
        return buf.getvalue()

    def _grab_and_process(
        self,
        sct: Any,
        monitor_id: int,
        force: bool = False,
        crisp: bool = False,
    ) -> tuple[bytes | None, dict[str, int], bool]:
        """Capture and encode on the ``mss.MSS()`` owner thread.

        Returns ``(jpeg_bytes_or_none, monitor_dict, skipped_due_to_static_diff)``.
        """
        sensitive, reason = self._check_privacy()
        if sensitive:
            with self._lock:
                self._purge_cache_locked()
                cur_mode = self._mode
            self._emit_status(cur_mode, "paused_privacy", reason)
            return (None, dict(self._latest_monitor), False)

        mon = self._resolve_monitor(sct, monitor_id)
        try:
            sct_img = sct.grab(
                {
                    "left": mon["left"],
                    "top": mon["top"],
                    "width": mon["width"],
                    "height": mon["height"],
                }
            )
        except (mss.exception.ScreenShotError, OSError) as exc:
            with self._lock:
                self._purge_cache_locked()
                cur_mode = self._mode
            self._emit_status(cur_mode, "paused_privacy", f"capture_blocked:{type(exc).__name__}")
            return (None, mon, False)

        arr = np.frombuffer(sct_img.raw, dtype=np.uint8).reshape((sct_img.height, sct_img.width, 4))
        sample = arr[::16, ::16, :3] if (arr.shape[0] >= 32 and arr.shape[1] >= 32) else arr[..., :3]

        with self._lock:
            prev_sample = self._last_sample
            has_cached = self._latest_jpeg is not None

        if not force and has_cached and prev_sample is not None:
            diff = compute_frame_diff(sample, prev_sample)
            if diff < self._diff_threshold:
                with self._lock:
                    cur_mode = self._mode
                self._emit_status(cur_mode, "idle_skip", "static_frame")
                return (None, mon, True)

        jpeg_bytes = self._encode_jpeg(sct_img, arr=arr, crisp=crisp)
        now = time.time()
        sample_copy = sample.copy()
        with self._lock:
            self._latest_jpeg = jpeg_bytes
            self._latest_ts = now
            self._latest_monitor = mon
            self._last_sample = sample_copy
            cur_mode = self._mode

        self._emit_status(cur_mode, "streaming", "")
        meta = dict(mon)
        meta["ts"] = now
        self._emit_frame(jpeg_bytes, meta)
        if self._on_window_change is not None:
            try:
                fg = get_foreground_window_info()
                sig = (int(fg.get("hwnd") or 0), str(fg.get("title") or ""))
                with self._lock:
                    changed = sig[0] != 0 and sig != self._last_fg_sig
                    if changed:
                        self._last_fg_sig = sig
                if changed:
                    self._on_window_change(fg)
            except Exception:
                pass
        return (jpeg_bytes, mon, False)

    def get_monitors(self) -> list[dict[str, int]]:
        """Return list of physical monitor descriptors ``[{id, left, top, width, height}]``."""
        with self._lock:
            t = self._thread
            cached = list(self._monitors_cache)
        if t is not None and t.is_alive():
            if threading.current_thread() is t:
                return cached
            done = threading.Event()
            res_box: dict[str, Any] = {}
            self._cmd_queue.put(("get_monitors", None, done, res_box))
            self._wake_event.set()
            if done.wait(timeout=1.5) and "monitors" in res_box:
                return res_box["monitors"]
            if cached:
                return cached
        ensure_dpi_aware()
        with mss.MSS() as sct:
            mons = [
                {
                    "id": idx,
                    "left": int(m["left"]),
                    "top": int(m["top"]),
                    "width": int(m["width"]),
                    "height": int(m["height"]),
                }
                for idx, m in enumerate(sct.monitors)
            ]
        with self._lock:
            self._monitors_cache = list(mons)
        return mons

    def capture_once(self, monitor_id: int = 1, force: bool = True, crisp: bool = False) -> tuple[bytes, dict[str, int]]:
        """Synchronously capture a single JPEG frame and monitor metadata."""
        with self._lock:
            t = self._thread
            mon_fallback = dict(self._latest_monitor)
        if t is not None and t.is_alive() and threading.current_thread() is not t:
            done = threading.Event()
            res_box: dict[str, Any] = {}
            self._cmd_queue.put(("capture_once", (int(monitor_id), bool(force), bool(crisp)), done, res_box))
            self._wake_event.set()
            if done.wait(timeout=2.0) and "result" in res_box:
                return res_box["result"]
            return (b"", mon_fallback)

        ensure_dpi_aware()
        try:
            with mss.MSS() as sct:
                jpeg_bytes, mon, _ = self._grab_and_process(sct, int(monitor_id), force=bool(force), crisp=bool(crisp))
                return (jpeg_bytes or b"", mon)
        except (mss.exception.ScreenShotError, OSError):
            with self._lock:
                self._purge_cache_locked()
                cur_mode = self._mode
            self._emit_status(cur_mode, "paused_privacy", "capture_blocked")
            return (b"", mon_fallback)

    def grab_sample_frame(self, monitor_id: int = 1, stride: int = 2) -> tuple[np.ndarray | None, dict[str, int]]:
        """Grab a fast lightweight BGR sample array (respecting privacy checks) for diff verification."""
        s = max(1, int(stride))
        with self._lock:
            t = self._thread
            mon_fallback = dict(self._latest_monitor)
        if t is not None and t.is_alive() and threading.current_thread() is not t:
            done = threading.Event()
            res_box: dict[str, Any] = {}
            self._cmd_queue.put(("grab_sample", (int(monitor_id), s), done, res_box))
            self._wake_event.set()
            if done.wait(timeout=1.5) and "result" in res_box:
                return res_box["result"]
            return (None, mon_fallback)

        sensitive, _ = self._check_privacy()
        if sensitive:
            return (None, mon_fallback)
        ensure_dpi_aware()
        try:
            with mss.MSS() as sct:
                mon = self._resolve_monitor(sct, int(monitor_id))
                sct_img = sct.grab({"left": mon["left"], "top": mon["top"], "width": mon["width"], "height": mon["height"]})
                arr = np.frombuffer(sct_img.raw, dtype=np.uint8).reshape((sct_img.height, sct_img.width, 4))
                return (arr[::s, ::s, :3].copy(), mon)
        except Exception:
            return (None, mon_fallback)

    def _drain_commands(self, sct: Any) -> None:
        while True:
            try:
                cmd, arg, done, res_box = self._cmd_queue.get_nowait()
            except queue.Empty:
                break
            try:
                if cmd == "get_monitors":
                    mons = [
                        {
                            "id": idx,
                            "left": int(m["left"]),
                            "top": int(m["top"]),
                            "width": int(m["width"]),
                            "height": int(m["height"]),
                        }
                        for idx, m in enumerate(sct.monitors)
                    ]
                    with self._lock:
                        self._monitors_cache = list(mons)
                    res_box["monitors"] = mons
                elif cmd == "capture_once":
                    mon_id, force, crisp = arg
                    jpeg_bytes, mon, _ = self._grab_and_process(sct, mon_id, force=force, crisp=crisp)
                    res_box["result"] = (jpeg_bytes or b"", mon)
                elif cmd == "grab_sample":
                    mon_id, s = arg
                    sensitive, _ = self._check_privacy()
                    if sensitive:
                        res_box["result"] = (None, dict(self._latest_monitor))
                    else:
                        mon = self._resolve_monitor(sct, mon_id)
                        sct_img = sct.grab({"left": mon["left"], "top": mon["top"], "width": mon["width"], "height": mon["height"]})
                        arr = np.frombuffer(sct_img.raw, dtype=np.uint8).reshape((sct_img.height, sct_img.width, 4))
                        res_box["result"] = (arr[::s, ::s, :3].copy(), mon)
            except Exception:
                pass
            finally:
                done.set()

    def _capture_loop(self) -> None:
        ensure_dpi_aware()
        sct = None
        try:
            sct = mss.MSS()
            try:
                with self._lock:
                    self._monitors_cache = [
                        {
                            "id": idx,
                            "left": int(m["left"]),
                            "top": int(m["top"]),
                            "width": int(m["width"]),
                            "height": int(m["height"]),
                        }
                        for idx, m in enumerate(sct.monitors)
                    ]
            except Exception:
                pass

            while not self._stop_event.is_set():
                self._drain_commands(sct)
                with self._lock:
                    mode = self._mode
                    burst = self._burst_remaining
                    burst_interval = self._burst_interval_s
                    mon_id = self._monitor_id

                if mode == "off":
                    with self._lock:
                        self._purge_cache_locked()
                    self._emit_status("off", "off", "user_off")
                    self._wake_event.wait(timeout=0.5)
                    self._wake_event.clear()
                    continue

                if mode == "on_demand" and burst <= 0:
                    self._wake_event.wait(timeout=0.5)
                    self._wake_event.clear()
                    continue

                force = False
                if burst > 0:
                    force = True
                    with self._lock:
                        self._burst_remaining = max(0, self._burst_remaining - 1)

                self._grab_and_process(sct, mon_id, force=force)
                self._drain_commands(sct)

                sleep_s = burst_interval if burst > 0 else (1.0 / self._fps)
                self._wake_event.wait(timeout=sleep_s)
                self._wake_event.clear()
        finally:
            if sct is not None:
                try:
                    sct.close()
                except Exception:
                    pass
            with self._lock:
                self._purge_cache_locked()
