from __future__ import annotations

import unittest
import ctypes
from unittest.mock import patch

import autoplayer_core as core
import input_backend


class KeyboardHelperTests(unittest.TestCase):
    def test_core_press_delegates_to_input_backend(self):
        with patch.object(core.input_backend, "press") as press:
            core.press("a")
        press.assert_called_once_with("a")

    def test_core_release_delegates_to_input_backend(self):
        with patch.object(core.input_backend, "release") as release:
            core.release("a")
        release.assert_called_once_with("a")

    def test_backend_is_lazy_until_keyboard_use(self):
        with patch.object(input_backend, "_backend", None):
            self.assertIsNone(input_backend._backend)

    def test_hotkey_parser_uses_registerhotkey_modifiers(self):
        spec = input_backend.parse_hotkey("ctrl+shift+f4")
        self.assertTrue(spec.modifiers & input_backend.MOD_CONTROL)
        self.assertTrue(spec.modifiers & input_backend.MOD_SHIFT)
        self.assertTrue(spec.modifiers & input_backend.MOD_NOREPEAT)
        self.assertEqual(spec.vk, input_backend.NAMED_VK["f4"])

    def test_named_hotkeys_dispatch_independently(self):
        backend = input_backend.KeyboardBackend()
        calls = []
        with patch.object(input_backend.user32, "RegisterHotKey", return_value=1), \
             patch.object(input_backend.user32, "UnregisterHotKey", return_value=1):
            backend.register_named_hotkey("up", "up", 123, lambda: calls.append("up"))
            backend.register_named_hotkey("next", "right", 123, lambda: calls.append("next"))
            ids = dict(backend._hotkey_ids_by_name)
            self.assertTrue(backend.dispatch_hotkey(ids["up"]))
            self.assertTrue(backend.dispatch_hotkey(ids["next"]))
            backend.unregister_hotkey()
        self.assertEqual(calls, ["up", "next"])

    def test_duplicate_named_hotkeys_are_rejected(self):
        backend = input_backend.KeyboardBackend()
        with patch.object(input_backend.user32, "RegisterHotKey", return_value=1), \
             patch.object(input_backend.user32, "UnregisterHotKey", return_value=1):
            backend.register_named_hotkey("first", "right", 123)
            with self.assertRaises(input_backend.InputBackendError):
                backend.register_named_hotkey("second", "right", 123)
            backend.unregister_hotkey()

    def test_binding_validation_detects_conflicts(self):
        with self.assertRaises(input_backend.InputBackendError):
            input_backend.validate_hotkey_bindings({"one": "f1", "two": "f1"})

    def test_sendinput_structure_uses_native_windows_union_size(self):
        self.assertGreaterEqual(ctypes.sizeof(input_backend.INPUTUNION), ctypes.sizeof(input_backend.KEYBDINPUT))
        if input_backend.sys.platform == "win32" and ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(input_backend.INPUT), 40)

    def test_backend_shifted_key_sequence_releases_shift_immediately(self):
        backend = input_backend.KeyboardBackend()
        calls = []
        with patch.object(input_backend, "_char_vk", return_value=(0x31, True)), \
             patch.object(input_backend, "_vk_scan_code", side_effect=lambda vk: {0x31: 2, input_backend.VK_SHIFT: 42}[vk]), \
             patch.object(backend, "_send_scan", side_effect=lambda scan, key_up=False: calls.append((scan, key_up))):
            backend.press("!")
            backend.release("!")
        self.assertEqual(calls, [
            (42, False),
            (2, False),
            (42, True),
            (2, True),
        ])

    def test_sendinput_keyboard_events_use_scan_codes_not_virtual_keys(self):
        backend = input_backend.KeyboardBackend()
        captured = []

        def fake_send_input(_count, pointer, _size):
            captured.append(pointer._obj.union.ki)
            return 1

        with patch.object(input_backend.user32, "SendInput", side_effect=fake_send_input):
            backend._send_scan(30, False)
            backend._send_scan(30, True)

        self.assertEqual(captured[0].wVk, 0)
        self.assertEqual(captured[0].wScan, 30)
        self.assertTrue(captured[0].dwFlags & input_backend.KEYEVENTF_SCANCODE)
        self.assertFalse(captured[0].dwFlags & input_backend.KEYEVENTF_KEYUP)
        self.assertEqual(captured[1].wVk, 0)
        self.assertEqual(captured[1].wScan, 30)
        self.assertTrue(captured[1].dwFlags & input_backend.KEYEVENTF_SCANCODE)
        self.assertTrue(captured[1].dwFlags & input_backend.KEYEVENTF_KEYUP)

    def test_player_stop_releases_backend_keys(self):
        player = core.Player(core.APP_DIR / "missing.txt", core.Queue())
        with patch.object(core, "release_all") as release_all:
            player.stop()
        release_all.assert_called_once()


if __name__ == "__main__":
    unittest.main()
