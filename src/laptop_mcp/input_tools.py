"""Native Win32 mouse, keyboard (including Unicode/Cyrillic), hotkey, and clipboard control.

Uses pure ctypes (zero extra dependencies) and works inside elevated Admin windows when
laptop-mcp runs with Administrator privileges in the interactive desktop session.
"""

from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes
from typing import Any, Literal

if os.name == "nt":
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
else:
    user32 = None
    kernel32 = None

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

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

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_u",)
    _fields_ = [("type", wintypes.DWORD), ("_u", _INPUT_UNION)]


# Map browser KeyboardEvent.key / common names -> Windows Virtual-Key code
KEY_TO_VK: dict[str, int] = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "shift": 0x10,
    "control": 0x11,
    "ctrl": 0x11,
    "alt": 0x12,
    "pause": 0x13,
    "capslock": 0x14,
    "escape": 0x1B,
    "esc": 0x1B,
    "space": 0x20,
    " ": 0x20,
    "pageup": 0x21,
    "pagedown": 0x22,
    "end": 0x23,
    "home": 0x24,
    "arrowleft": 0x25,
    "left": 0x25,
    "arrowup": 0x26,
    "up": 0x26,
    "arrowright": 0x27,
    "right": 0x27,
    "arrowdown": 0x28,
    "down": 0x28,
    "printscreen": 0x2C,
    "insert": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "meta": 0x5B,
    "win": 0x5B,
    "lwin": 0x5B,
    "rwin": 0x5C,
    "contextmenu": 0x5D,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
    **{str(i): 0x30 + i for i in range(10)},
    **{chr(c): c - 32 for c in range(ord("a"), ord("z") + 1)},
}

EXTENDED_VKS: frozenset[int] = frozenset(
    {
        0x21,  # PageUp
        0x22,  # PageDown
        0x23,  # End
        0x24,  # Home
        0x25,  # Left
        0x26,  # Up
        0x27,  # Right
        0x28,  # Down
        0x2C,  # PrintScreen
        0x2D,  # Insert
        0x2E,  # Delete
        0x5B,  # LWin
        0x5C,  # RWin
        0x5D,  # Apps
    }
)


def _require_windows() -> None:
    if os.name != "nt" or user32 is None or kernel32 is None:
        raise RuntimeError("Native input/clipboard tools are only supported on Windows.")


def _send_inputs(items: list[INPUT]) -> int:
    _require_windows()
    arr = (INPUT * len(items))(*items)
    return int(user32.SendInput(len(items), arr, ctypes.sizeof(INPUT)))


def _get_virtual_desktop_bounds() -> tuple[int, int, int, int]:
    """Return `(left, top, width, height)` of the Windows virtual desktop spanning all monitors."""
    if os.name != "nt" or user32 is None:
        return (0, 0, 1920, 1080)
    vx = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    vy = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    vw = max(1, int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)))
    vh = max(1, int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)))
    return (vx, vy, vw, vh)


def _norm_to_abs(
    x_norm: float,
    y_norm: float,
    monitor_rect: tuple[int, int, int, int] | None = None,
    virtual_bounds: tuple[int, int, int, int] | None = None,
) -> tuple[int, int, int]:
    """Convert normalized (0..1) coordinates on a specific monitor to Win32 absolute coordinates.

    Returns `(dx, dy, extra_flags)` where `extra_flags` includes `MOUSEEVENTF_VIRTUALDESK`
    when mapping across a multi-monitor virtual desktop.
    """
    cx = max(0.0, min(1.0, float(x_norm)))
    cy = max(0.0, min(1.0, float(y_norm)))

    if monitor_rect is None:
        return int(round(cx * 65535)), int(round(cy * 65535)), 0

    ml, mt, mw, mh = monitor_rect
    vx, vy, vw, vh = virtual_bounds if virtual_bounds is not None else _get_virtual_desktop_bounds()
    px = ml + cx * max(1, mw - 1)
    py = mt + cy * max(1, mh - 1)
    dx = max(0, min(65535, int(round(((px - vx) / max(1, vw - 1)) * 65535))))
    dy = max(0, min(65535, int(round(((py - vy) / max(1, vh - 1)) * 65535))))
    return dx, dy, MOUSEEVENTF_VIRTUALDESK


def _resolve_monitor_rect(monitor: int | None) -> tuple[int, int, int, int] | None:
    if os.name != "nt":
        return None
    from laptop_mcp.screen_tools import get_monitor_rect, stream_manager

    if monitor is None:
        return stream_manager.get_capture_rect()
    return get_monitor_rect(monitor)


def mouse_move(x_norm: float, y_norm: float, monitor: int | None = None) -> dict[str, Any]:
    """Move cursor to normalized screen coordinates (0.0..1.0) on the target monitor."""
    dx, dy, vflag = _norm_to_abs(x_norm, y_norm, _resolve_monitor_rect(monitor))
    inp = INPUT(
        type=INPUT_MOUSE,
        mi=MOUSEINPUT(
            dx=dx,
            dy=dy,
            mouseData=0,
            dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | vflag,
            time=0,
            dwExtraInfo=0,
        ),
    )
    _send_inputs([inp])
    return {"ok": True, "x": round(x_norm, 4), "y": round(y_norm, 4), "monitor": monitor}


def mouse_action(
    action: Literal["move", "down", "up", "click", "dblclick"],
    x_norm: float,
    y_norm: float,
    button: Literal["left", "right", "middle"] = "left",
    monitor: int | None = None,
) -> dict[str, Any]:
    """Perform mouse move, button down/up, click, or double-click at normalized coords on target monitor."""
    dx, dy, vflag = _norm_to_abs(x_norm, y_norm, _resolve_monitor_rect(monitor))

    down_flag, up_flag = {
        "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
        "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
        "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
    }[button]

    move_flags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | vflag
    items: list[INPUT] = []

    if action == "move":
        items.append(INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=dx, dy=dy, mouseData=0, dwFlags=move_flags, time=0, dwExtraInfo=0)))
    elif action == "down":
        items.append(INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=dx, dy=dy, mouseData=0, dwFlags=move_flags | down_flag, time=0, dwExtraInfo=0)))
    elif action == "up":
        items.append(INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=dx, dy=dy, mouseData=0, dwFlags=move_flags | up_flag, time=0, dwExtraInfo=0)))
    elif action == "click":
        items.append(INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=dx, dy=dy, mouseData=0, dwFlags=move_flags | down_flag, time=0, dwExtraInfo=0)))
        items.append(INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=dx, dy=dy, mouseData=0, dwFlags=move_flags | up_flag, time=0, dwExtraInfo=0)))
    elif action == "dblclick":
        for _ in range(2):
            items.append(INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=dx, dy=dy, mouseData=0, dwFlags=move_flags | down_flag, time=0, dwExtraInfo=0)))
            items.append(INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=dx, dy=dy, mouseData=0, dwFlags=move_flags | up_flag, time=0, dwExtraInfo=0)))

    _send_inputs(items)
    return {"ok": True, "action": action, "button": button, "x": round(x_norm, 4), "y": round(y_norm, 4), "monitor": monitor}


def mouse_scroll(
    delta: int,
    x_norm: float | None = None,
    y_norm: float | None = None,
    monitor: int | None = None,
) -> dict[str, Any]:
    """Scroll mouse wheel vertically (`delta > 0` scrolls up, `delta < 0` scrolls down)."""
    items: list[INPUT] = []
    if x_norm is not None and y_norm is not None:
        dx, dy, vflag = _norm_to_abs(x_norm, y_norm, _resolve_monitor_rect(monitor))
        items.append(
            INPUT(
                type=INPUT_MOUSE,
                mi=MOUSEINPUT(
                    dx=dx,
                    dy=dy,
                    mouseData=0,
                    dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | vflag,
                    time=0,
                    dwExtraInfo=0,
                ),
            )
        )
    wheel = max(-1200, min(1200, int(delta)))
    items.append(
        INPUT(
            type=INPUT_MOUSE,
            mi=MOUSEINPUT(dx=0, dy=0, mouseData=wintypes.DWORD(wheel & 0xFFFFFFFF), dwFlags=MOUSEEVENTF_WHEEL, time=0, dwExtraInfo=0),
        )
    )
    _send_inputs(items)
    return {"ok": True, "delta": wheel}


def _vk_input(vk: int, key_up: bool = False) -> INPUT:
    flags = KEYEVENTF_KEYUP if key_up else 0
    if vk in EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    scan = int(user32.MapVirtualKeyW(vk, 0)) if user32 else 0
    return INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0))


def _unicode_inputs(text: str) -> list[INPUT]:
    """Generate KEYEVENTF_UNICODE key down/up pairs (layout-independent, supports Cyrillic!)."""
    items: list[INPUT] = []
    encoded = text.encode("utf-16-le")
    for i in range(0, len(encoded), 2):
        code_unit = int.from_bytes(encoded[i : i + 2], "little")
        items.append(INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=0, wScan=code_unit, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)))
        items.append(INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=0, wScan=code_unit, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)))
    return items


def type_text(text: str) -> dict[str, Any]:
    """Type arbitrary Unicode text (Latin, Cyrillic, symbols) regardless of laptop keyboard layout."""
    if not text:
        return {"ok": True, "length": 0}
    _require_windows()
    # Send in chunks so SendInput stays snappy
    chunk_size = 64
    for start in range(0, len(text), chunk_size):
        chunk = text[start : start + chunk_size]
        items: list[INPUT] = []
        for ch in chunk:
            if ch == "\n":
                items.append(_vk_input(0x0D, False))
                items.append(_vk_input(0x0D, True))
            elif ch == "\t":
                items.append(_vk_input(0x09, False))
                items.append(_vk_input(0x09, True))
            elif ch == "\r":
                continue
            else:
                items.extend(_unicode_inputs(ch))
        if items:
            _send_inputs(items)
    return {"ok": True, "length": len(text)}


def key_press(
    key: str,
    action: Literal["press", "down", "up"] = "press",
    ctrl: bool = False,
    alt: bool = False,
    shift: bool = False,
    meta: bool = False,
) -> dict[str, Any]:
    """Send a single key or modifier combo (e.g., Enter, ArrowUp, Ctrl+C, or a Unicode char)."""
    _require_windows()
    norm = key.strip()
    lower = norm.lower()

    # Plain printable single character with NO Ctrl/Alt/Meta -> Unicode typing (supports Cyrillic!)
    if len(norm) == 1 and not (ctrl or alt or meta) and action == "press" and lower not in {" ", "\t", "\n"}:
        _send_inputs(_unicode_inputs(norm))
        return {"ok": True, "key": norm, "mode": "unicode"}

    vk = KEY_TO_VK.get(lower)
    if vk is None:
        if len(norm) == 1 and action == "press":
            _send_inputs(_unicode_inputs(norm))
            return {"ok": True, "key": norm, "mode": "unicode"}
        raise ValueError(f"Unsupported key name: {key!r}")

    mods: list[int] = []
    if ctrl and vk != 0x11:
        mods.append(0x11)
    if alt and vk != 0x12:
        mods.append(0x12)
    if shift and vk != 0x10:
        mods.append(0x10)
    if meta and vk not in (0x5B, 0x5C):
        mods.append(0x5B)

    items: list[INPUT] = []
    if action == "press":
        for m in mods:
            items.append(_vk_input(m, False))
        items.append(_vk_input(vk, False))
        items.append(_vk_input(vk, True))
        for m in reversed(mods):
            items.append(_vk_input(m, True))
    elif action == "down":
        items.append(_vk_input(vk, False))
    elif action == "up":
        items.append(_vk_input(vk, True))

    _send_inputs(items)
    return {"ok": True, "key": key, "vk": vk, "action": action}


def send_hotkey(keys: list[str]) -> dict[str, Any]:
    """Press a hotkey chord simultaneously (e.g. ['ctrl', 'shift', 'esc'] or ['win', 'r'])."""
    _require_windows()
    if not keys:
        raise ValueError("keys list must not be empty.")
    vks: list[int] = []
    for k in keys:
        vk = KEY_TO_VK.get(k.strip().lower())
        if vk is None:
            raise ValueError(f"Unknown key in hotkey: {k!r}")
        vks.append(vk)

    items = [_vk_input(vk, False) for vk in vks] + [_vk_input(vk, True) for vk in reversed(vks)]
    _send_inputs(items)
    return {"ok": True, "keys": keys}


def clipboard_get() -> dict[str, Any]:
    """Read UTF-16 text from the Windows clipboard."""
    _require_windows()
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL

    for _ in range(5):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        raise RuntimeError("Could not open Windows clipboard.")

    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return {"text": "", "length": 0}
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return {"text": "", "length": 0}
        try:
            text = ctypes.wstring_at(ptr)
            return {"text": text, "length": len(text)}
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def clipboard_set(text: str) -> dict[str, Any]:
    """Write UTF-16 text into the Windows clipboard."""
    _require_windows()
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL

    data = (text + "\0").encode("utf-16-le")

    for _ in range(5):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        raise RuntimeError("Could not open Windows clipboard.")

    try:
        user32.EmptyClipboard()
        h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not h_mem:
            raise MemoryError("GlobalAlloc failed for clipboard text.")
        ptr = kernel32.GlobalLock(h_mem)
        if not ptr:
            raise RuntimeError("GlobalLock failed for clipboard text.")
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            kernel32.GlobalUnlock(h_mem)
        if not user32.SetClipboardData(CF_UNICODETEXT, h_mem):
            raise RuntimeError("SetClipboardData failed.")
        return {"ok": True, "length": len(text)}
    finally:
        user32.CloseClipboard()
