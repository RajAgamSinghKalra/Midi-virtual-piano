from __future__ import annotations

from dataclasses import dataclass
import ctypes
import sys
import threading
from ctypes import wintypes


class InputBackendError(RuntimeError):
    pass


if sys.platform == "win32":
    user32 = ctypes.WinDLL("user32", use_last_error=True)

    ULONG_PTR = wintypes.WPARAM

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = (
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        )

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = (
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        )

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = (
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        )

    class INPUTUNION(ctypes.Union):
        _fields_ = (
            ("mi", MOUSEINPUT),
            ("ki", KEYBDINPUT),
            ("hi", HARDWAREINPUT),
        )

    class INPUT(ctypes.Structure):
        _fields_ = (("type", wintypes.DWORD), ("union", INPUTUNION))

    user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    user32.SendInput.restype = wintypes.UINT
    user32.VkKeyScanW.argtypes = (wintypes.WCHAR,)
    user32.VkKeyScanW.restype = ctypes.c_short
    user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
    user32.MapVirtualKeyW.restype = wintypes.UINT
    user32.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
    user32.RegisterHotKey.restype = wintypes.BOOL
    user32.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.UnregisterHotKey.restype = wintypes.BOOL
else:
    user32 = None


INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
MAPVK_VK_TO_VSC = 0
VK_SHIFT = 0x10

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
HOTKEY_ID = 0x5650

NAMED_VK = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "delete": 0x2E,
}
NAMED_VK.update({f"f{i}": 0x70 + i - 1 for i in range(1, 25)})


@dataclass(frozen=True)
class HotkeySpec:
    expression: str
    modifiers: int
    vk: int


def _raise_last_error(action: str) -> None:
    code = ctypes.get_last_error()
    raise InputBackendError(f"{action} failed with Windows error {code}.")


def _char_vk(char: str) -> tuple[int, bool]:
    if sys.platform != "win32":
        raise InputBackendError("Keyboard input is only supported on Windows.")
    if len(char) != 1:
        raise InputBackendError(f"Unsupported key: {char!r}")
    result = int(user32.VkKeyScanW(char))
    if result == -1:
        raise InputBackendError(f"Unsupported key: {char!r}")
    vk = result & 0xFF
    shift_state = (result >> 8) & 0xFF
    return vk, bool(shift_state & 0x01)


def _vk_scan_code(vk: int) -> int:
    if sys.platform != "win32":
        raise InputBackendError("Keyboard input is only supported on Windows.")
    scan = int(user32.MapVirtualKeyW(int(vk), MAPVK_VK_TO_VSC))
    if scan <= 0:
        raise InputBackendError(f"Unsupported virtual key scan code: {vk!r}")
    return scan


def _vk_for_hotkey_key(part: str) -> int:
    key = part.lower().strip()
    if key in NAMED_VK:
        return NAMED_VK[key]
    if len(key) == 1:
        return _char_vk(key)[0]
    raise InputBackendError(f"Unsupported hotkey key: {part!r}")


def parse_hotkey(expression: str) -> HotkeySpec:
    modifiers = 0
    key_part = ""
    for raw in (expression or "").lower().split("+"):
        part = raw.strip()
        if not part:
            continue
        if part in ("ctrl", "control"):
            modifiers |= MOD_CONTROL
        elif part == "alt":
            modifiers |= MOD_ALT
        elif part == "shift":
            modifiers |= MOD_SHIFT
        elif part in ("cmd", "meta", "win", "windows"):
            modifiers |= MOD_WIN
        else:
            key_part = part
    if not key_part:
        key_part = "f4"
    return HotkeySpec(expression=expression or "f4", modifiers=modifiers | MOD_NOREPEAT, vk=_vk_for_hotkey_key(key_part))


class KeyboardBackend:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._active_scans: set[int] = set()
        self._hotkey_hwnd: int | None = None
        self._hotkey_id = HOTKEY_ID
        self._hotkey_spec: HotkeySpec | None = None
        self.hotkey_callback = None

    def _ensure_windows(self) -> None:
        if sys.platform != "win32" or user32 is None:
            raise InputBackendError("Keyboard input is only supported on Windows.")

    def _send_scan(self, scan_code: int, key_up: bool = False) -> None:
        self._ensure_windows()
        event = INPUT()
        event.type = INPUT_KEYBOARD
        flags = KEYEVENTF_SCANCODE | (KEYEVENTF_KEYUP if key_up else 0)
        event.union.ki = KEYBDINPUT(wVk=0, wScan=int(scan_code), dwFlags=flags, time=0, dwExtraInfo=0)
        sent = user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(INPUT))
        if sent != 1:
            _raise_last_error("SendInput")

    def send_key_down(self, key: str) -> None:
        vk, shifted = _char_vk(key)
        scan = _vk_scan_code(vk)
        shift_scan = _vk_scan_code(VK_SHIFT)
        with self._lock:
            if shifted:
                self._send_scan(shift_scan, False)
            self._send_scan(scan, False)
            self._active_scans.add(scan)
            if shifted:
                self._send_scan(shift_scan, True)

    def send_key_up(self, key: str) -> None:
        vk, _shifted = _char_vk(key)
        scan = _vk_scan_code(vk)
        with self._lock:
            self._send_scan(scan, True)
            self._active_scans.discard(scan)

    def press(self, key: str) -> None:
        self.send_key_down(key)

    def release(self, key: str) -> None:
        self.send_key_up(key)

    def release_all(self) -> None:
        with self._lock:
            for scan in list(self._active_scans):
                try:
                    self._send_scan(scan, True)
                finally:
                    self._active_scans.discard(scan)
            self._send_scan(_vk_scan_code(VK_SHIFT), True)

    def register_hotkey(self, expression: str, hwnd: int, callback=None) -> HotkeySpec:
        self._ensure_windows()
        if not hwnd:
            raise InputBackendError("A live window handle is required to register the hotkey.")
        spec = parse_hotkey(expression)
        with self._lock:
            self.unregister_hotkey()
            ok = user32.RegisterHotKey(wintypes.HWND(hwnd), self._hotkey_id, spec.modifiers, spec.vk)
            if not ok:
                _raise_last_error(f"RegisterHotKey({expression!r})")
            self._hotkey_hwnd = int(hwnd)
            self._hotkey_spec = spec
            self.hotkey_callback = callback
        return spec

    def unregister_hotkey(self) -> None:
        if sys.platform != "win32" or user32 is None:
            return
        with self._lock:
            if self._hotkey_hwnd:
                user32.UnregisterHotKey(wintypes.HWND(self._hotkey_hwnd), self._hotkey_id)
            self._hotkey_hwnd = None
            self._hotkey_spec = None
            self.hotkey_callback = None

    def dispatch_hotkey(self, hotkey_id: int) -> bool:
        if int(hotkey_id) != self._hotkey_id:
            return False
        callback = self.hotkey_callback
        if callback:
            callback()
        return True


_backend: KeyboardBackend | None = None


def get_backend() -> KeyboardBackend:
    global _backend
    if _backend is None:
        _backend = KeyboardBackend()
    return _backend


def press(key: str) -> None:
    get_backend().press(key)


def release(key: str) -> None:
    get_backend().release(key)


def release_all() -> None:
    if _backend is not None:
        _backend.release_all()


def register_hotkey(expression: str, hwnd: int, callback=None) -> HotkeySpec:
    return get_backend().register_hotkey(expression, hwnd, callback)


def unregister_hotkey() -> None:
    if _backend is not None:
        _backend.unregister_hotkey()


def dispatch_hotkey(hotkey_id: int) -> bool:
    return _backend.dispatch_hotkey(hotkey_id) if _backend is not None else False
