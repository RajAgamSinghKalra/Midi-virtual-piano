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
    user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
    user32.GetAsyncKeyState.restype = ctypes.c_short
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
    "numpad0": 0x60,
    "numpad1": 0x61,
    "numpad2": 0x62,
    "numpad3": 0x63,
    "numpad4": 0x64,
    "numpad5": 0x65,
    "numpad6": 0x66,
    "numpad7": 0x67,
    "numpad8": 0x68,
    "numpad9": 0x69,
    "numpad_add": 0x6B,
    "numpad_plus": 0x6B,
    "numpad_subtract": 0x6D,
    "numpad_minus": 0x6D,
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
        self._hotkeys: dict[int, tuple[str, int, HotkeySpec, object]] = {}
        self._hotkey_ids_by_name: dict[str, int] = {}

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

    def register_named_hotkey(self, name: str, expression: str, hwnd: int, callback=None) -> HotkeySpec:
        self._ensure_windows()
        if not hwnd:
            raise InputBackendError("A live window handle is required to register the hotkey.")
        action = str(name or "").strip()
        if not action:
            raise InputBackendError("A hotkey action name is required.")
        spec = parse_hotkey(expression)
        with self._lock:
            self.unregister_hotkey(action)
            used_specs = {(item[2].modifiers, item[2].vk): item[0] for item in self._hotkeys.values()}
            conflict = used_specs.get((spec.modifiers, spec.vk))
            if conflict:
                raise InputBackendError(f"Hotkey {expression!r} is already assigned to {conflict!r}.")
            hotkey_id = HOTKEY_ID
            while hotkey_id in self._hotkeys:
                hotkey_id += 1
            ok = user32.RegisterHotKey(wintypes.HWND(hwnd), hotkey_id, spec.modifiers, spec.vk)
            if not ok:
                _raise_last_error(f"RegisterHotKey({expression!r})")
            self._hotkeys[hotkey_id] = (action, int(hwnd), spec, callback)
            self._hotkey_ids_by_name[action] = hotkey_id
        return spec

    def register_hotkey(self, expression: str, hwnd: int, callback=None) -> HotkeySpec:
        return self.register_named_hotkey("toggle", expression, hwnd, callback)

    def unregister_hotkey(self, name: str | None = None) -> None:
        if sys.platform != "win32" or user32 is None:
            return
        with self._lock:
            if name is None:
                hotkey_ids = list(self._hotkeys)
            else:
                hotkey_id = self._hotkey_ids_by_name.get(str(name))
                hotkey_ids = [hotkey_id] if hotkey_id is not None else []
            for hotkey_id in hotkey_ids:
                action, hwnd, _spec, _callback = self._hotkeys.pop(hotkey_id)
                user32.UnregisterHotKey(wintypes.HWND(hwnd), hotkey_id)
                self._hotkey_ids_by_name.pop(action, None)

    def dispatch_hotkey(self, hotkey_id: int) -> bool:
        item = self._hotkeys.get(int(hotkey_id))
        if item is None:
            return False
        callback = item[3]
        if callback:
            callback()
        return True

    def is_hotkey_down(self, expression: str | HotkeySpec) -> bool:
        self._ensure_windows()
        spec = expression if isinstance(expression, HotkeySpec) else parse_hotkey(expression)
        return bool(int(user32.GetAsyncKeyState(int(spec.vk))) & 0x8000)

    def registered_hotkeys(self) -> dict[str, HotkeySpec]:
        with self._lock:
            return {item[0]: item[2] for item in self._hotkeys.values()}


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


def register_named_hotkey(name: str, expression: str, hwnd: int, callback=None) -> HotkeySpec:
    return get_backend().register_named_hotkey(name, expression, hwnd, callback)


def unregister_hotkey(name: str | None = None) -> None:
    if _backend is not None:
        _backend.unregister_hotkey(name)


def dispatch_hotkey(hotkey_id: int) -> bool:
    return _backend.dispatch_hotkey(hotkey_id) if _backend is not None else False


def is_hotkey_down(expression: str | HotkeySpec) -> bool:
    return get_backend().is_hotkey_down(expression)


def validate_hotkey_bindings(bindings: dict[str, str]) -> dict[str, HotkeySpec]:
    parsed: dict[str, HotkeySpec] = {}
    used: dict[tuple[int, int], str] = {}
    for name, expression in bindings.items():
        spec = parse_hotkey(expression)
        signature = (spec.modifiers, spec.vk)
        if signature in used:
            raise InputBackendError(
                f"Hotkey {expression!r} is assigned to both {used[signature]!r} and {name!r}."
            )
        used[signature] = name
        parsed[name] = spec
    return parsed
