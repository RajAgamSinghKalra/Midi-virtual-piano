from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("VP_AUTOPLAYER_DISABLE_HOTKEYS", "1")
os.environ.setdefault("VP_AUTOPLAYER_DATA_DIR", tempfile.mkdtemp(prefix="midi-virtual-piano-qt-tests-"))

try:
    from PySide6.QtCore import QEvent, QPoint, QRect, Qt
    from PySide6.QtWidgets import QApplication, QAbstractItemView, QHeaderView
except Exception as exc:  # pragma: no cover - dependency skip
    raise unittest.SkipTest(f"PySide6 is not installed: {exc}")

import gui

_QT_TEST_DATA_DIR = Path(os.environ["VP_AUTOPLAYER_DATA_DIR"])
gui.core.USER_DATA_DIR = _QT_TEST_DATA_DIR
gui.core.DATA_FILE = _QT_TEST_DATA_DIR / "vp_autoplayer.json"


class FakeSearchProvider:
    license_confidence = "unknown"

    def __init__(self, name: str, delay: float = 0.0, fail: bool = False):
        self.name = name
        self.delay = delay
        self.fail = fail

    def search(self, query: str):
        time.sleep(self.delay)
        if self.fail:
            raise RuntimeError(f"{self.name} failed")
        return [gui.MidiSearchResult(
            title=f"{self.name} {query}",
            source=self.name,
            url=f"https://example.com/{self.name}",
            import_mode="open_in_browser",
        )]


class FakeDownloadProvider:
    name = "Downloader"
    base_url = "https://example.com"

    def __init__(self, delay: float = 0.0, fail: bool = False):
        self.delay = delay
        self.fail = fail

    def download(self, result, output_dir):
        time.sleep(self.delay)
        if self.fail:
            raise RuntimeError("download failed")
        path = Path(output_dir) / "downloaded.mid"
        path.write_bytes(b"MThd\x00\x00\x00\x06\x00\x00\x00\x01\x00`MTrk\x00\x00\x00\x04\x00\xff/\x00")
        return path


class QtGuiSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt_app = QApplication.instance() or QApplication([])

    def setUp(self):
        gui.CFG.ui_last_page = "midi"
        gui.CFG.favorite_songs = []
        gui.CFG.theme = "dark"
        gui.CFG.always_on_top = True
        gui.CFG.converted_song = None
        gui.CFG.conversion_preset = "balanced"
        gui.CFG.conversion_transpose = 0
        gui.CFG.conversion_min_duration = 0.06
        gui.CFG.conversion_chord_merge = 0.03
        gui.CFG.conversion_max_keys = 6
        gui.CFG.conversion_range_handling = "octave_shift"
        gui.CFG.conversion_arrangement = "auto"
        gui.CFG.conversion_instrument_filter = "auto"
        gui.CFG.conversion_max_duration = 0.35
        gui.CFG.conversion_hold_scale = 0.55
        gui.CFG.conversion_ignore_drums = True
        gui.CFG.conversion_track = ""
        gui.CFG.search_mode_filter = "All"
        gui.CFG.search_license_filter = "All"
        gui.CFG.last_search_query = ""
        gui.CFG.search_sort_column = -1
        gui.CFG.search_sort_desc = False
        gui.CFG.search_column_widths = []
        gui.CFG.enabled_providers = []
        gui.CFG.enabled_providers_configured = False
        gui.CFG.library_sort = "favorite_title"
        gui.CFG.library_favorites_only = False
        gui.CFG.library_column_widths = []
        gui.CFG.dismissed_legacy_library_notice = False
        gui.CFG.song_library_folder = None
        gui.CFG.humanizer_enabled = False
        gui.CFG.humanizer_preset = "natural"
        gui.CFG.humanizer_intensity = 35
        gui.CFG.humanizer_timing = True
        gui.CFG.humanizer_hold = True
        gui.CFG.humanizer_chord_spread = True
        gui.CFG.humanizer_phrase_drift = True
        gui.CFG.humanizer_wrong_notes = True
        gui.CFG.humanizer_repeat_performance = False
        gui.CFG.humanizer_seed = 1
        gui.CFG.playback_speed = 1.0
        gui.CFG.quick_switch_song = None
        gui.CFG.quick_switch_hotkey = "f1"
        gui.CFG.speed_up_hotkey = "up"
        gui.CFG.speed_down_hotkey = "down"
        gui.CFG.skip_next_hotkey = "right"
        gui.CFG.auto_skip_silence = False
        gui.CFG.auto_skip_threshold = 3.0
        self.window = gui.App(start_hotkeys=False, persist_on_close=False)

    def tearDown(self):
        self.window.close()
        self.qt_app.processEvents()

    def wait_until(self, predicate, timeout: float = 2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.qt_app.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        return False

    def test_midi_page_is_default(self):
        self.assertEqual(self.window.current_page_key, "midi")
        self.assertTrue(self.window.nav_buttons["midi"].isChecked())

    def test_app_startup_does_not_make_network_requests(self):
        with patch("midi_sources.base.requests.get") as get:
            extra = gui.App(start_hotkeys=False, persist_on_close=False)
            try:
                self.qt_app.processEvents()
            finally:
                extra.close()
        get.assert_not_called()

    def test_app_startup_without_hotkeys_does_not_initialize_input_backend(self):
        with patch.object(gui.input_backend, "_backend", None):
            extra = gui.App(start_hotkeys=False, persist_on_close=False)
            try:
                self.qt_app.processEvents()
            finally:
                extra.close()
            self.assertIsNone(gui.input_backend._backend)

    def test_hotkey_registration_uses_input_backend(self):
        with patch.dict(os.environ, {"VP_AUTOPLAYER_DISABLE_HOTKEYS": "0"}), \
             patch("gui.input_backend.register_hotkey") as register_hotkey, \
             patch("gui.input_backend.unregister_hotkey"):
            extra = gui.App(start_hotkeys=True, persist_on_close=False)
            try:
                register_hotkey.assert_called()
                self.assertTrue(extra.hotkey_registered)
            finally:
                extra.close()

    def test_stop_player_releases_backend_keys(self):
        with patch("gui.core.release_all") as release_all:
            self.window.stop_player()
        release_all.assert_called_once()

    def test_sidebar_pages_exist(self):
        self.assertEqual(set(self.window.page_keys), {"midi", "humanizer", "search", "library", "sheets", "settings"})
        for key in self.window.page_keys:
            self.assertIn(key, self.window.pages)

    def test_humanizer_page_and_footer_controls_exist(self):
        self.assertIn("humanizer", self.window.pages)
        self.assertFalse(self.window.humanizer_enable_check.isChecked())
        self.assertEqual(self.window.humanizer_intensity_slider.value(), 35)
        self.assertEqual(self.window.humanizer_intensity_slider.singleStep(), 1)
        self.assertEqual(self.window.humanizer_intensity_slider.pageStep(), 5)
        self.assertEqual(self.window.humanizer_intensity_slider.tickInterval(), 5)
        self.assertEqual(self.window.playback.speed_slider.value(), 100)
        self.assertFalse(self.window.playback.humanizer_check.isChecked())

    def test_humanizer_intensity_accepts_five_percent_values(self):
        with patch("gui.core.save_cfg"):
            self.window.humanizer_intensity_slider.setValue(75)

        self.assertEqual(self.window.humanizer_intensity_slider.value(), 75)
        self.assertEqual(gui.CFG.humanizer_intensity, 75)
        self.assertEqual(self.window.humanizer_intensity_value.text(), "75%")

    def test_footer_speed_updates_active_timed_player(self):
        class FakeTimed:
            def __init__(self):
                self.values = []

            def set_speed(self, value):
                self.values.append(value)

        fake = FakeTimed()
        with patch("gui.TimedPlayer", FakeTimed):
            self.window.player = fake
            self.window.set_playback_speed(1.35)
        self.assertEqual(gui.CFG.playback_speed, 1.35)
        self.assertEqual(self.window.playback.speed_button.text(), "1.35x")
        self.assertEqual(fake.values, [1.35])
        self.window.player = None

    def test_humanizer_controls_update_config_and_footer(self):
        with patch("gui.core.save_cfg"):
            self.window.humanizer_enable_check.setChecked(True)
            self.window.humanizer_intensity_slider.setValue(62)
            self.window.humanizer_wrong_check.setChecked(False)
        self.assertTrue(gui.CFG.humanizer_enabled)
        self.assertEqual(gui.CFG.humanizer_intensity, 62)
        self.assertFalse(gui.CFG.humanizer_wrong_notes)
        self.assertTrue(self.window.playback.humanizer_check.isChecked())

    def test_settings_wheel_events_scroll_without_changing_controls(self):
        class WheelEvent:
            def __init__(self):
                self.accepted = False

            def type(self):
                return QEvent.Type.Wheel

            def pixelDelta(self):
                return QPoint(0, 0)

            def angleDelta(self):
                return QPoint(0, -120)

            def accept(self):
                self.accepted = True

        control = self.window.default_max_keys_spin
        original = control.value()
        event = WheelEvent()
        self.assertTrue(self.window.eventFilter(control, event))
        self.assertTrue(event.accepted)
        self.assertEqual(control.value(), original)

    def test_provider_selection_is_saved_immediately_and_all_disabled_is_preserved(self):
        first_name, first_check = next(iter(self.window.provider_checks.items()))
        self.window.persist_on_close = True
        try:
            with patch("gui.core.save_cfg") as save_cfg:
                first_check.setChecked(False)
        finally:
            self.window.persist_on_close = False
        self.assertTrue(gui.CFG.enabled_providers_configured)
        self.assertNotIn(first_name, gui.CFG.enabled_providers)
        save_cfg.assert_called_once()

        for check in self.window.provider_checks.values():
            check.blockSignals(True)
            check.setChecked(False)
            check.blockSignals(False)
        self.window.provider_selection_changed()
        self.assertEqual(gui.CFG.enabled_providers, [])
        self.assertEqual(self.window._active_providers(), [])

    def test_missing_alternate_song_is_cleared_without_popup(self):
        self.window.close()
        gui.CFG.quick_switch_song = Path(tempfile.gettempdir()) / "missing-alternate.json"
        self.window = gui.App(start_hotkeys=False, persist_on_close=False)
        self.assertIsNone(gui.CFG.quick_switch_song)
        self.assertEqual(self.window.quick_switch_song_label.text(), "No alternate song selected")

    def test_quick_switch_restores_original_song_and_position(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        original = Path(tmp.name) / "original.json"
        alternate = Path(tmp.name) / "alternate.json"
        for path, title in ((original, "Original"), (alternate, "Alternate")):
            path.write_text(json.dumps({
                "schema_version": 1,
                "title": title,
                "events": [{"time": 0.0, "keys": ["a"], "duration": 0.1}, {"time": 30.0, "keys": ["s"], "duration": 0.1}],
            }), encoding="utf-8")

        launches = []

        class FakeTimedPlayer:
            def __init__(self, song_path, queue, start_at=0.0, speed=1.0, humanizer_profile=None, humanizer_seed=0, **_kwargs):
                self.song_path = Path(song_path)
                self.start_at = start_at
                self._speed = speed
                self.humanizer_profile = humanizer_profile
                self.humanizer_seed = humanizer_seed
                self.resume_evt = type("Resume", (), {"is_set": lambda self: True})()
                self._alive = False

            def start(self):
                self._alive = True
                launches.append((self.song_path, self.start_at))

            def stop(self):
                self._alive = False

            def is_alive(self):
                return self._alive

            def join(self, timeout=None):
                self._alive = False

            def current_position(self):
                return 12.5

            def speed(self):
                return self._speed

        target = gui.TargetWindow(12345, "Roblox", "Window")
        self.window.live_windows = [target]
        self.window.target_combo.addItem("Roblox", target)
        self.window.target_combo.setCurrentText("Roblox")
        gui.CFG.quick_switch_song = alternate
        with patch("gui.TimedPlayer", FakeTimedPlayer), \
             patch("gui.core.release_all"), \
             patch("gui.core.win32gui.IsWindow", return_value=True), \
             patch("gui.core.win32gui.GetWindowText", return_value="Roblox"):
            self.window.player = FakeTimedPlayer(original, self.window.queue, humanizer_profile=gui.HumanizerProfile())
            self.window.player.start()
            self.window._begin_quick_switch()
            self.assertTrue(self.window._quick_switch_active)
            self.assertEqual(self.window.player.song_path, alternate)
            self.window._end_quick_switch()
            self.assertFalse(self.window._quick_switch_active)
            self.assertEqual(self.window.player.song_path, original)
            self.assertEqual(self.window.player.start_at, 12.5)
            self.window.player = None

        self.assertEqual(launches[-2:], [(alternate, 0.0), (original, 12.5)])

    def test_window_uses_packaged_piano_icon(self):
        self.assertFalse(gui.app_icon().isNull())
        self.assertFalse(self.window.windowIcon().isNull())

    def test_custom_title_bar_replaces_native_chrome(self):
        self.assertTrue(self.window.windowFlags() & Qt.FramelessWindowHint)
        self.assertTrue(self.window.windowFlags() & Qt.WindowStaysOnTopHint)
        self.assertEqual(self.window.title_bar.title_label.text(), "Midi Virtual Piano")
        self.assertEqual(self.window.title_bar.minimize_button.toolTip(), "Minimize")
        self.assertEqual(self.window.title_bar.maximize_button.toolTip(), "Maximize")
        self.assertEqual(self.window.title_bar.close_button.toolTip(), "Close")

    def test_title_bar_maximize_restore_state_sync(self):
        self.window.setWindowState(Qt.WindowMaximized)
        self.qt_app.processEvents()
        self.window.title_bar.sync_window_state()
        self.assertEqual(self.window.title_bar.maximize_button.toolTip(), "Restore")

        self.window.setWindowState(Qt.WindowNoState)
        self.qt_app.processEvents()
        self.window.title_bar.sync_window_state()
        self.assertEqual(self.window.title_bar.maximize_button.toolTip(), "Maximize")

    def test_frameless_resize_helpers_detect_and_apply_edges(self):
        self.window.setGeometry(100, 100, 800, 600)
        rect = self.window.frameGeometry()
        self.assertEqual(set(self.window._resize_edges_at(rect.topLeft())), {"left", "top"})
        self.assertEqual(set(self.window._resize_edges_at(rect.bottomRight())), {"right", "bottom"})

        start = self.window.geometry()
        self.window._manual_resize_edges = ("right", "bottom")
        self.window._manual_resize_start_pos = QPoint(start.right(), start.bottom())
        self.window._manual_resize_start_geometry = QRect(start)
        self.window._apply_manual_resize(QPoint(start.right() + 40, start.bottom() + 30))
        self.assertGreaterEqual(self.window.width(), start.width() + 39)
        self.assertGreaterEqual(self.window.height(), start.height() + 29)

    def test_combo_box_styles_prevent_clipping(self):
        qss = gui.build_theme_qss("dark")
        self.assertIn("QComboBox::drop-down", qss)
        self.assertIn("QComboBox::down-arrow", qss)
        self.assertIn("QComboBox QAbstractItemView", qss)
        self.assertIn("min-height: 28px", qss)
        self.assertIn("padding: 5px 34px 5px 8px", qss)

    def test_search_result_columns_are_manually_resizable(self):
        header = self.window.search_table.horizontalHeader()
        for col in range(self.window.search_table.columnCount()):
            self.assertEqual(header.sectionResizeMode(col), QHeaderView.Interactive)
        self.assertFalse(header.stretchLastSection())
        self.assertEqual(self.window.search_table.horizontalScrollMode(), QAbstractItemView.ScrollPerPixel)

        header.resizeSection(0, 333)
        self.qt_app.processEvents()
        self.assertEqual(gui.CFG.search_column_widths[0], 333)

    def test_search_result_column_widths_restore_from_config(self):
        widths = [310, 120, 121, 122, 123, 80, 81, 140, 150, 82]
        gui.CFG.search_column_widths = widths
        extra = gui.App(start_hotkeys=False, persist_on_close=False)
        try:
            self.assertEqual(
                [extra.search_table.columnWidth(col) for col in range(extra.search_table.columnCount())],
                widths,
            )
        finally:
            extra.close()

    def test_sheet_slider_values_are_visible_and_update_live(self):
        self.window.human_slider.setValue(37)
        self.window.hold_slider.setValue(82)

        self.assertEqual(self.window.human_value_label.text(), "37%")
        self.assertEqual(self.window.hold_value_label.text(), "82%")
        self.assertGreaterEqual(self.window.human_value_label.minimumWidth(), 44)
        self.assertGreaterEqual(self.window.hold_value_label.minimumWidth(), 44)

    def test_refresh_windows_selects_remembered_target_only_when_available(self):
        gui.CFG.target_title = "Roblox"
        self.window.target_combo.setCurrentText("")
        with patch("gui.core.windows", return_value=[(1, "Roblox"), (2, "Other")]):
            self.window.refresh_windows()
        self.assertEqual(self.window.target_combo.currentText(), "Roblox")

        self.window.target_combo.setCurrentText("")
        with patch("gui.core.windows", return_value=[(2, "Other")]):
            self.window.refresh_windows()
        self.assertEqual(self.window.target_combo.currentText(), "")

    def test_play_converted_without_target_shows_required_target_warning(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "song.json"
        path.write_text(json.dumps({
            "schema_version": 1,
            "events": [{"time": 0.0, "keys": ["a"], "duration": 0.1}],
        }), encoding="utf-8")
        self.assertTrue(self.window._set_converted_song_path(path))
        self.window.target_combo.setCurrentText("")

        with patch("gui.QMessageBox.warning") as warning:
            self.window.play_converted()

        warning.assert_called_once()
        self.assertEqual(warning.call_args.args[2], "select a target window before playing")
        self.assertIsNone(self.window.player)

    def test_play_converted_with_stale_target_shows_required_target_warning(self):
        path = Path(tempfile.gettempdir()) / "vp_stale_target_song.json"
        path.write_text(json.dumps({
            "schema_version": 1,
            "title": "Stale Target Song",
            "events": [{"time": 0.0, "keys": ["a"], "duration": 0.1}],
        }), encoding="utf-8")
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        self.assertTrue(self.window._set_converted_song_path(path))
        self.window.target_combo.addItem("Old Roblox", gui.TargetWindow(999999, "Old Roblox", "Window"))
        self.window.target_combo.setCurrentText("Old Roblox")

        with patch("gui.core.win32gui.IsWindow", return_value=False), patch("gui.QMessageBox.warning") as warning:
            self.window.play_converted()

        warning.assert_called_once()
        self.assertEqual(warning.call_args.args[2], "select a target window before playing")
        self.assertIsNone(self.window.player)

    def test_footer_save_disabled_until_converted_song_selected(self):
        self.window.converted_path = None
        self.window._update_midi_labels()
        self.assertFalse(self.window.playback.save_button.isEnabled())

    def test_midi_choose_song_has_search_import_and_saved_dropdown(self):
        self.assertEqual(self.window.search_online_button.text(), "Search Internet")
        self.assertEqual(self.window.import_midi_button.text(), "Import MIDI File")
        self.assertEqual(self.window.open_saved_song_button.text(), "Open Saved Songs")
        self.assertFalse(hasattr(self.window, "saved_song_combo"))
        self.assertFalse(hasattr(self.window, "saved_song_star_button"))
        self.assertFalse(hasattr(self.window, "open_converted_button"))

    def test_local_midi_import_copies_file_and_clears_stale_converted_song(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gui.CFG.song_library_folder = root / "library"
            source = root / "downloaded.mid"
            source.write_bytes(b"MThd\x00\x00\x00\x06\x00\x00\x00\x01\x00`MTrk\x00\x00\x00\x04\x00\xff/\x00")
            stale = root / "stale.json"
            stale.write_text(json.dumps({
                "schema_version": 1,
                "title": "Old Song",
                "events": [{"time": 0.0, "keys": ["a"], "duration": 0.1}],
            }), encoding="utf-8")
            self.window.converted_path = stale
            gui.CFG.converted_song = stale

            with patch("gui.QFileDialog.getOpenFileName", return_value=(str(source), "MIDI files (*.mid *.midi)")):
                self.window.import_local_midi()

            self.assertIsNotNone(self.window.midi_path)
            self.assertEqual(self.window.midi_path.name, "downloaded.mid")
            self.assertEqual(self.window.midi_path.parent, gui.core.imported_songs_dir())
            self.assertTrue(self.window.midi_path.exists())
            self.assertIsNone(self.window.converted_path)
            self.assertIsNone(gui.CFG.converted_song)
            self.assertIn("downloaded.mid", self.window.midi_file_label.text())

    def test_midi_page_uses_footer_for_play_and_save(self):
        self.assertFalse(hasattr(self.window, "play_converted_button"))
        self.assertEqual(self.window.playback.play_button.text(), "Play")
        self.assertEqual(self.window.playback.save_button.text(), "Save Song")
        self.assertFalse(hasattr(self.window.playback, "target_label"))
        self.assertEqual(self.window.playback.state_label.text(), "No song loaded")

    def test_conversion_controls_update_config_when_changed(self):
        self.window.preset_buttons["custom"].setChecked(True)
        self.window._preset_changed()
        self.window.transpose_spin.setValue(-2)
        self.window.min_duration_spin.setValue(0.03)
        self.window.merge_spin.setValue(0.04)
        self.window.max_keys_spin.setValue(7)
        self.window.range_combo.setCurrentText("skip")
        self.window.arrangement_combo.setCurrentText("melody")
        self.window.instrument_combo.setCurrentText("piano")
        self.window.max_duration_spin.setValue(0.45)
        self.window.hold_scale_spin.setValue(0.65)
        self.window.ignore_drums_check.setChecked(False)
        self.window.track_edit.setText("2")

        self.assertEqual(gui.CFG.conversion_preset, "custom")
        self.assertEqual(gui.CFG.conversion_transpose, -2)
        self.assertAlmostEqual(gui.CFG.conversion_min_duration, 0.03)
        self.assertAlmostEqual(gui.CFG.conversion_chord_merge, 0.04)
        self.assertEqual(gui.CFG.conversion_max_keys, 7)
        self.assertEqual(gui.CFG.conversion_range_handling, "skip")
        self.assertEqual(gui.CFG.conversion_arrangement, "melody")
        self.assertEqual(gui.CFG.conversion_instrument_filter, "piano")
        self.assertAlmostEqual(gui.CFG.conversion_max_duration, 0.45)
        self.assertAlmostEqual(gui.CFG.conversion_hold_scale, 0.65)
        self.assertFalse(gui.CFG.conversion_ignore_drums)
        self.assertEqual(gui.CFG.conversion_track, "2")

    def test_conversion_controls_restore_from_config_on_launch(self):
        self.window.close()
        gui.CFG.conversion_preset = "custom"
        gui.CFG.conversion_transpose = -2
        gui.CFG.conversion_min_duration = 0.03
        gui.CFG.conversion_chord_merge = 0.04
        gui.CFG.conversion_max_keys = 7
        gui.CFG.conversion_range_handling = "skip"
        gui.CFG.conversion_arrangement = "melody"
        gui.CFG.conversion_instrument_filter = "piano"
        gui.CFG.conversion_max_duration = 0.45
        gui.CFG.conversion_hold_scale = 0.65
        gui.CFG.conversion_ignore_drums = False
        gui.CFG.conversion_track = "2"

        self.window = gui.App(start_hotkeys=False, persist_on_close=False)

        self.assertTrue(self.window.preset_buttons["custom"].isChecked())
        self.assertFalse(self.window.advanced_group.isHidden())
        self.assertEqual(self.window.transpose_spin.value(), -2)
        self.assertAlmostEqual(self.window.min_duration_spin.value(), 0.03)
        self.assertAlmostEqual(self.window.merge_spin.value(), 0.04)
        self.assertEqual(self.window.max_keys_spin.value(), 7)
        self.assertEqual(self.window.range_combo.currentText(), "skip")
        self.assertEqual(self.window.arrangement_combo.currentText(), "melody")
        self.assertEqual(self.window.instrument_combo.currentText(), "piano")
        self.assertAlmostEqual(self.window.max_duration_spin.value(), 0.45)
        self.assertAlmostEqual(self.window.hold_scale_spin.value(), 0.65)
        self.assertFalse(self.window.ignore_drums_check.isChecked())
        self.assertEqual(self.window.track_edit.text(), "2")

    def test_missing_remembered_converted_song_is_ignored_on_launch(self):
        self.window.close()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        gui.CFG.converted_song = Path(tmp.name) / "missing.json"

        with patch("gui.QMessageBox.warning") as warning:
            self.window = gui.App(start_hotkeys=False, persist_on_close=False)

        warning.assert_not_called()
        self.assertIsNone(self.window.converted_path)
        self.assertIsNone(gui.CFG.converted_song)
        self.assertEqual(self.window.playback.title_label.text(), "No song loaded")
        self.assertFalse(self.window.playback.save_button.isEnabled())

    def test_existing_remembered_converted_song_loads_on_launch(self):
        self.window.close()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "remembered.json"
        path.write_text(json.dumps({
            "schema_version": 1,
            "title": "Remembered Song",
            "events": [{"time": 0.0, "keys": ["a"], "duration": 0.1}],
        }), encoding="utf-8")
        gui.CFG.converted_song = path

        self.window = gui.App(start_hotkeys=False, persist_on_close=False)

        self.assertEqual(self.window.converted_path, path)
        self.assertEqual(self.window.playback.title_label.text(), "Remembered Song (remembered)")
        self.assertTrue(self.window.playback.save_button.isEnabled())

    def test_loading_new_saved_song_stops_old_timed_player_for_footer_play(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        old_path = Path(tmp.name) / "old.json"
        new_path = Path(tmp.name) / "new.json"
        for path, title in ((old_path, "Old"), (new_path, "New")):
            path.write_text(json.dumps({
                "schema_version": 1,
                "title": title,
                "events": [{"time": 0.0, "keys": ["a"], "duration": 0.1}],
            }), encoding="utf-8")

        old_player = gui.TimedPlayer(old_path, self.window.queue)
        self.window.player = old_player

        self.assertTrue(self.window._set_converted_song_path(new_path))

        self.assertTrue(old_player.stop_evt.is_set())
        self.assertIsNone(self.window.player)
        self.assertEqual(self.window.playback.title_label.text(), "New")

        started_paths: list[Path] = []

        class FakeTimedPlayer:
            def __init__(self, song_path, queue, start_at=0.0, **_kwargs):
                self.song_path = Path(song_path)
                self.resume_evt = type("Resume", (), {"is_set": lambda self: True})()

            def start(self):
                started_paths.append(self.song_path)

            def stop(self):
                pass

            def toggle(self):
                pass

        target = gui.TargetWindow(12345, "Roblox", "Window")
        self.window.live_windows = [target]
        self.window.target_combo.addItem("Roblox", target)
        self.window.target_combo.setCurrentText("Roblox")
        with patch("gui.core.win32gui.IsWindow", return_value=True), \
             patch("gui.core.win32gui.GetWindowText", return_value="Roblox"), \
             patch("gui.TimedPlayer", FakeTimedPlayer):
            self.window.toggle_playback()

        self.assertEqual(started_paths, [new_path])

    def test_advanced_controls_only_show_for_custom_preset(self):
        self.window.preset_buttons["balanced"].setChecked(True)
        self.window._preset_changed()
        self.assertTrue(self.window.advanced_group.isHidden())
        self.window.preset_buttons["custom"].setChecked(True)
        self.window._preset_changed()
        self.assertFalse(self.window.advanced_group.isHidden())

    def test_mapping_validation_rejects_converted_song_json(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "converted.json"
        path.write_text(json.dumps({
            "schema_version": 1,
            "events": [{"time": 0.0, "keys": ["a"], "duration": 0.1}],
        }), encoding="utf-8")

        error = self.window._mapping_validation_error(path)
        self.assertIsNotNone(error)
        self.assertIn("converted timed song JSON", error)

    def test_progress_bar_ratio_is_clamped(self):
        self.window.playback.progress.resize(200, 12)
        self.assertEqual(self.window.playback.progress._ratio_from_x(-20), 0.0)
        self.assertAlmostEqual(self.window.playback.progress._ratio_from_x(50), 0.25)
        self.assertEqual(self.window.playback.progress._ratio_from_x(300), 1.0)

    def test_seek_sets_pending_start_for_loaded_timed_song(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "song.json"
        path.write_text(json.dumps({
            "schema_version": 1,
            "events": [
                {"time": 0.0, "keys": ["a"], "duration": 0.1},
                {"time": 10.0, "keys": ["s"], "duration": 2.0},
            ],
        }), encoding="utf-8")

        self.assertTrue(self.window._set_converted_song_path(path))
        self.window.seek_playback(0.5)

        self.assertAlmostEqual(self.window.pending_timed_start, 6.0)
        self.assertAlmostEqual(self.window.current_timed_seconds, 6.0)
        self.assertEqual(self.window.playback.progress.value(), 500)

    def test_library_favorites_are_marked_and_sorted_first(self):
        folder = gui.core.APP_DIR / "songs" / "converted"
        folder.mkdir(parents=True, exist_ok=True)
        old = folder / "zz_test_old.json"
        favorite = folder / "aa_test_favorite.json"
        for path in (old, favorite):
            path.write_text(json.dumps({
                "schema_version": 1,
                "title": path.stem,
                "events": [{"time": 0.0, "keys": ["a"], "duration": 0.1}],
            }), encoding="utf-8")
            self.addCleanup(lambda p=path: p.unlink(missing_ok=True))

        gui.CFG.favorite_songs = [self.window._library_song_key(favorite)]
        self.window.refresh_library()

        first_title = self.window.library_table.item(0, 1).text()
        first_favorite = self.window.library_table.item(0, 0).text()
        self.assertEqual(first_favorite, "⭐")
        self.assertIn("aa test favorite", first_title)

    def test_library_search_filters_cached_metadata_without_rescanning_files(self):
        folder = gui.core.converted_songs_dir()
        path = folder / "cache_search_test.json"
        path.write_text(json.dumps({
            "schema_version": 1,
            "title": "Unique Cached Search Title",
            "events": [{"time": 0.0, "keys": ["a"], "duration": 0.1}],
        }), encoding="utf-8")
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        self.window.refresh_library()

        with patch.object(self.window, "_library_songs", side_effect=AssertionError("filter triggered a disk rescan")):
            self.window.library_filter.setText("Unique Cached Search")
            self.assertTrue(self.wait_until(lambda: self.window.library_table.rowCount() == 1))
        self.assertIn("Unique Cached Search Title", self.window.library_table.item(0, 1).text())

    def test_saved_song_picker_shows_favorites_first_and_distinguishes_duplicate_titles(self):
        folder = gui.core.APP_DIR / "songs" / "converted"
        folder.mkdir(parents=True, exist_ok=True)
        plain = folder / "same.json"
        favorite = folder / "same (1).json"
        for path in (plain, favorite):
            path.write_text(json.dumps({
                "schema_version": 1,
                "title": "Same",
                "events": [{"time": 0.0, "keys": ["a"], "duration": 0.1}],
            }), encoding="utf-8")
            self.addCleanup(lambda p=path: p.unlink(missing_ok=True))

        gui.CFG.favorite_songs = [self.window._library_song_key(favorite)]
        dialog = gui.SavedSongPicker(self.window, self.window._saved_song_paths(), self.window._timed_song_title, self.window._is_favorite_song)
        self.addCleanup(dialog.close)

        items = [dialog.list_widget.item(i).text() for i in range(dialog.list_widget.count())]
        favorite_index = items.index("Same (same (1)) ⭐")
        plain_index = items.index("Same")
        self.assertLess(favorite_index, plain_index)

    def test_library_columns_are_manually_resizable(self):
        header = self.window.library_table.horizontalHeader()
        for col in range(self.window.library_table.columnCount()):
            self.assertEqual(header.sectionResizeMode(col), QHeaderView.Interactive)
        self.assertFalse(header.stretchLastSection())
        self.assertEqual(self.window.library_table.horizontalScrollMode(), QAbstractItemView.ScrollPerPixel)

        header.resizeSection(1, 344)
        self.qt_app.processEvents()
        self.assertEqual(gui.CFG.library_column_widths[1], 344)

    def test_library_column_widths_restore_from_config(self):
        widths = [70, 330, 90, 91, 92, 125, 160, 260]
        gui.CFG.library_column_widths = widths
        extra = gui.App(start_hotkeys=False, persist_on_close=False)
        try:
            self.assertEqual(
                [extra.library_table.columnWidth(col) for col in range(extra.library_table.columnCount())],
                widths,
            )
        finally:
            extra.close()

    def test_library_table_has_compact_rename_and_delete_actions(self):
        folder = gui.core.converted_songs_dir()
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "dropdown_actions_test.json"
        renamed = folder / "dropdown_actions_renamed.json"
        path.write_text(json.dumps({
            "schema_version": 1,
            "title": "Dropdown Actions Test",
            "events": [{"time": 0.0, "keys": ["a"], "duration": 0.1}],
        }), encoding="utf-8")
        self.addCleanup(lambda: renamed.unlink(missing_ok=True))
        self.addCleanup(lambda: path.unlink(missing_ok=True))

        self.window.refresh_library()
        for row in range(self.window.library_table.rowCount()):
            if Path(self.window.library_table.item(row, 0).data(Qt.UserRole)) == path:
                self.window.library_table.selectRow(row)
                break
        self.window.library_selection_changed()

        self.assertTrue(self.window.library_favorite_button.isEnabled())
        self.assertTrue(self.window.library_rename_button.isEnabled())
        self.assertTrue(self.window.library_delete_button.isEnabled())
        self.assertEqual(self.window.library_rename_button.text(), "Rename")
        self.assertEqual(self.window.library_delete_button.text(), "Delete")

        with patch("gui.QInputDialog.getText", return_value=("dropdown_actions_renamed", True)):
            self.window.rename_library_selection()

        self.assertTrue(renamed.exists())
        self.assertFalse(path.exists())
        self.assertIn(renamed, self.window._saved_song_paths())

    def test_library_delete_removes_user_song_after_confirmation(self):
        folder = gui.core.converted_songs_dir()
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "dropdown_delete_test.json"
        path.write_text(json.dumps({
            "schema_version": 1,
            "title": "Dropdown Delete Test",
            "events": [{"time": 0.0, "keys": ["a"], "duration": 0.1}],
        }), encoding="utf-8")
        self.addCleanup(lambda: path.unlink(missing_ok=True))

        self.window.converted_path = path
        gui.CFG.converted_song = path
        self.window.refresh_library()
        for row in range(self.window.library_table.rowCount()):
            if Path(self.window.library_table.item(row, 0).data(Qt.UserRole)) == path:
                self.window.library_table.selectRow(row)
                break

        with patch("gui.QMessageBox.question", return_value=gui.QMessageBox.Yes):
            self.window.delete_library_selection()

        self.assertFalse(path.exists())
        self.assertIsNone(self.window.converted_path)
        self.assertIsNone(gui.CFG.converted_song)
        self.assertNotIn(path, self.window._saved_song_paths())

    def test_saved_song_persists_in_user_data_library_after_restart(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        old_user_data_dir = gui.core.USER_DATA_DIR
        old_data_file = gui.core.DATA_FILE
        data_dir = Path(tmp.name) / "user-data"
        gui.core.USER_DATA_DIR = data_dir
        gui.core.DATA_FILE = data_dir / "vp_autoplayer.json"
        self.addCleanup(lambda: setattr(gui.core, "USER_DATA_DIR", old_user_data_dir))
        self.addCleanup(lambda: setattr(gui.core, "DATA_FILE", old_data_file))

        source = Path(tmp.name) / "source.json"
        source.write_text(json.dumps({
            "schema_version": 1,
            "title": "Downloaded Song",
            "events": [{"time": 0.0, "keys": ["a"], "duration": 0.1}],
        }), encoding="utf-8")

        self.assertTrue(self.window._set_converted_song_path(source))
        with patch("gui.QInputDialog.getText", return_value=("Saved Download", True)):
            self.window.save_converted_song()

        saved = data_dir / "songs" / "converted" / "Saved Download.json"
        self.assertTrue(saved.exists())
        saved_paths = [path.resolve() for path in self.window._saved_song_paths()]
        self.assertIn(saved.resolve(), saved_paths)

        self.window.close()
        self.window = gui.App(start_hotkeys=False, persist_on_close=False)

        saved_paths = [path.resolve() for path in self.window._saved_song_paths()]
        self.assertIn(saved.resolve(), saved_paths)
        library_paths = [
            Path(self.window.library_table.item(row, 0).data(Qt.UserRole))
            for row in range(self.window.library_table.rowCount())
        ]
        self.assertIn(saved.resolve(), [path.resolve() for path in library_paths])

    def test_storage_setting_creates_and_changes_song_library_folder(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        old_user_data_dir = gui.core.USER_DATA_DIR
        data_dir = Path(tmp.name) / "user-data"
        custom_root = Path(tmp.name) / "custom songs"
        gui.core.USER_DATA_DIR = data_dir
        gui.CFG.song_library_folder = None
        self.addCleanup(lambda: setattr(gui.core, "USER_DATA_DIR", old_user_data_dir))

        self.window._update_storage_label()

        self.assertTrue((data_dir / "songs" / "converted").exists())
        self.assertTrue((data_dir / "songs" / "imported").exists())
        self.assertEqual(self.window.song_library_path_edit.text(), str(data_dir / "songs"))

        with patch("gui.QFileDialog.getExistingDirectory", return_value=str(custom_root)), patch("gui.core.save_cfg"):
            self.window.select_song_library_folder()

        self.assertEqual(gui.CFG.song_library_folder, custom_root)
        self.assertTrue((custom_root / "converted").exists())
        self.assertTrue((custom_root / "imported").exists())
        self.assertEqual(self.window.song_library_path_edit.text(), str(custom_root))

        with patch("gui.core.save_cfg"):
            self.window.reset_song_library_folder()

        self.assertIsNone(gui.CFG.song_library_folder)
        self.assertEqual(self.window.song_library_path_edit.text(), str(data_dir / "songs"))

    def test_library_toggle_favorite_updates_config_without_touching_real_config_file(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "song.json"
        path.write_text(json.dumps({
            "schema_version": 1,
            "events": [{"time": 0.0, "keys": ["a"], "duration": 0.1}],
        }), encoding="utf-8")

        with patch("gui.core.save_cfg"):
            self.assertFalse(self.window._is_favorite_song(path))
            self.window._set_favorite_song(path, True)
            self.assertTrue(self.window._is_favorite_song(path))

    def test_theme_combo_contains_requested_themes(self):
        labels = [self.window.theme_combo.itemText(i) for i in range(self.window.theme_combo.count())]
        for label in [
            "System",
            "GitHub Dark",
            "GitHub Light",
            "VS Code Dark",
            "Amazon Kiro",
            "Dracula",
            "One Dark Pro",
            "Monokai Pro",
            "Nord",
            "Catppuccin Mocha",
            "Tokyo Night",
            "Discord",
        ]:
            self.assertIn(label, labels)
        self.assertNotIn("Slack", labels)

    def test_system_theme_uses_windows_app_theme_before_qt_palette(self):
        gui.CFG.theme = "system"
        with (
            patch("gui.windows_app_theme_key", return_value="dark"),
            patch("gui.build_theme_qss", return_value="dark-style") as build,
            patch("gui.apply_windows_title_bar_theme") as title_bar,
        ):
            self.window._apply_theme()
        build.assert_called_once_with("dark")
        title_bar.assert_called_once_with(self.window, "dark")

        with (
            patch("gui.windows_app_theme_key", return_value="light"),
            patch("gui.build_theme_qss", return_value="light-style") as build,
            patch("gui.apply_windows_title_bar_theme") as title_bar,
        ):
            self.window._apply_theme()
        build.assert_called_once_with("light")
        title_bar.assert_called_once_with(self.window, "light")

        with (
            patch("gui.windows_app_theme_key", return_value=None),
            patch("gui.build_theme_qss", return_value="fallback-style") as build,
            patch("gui.apply_windows_title_bar_theme") as title_bar,
        ):
            self.window._apply_theme()
        build.assert_called_once_with("dark")
        title_bar.assert_called_once_with(self.window, "dark")

    def test_windows_title_bar_color_helpers(self):
        self.assertEqual(gui._hex_color_to_colorref("#112233"), 0x00332211)
        self.assertEqual(gui._hex_color_to_colorref("abcdef"), 0x00efcdab)
        self.assertTrue(gui._hex_color_is_dark("#101217"))
        self.assertFalse(gui._hex_color_is_dark("#ffffff"))
        with self.assertRaises(ValueError):
            gui._hex_color_to_colorref("#123")

    def test_always_on_top_setting_updates_config(self):
        self.window.always_on_top_changed(False)
        self.assertFalse(gui.CFG.always_on_top)

    def test_search_runs_in_background_and_preserves_provider_order(self):
        slow_first = FakeSearchProvider("SlowFirst", delay=0.15)
        fast_second = FakeSearchProvider("FastSecond", delay=0.01)
        self.window._active_providers = lambda: [slow_first, fast_second]
        self.window.search_edit.setText("song")

        started = time.monotonic()
        self.window.search_online()
        returned_in = time.monotonic() - started

        self.assertLess(returned_in, 0.08)
        self.assertTrue(self.window.search_running)
        for _ in range(60):
            self.qt_app.processEvents()
            if not self.window.search_running:
                break
            time.sleep(0.01)

        self.assertFalse(self.window.search_running)
        self.assertEqual([provider.name for _result, provider in self.window.search_results], ["SlowFirst", "FastSecond"])

    def test_search_errors_preserve_provider_order(self):
        first = FakeSearchProvider("First", delay=0.05, fail=True)
        second = FakeSearchProvider("Second", delay=0.01, fail=True)
        self.window._active_providers = lambda: [first, second]
        self.window.search_edit.setText("song")

        self.window.search_online()
        for _ in range(60):
            self.qt_app.processEvents()
            if not self.window.search_running:
                break
            time.sleep(0.01)

        self.assertFalse(self.window.search_running)
        self.assertEqual(self.window.provider_errors.toPlainText().splitlines(), ["First: First failed", "Second: Second failed"])

    def test_search_filters_restore_from_config_on_launch(self):
        self.window.close()
        gui.CFG.search_mode_filter = "Direct Import"
        gui.CFG.search_license_filter = "Manual Check"
        gui.CFG.last_search_query = "rush e"
        gui.CFG.search_sort_column = 6
        gui.CFG.search_sort_desc = True

        self.window = gui.App(start_hotkeys=False, persist_on_close=False)

        self.assertEqual(self.window.import_filter.currentText(), "Direct Import")
        self.assertEqual(self.window.license_filter.currentText(), "Manual Check")
        self.assertEqual(self.window.search_edit.text(), "rush e")
        self.assertEqual(self.window.search_sort_column, 6)
        self.assertEqual(self.window.search_sort_order, Qt.DescendingOrder)

    def test_search_filter_changes_update_config_and_save(self):
        self.window.persist_on_close = True

        with patch("gui.core.save_cfg") as save_cfg:
            self.window.import_filter.setCurrentText("Direct Import")
            self.window.license_filter.setCurrentText("Unknown")

        self.assertEqual(gui.CFG.search_mode_filter, "Direct Import")
        self.assertEqual(gui.CFG.search_license_filter, "Unknown")
        self.assertGreaterEqual(save_cfg.call_count, 2)
        self.window.persist_on_close = False

    def test_search_cancel_ignores_late_provider_results(self):
        slow = FakeSearchProvider("Slow", delay=0.1)
        self.window._active_providers = lambda: [slow]
        self.window.search_edit.setText("song")

        self.window.search_online()
        self.assertTrue(self.window.search_running)
        self.window.cancel_search()
        for _ in range(40):
            self.qt_app.processEvents()
            time.sleep(0.005)

        self.assertFalse(self.window.search_running)
        self.assertEqual(self.window.search_results, [])
        self.assertEqual(self.window.search_status.label.text(), "Search cancelled.")

    def test_search_errors_show_provider_issue_controls(self):
        failing = FakeSearchProvider("Broken", delay=0.01, fail=True)
        self.window._active_providers = lambda: [failing]
        self.window.search_edit.setText("song")

        self.window.search_online()
        for _ in range(60):
            self.qt_app.processEvents()
            if not self.window.search_running:
                break
            time.sleep(0.01)

        self.assertTrue(self.window.provider_issues_button.isEnabled())
        self.assertTrue(self.window.copy_provider_errors_button.isEnabled())
        self.assertIn("Broken failed", self.window.provider_errors.toPlainText())

    def test_direct_download_runs_in_background_and_updates_midi_path(self):
        provider = FakeDownloadProvider(delay=0.08)
        result = gui.MidiSearchResult("Download Me", "Downloader", "https://example.com/song.mid", import_mode="direct_download")

        started = time.monotonic()
        self.window.import_or_open_result(result, provider)
        returned_in = time.monotonic() - started

        self.assertLess(returned_in, 0.05)
        self.assertTrue(self.window.download_running)
        self.assertFalse(self.window.search_table.isEnabled())
        self.assertTrue(self.wait_until(lambda: not self.window.download_running))
        self.assertIsNotNone(self.window.midi_path)
        self.assertEqual(self.window.midi_path.name, "downloaded.mid")
        self.assertTrue(self.window.search_table.isEnabled())

    def test_direct_download_blocks_non_https_result_before_worker(self):
        provider = FakeDownloadProvider()
        result = gui.MidiSearchResult("Unsafe", "Downloader", "http://example.com/song.mid", import_mode="direct_download")

        self.window.import_or_open_result(result, provider)

        self.assertFalse(self.window.download_running)
        self.assertIn("Direct import blocked", self.window.search_status.label.text())

    def test_convert_midi_runs_in_background_and_loads_output(self):
        import mido

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        gui.CFG.song_library_folder = Path(tmp.name) / "songs"
        midi_path = Path(tmp.name) / "simple.mid"
        mid = mido.MidiFile()
        track = mido.MidiTrack()
        mid.tracks.append(track)
        track.append(mido.Message("note_on", note=60, velocity=64, time=0))
        track.append(mido.Message("note_off", note=60, velocity=0, time=120))
        mid.save(midi_path)
        self.window.midi_path = midi_path

        started = time.monotonic()
        self.window.convert_midi()
        returned_in = time.monotonic() - started

        self.assertLess(returned_in, 0.05)
        self.assertTrue(self.window.convert_running)
        self.assertFalse(self.window.convert_button.isEnabled())
        self.assertTrue(self.wait_until(lambda: not self.window.convert_running, timeout=4.0))
        self.assertIsNotNone(self.window.converted_path)
        self.assertTrue(self.window.converted_path.exists())
        self.assertTrue(self.window.convert_button.isEnabled())

    def test_manual_download_fallback_is_inline_and_opens_provider_page(self):
        class ManualProvider(FakeDownloadProvider):
            def download(self, result, output_dir):
                raise gui.ManualDownloadRequired(
                    "Provider credit limit reached.",
                    action_url="https://example.com/reset",
                    action_label="Reset provider credits",
                )

        provider = ManualProvider()
        result = gui.MidiSearchResult(
            "Manual Fallback",
            provider.name,
            "https://example.com/song-page",
            import_mode="direct_download",
        )
        self.window.show_page("search")
        self.window.import_or_open_result(result, provider)
        self.assertTrue(self.wait_until(lambda: not self.window.download_running))

        self.assertIn("Direct import unavailable", self.window.search_status.label.text())
        self.assertFalse(self.window.search_status.action_label.isHidden())
        self.assertIn("Reset provider credits", self.window.search_status.action_label.text())
        with patch("gui.webbrowser.open") as open_browser:
            self.window.search_status.action_label.linkActivated.emit("action")
        open_browser.assert_called_once_with("https://example.com/reset")
        self.assertFalse(self.window.search_status.action_label.isHidden())
        self.assertIn("does not submit", self.window.search_status.label.text())

    def test_non_actionable_download_error_clears_stale_link(self):
        self.window.search_status.set_message(
            "Previous error",
            "error",
            action_label="Open provider",
            action_url="https://example.com/previous",
        )
        self.assertFalse(self.window.search_status.action_label.isHidden())

        provider = FakeDownloadProvider(fail=True)
        result = gui.MidiSearchResult(
            "Failed Download",
            provider.name,
            "https://example.com/song-page",
            import_mode="direct_download",
        )
        self.window.import_or_open_result(result, provider)
        self.assertTrue(self.wait_until(lambda: not self.window.download_running))

        self.assertTrue(self.window.search_status.action_label.isHidden())

    def test_unsafe_manual_action_falls_back_to_valid_provider_page(self):
        class ManualProvider(FakeDownloadProvider):
            def download(self, result, output_dir):
                raise gui.ManualDownloadRequired(
                    "Manual action required.",
                    action_url="http://attacker.example/reset",
                    action_label="Unsafe action",
                )

        provider = ManualProvider()
        result = gui.MidiSearchResult(
            "Safe Result",
            provider.name,
            "https://example.com/song-page",
            import_mode="direct_download",
        )
        self.window.import_or_open_result(result, provider)
        self.assertTrue(self.wait_until(lambda: not self.window.download_running))

        with patch("gui.webbrowser.open") as open_browser:
            self.window.search_status.action_label.linkActivated.emit("action")
        open_browser.assert_called_once_with(result.url)

    def test_library_favorites_only_filter_and_sort_are_persisted(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        gui.CFG.song_library_folder = Path(tmp.name) / "songs"
        favorite = gui.core.converted_songs_dir() / "favorite.json"
        plain = gui.core.converted_songs_dir() / "plain.json"
        for path, title in ((favorite, "Favorite"), (plain, "Plain")):
            path.write_text(json.dumps({
                "schema_version": 1,
                "title": title,
                "events": [{"time": 0.0, "keys": ["a"], "duration": 0.1}],
            }), encoding="utf-8")

        with patch("gui.core.save_cfg"):
            self.window._set_favorite_song(favorite, True)
        self.window.library_favorites_only_check.setChecked(True)
        self.window.library_sort_combo.setCurrentText("Title")
        self.window.refresh_library()

        self.assertEqual(self.window.library_table.rowCount(), 1)
        self.assertEqual(self.window.library_table.item(0, 1).text(), "Favorite")
        self.assertTrue(gui.CFG.library_favorites_only)
        self.assertEqual(gui.CFG.library_sort, "title")

    def test_bundled_library_song_can_be_copied_but_not_deleted(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        gui.CFG.song_library_folder = Path(tmp.name) / "songs"
        bundled = gui.core.bundled_converted_songs_dir() / "bundled_qol_test.json"
        bundled.parent.mkdir(parents=True, exist_ok=True)
        bundled.write_text(json.dumps({
            "schema_version": 1,
            "title": "Bundled QoL Test",
            "events": [{"time": 0.0, "keys": ["a"], "duration": 0.1}],
        }), encoding="utf-8")
        self.addCleanup(lambda: bundled.unlink(missing_ok=True))

        self.assertFalse(self.window._delete_saved_song(bundled))
        self.assertTrue(bundled.exists())

        copied = self.window._copy_song_to_user_library(bundled)
        self.assertIsNotNone(copied)
        self.assertTrue(copied.exists())
        self.assertTrue(self.window._is_user_library_song(copied))

    def test_library_source_model_distinguishes_user_and_legacy_songs(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        gui.CFG.song_library_folder = Path(tmp.name) / "songs"
        user_song = gui.core.converted_songs_dir() / "user_source_test.json"
        legacy_song = gui.core.bundled_converted_songs_dir() / "legacy_source_test.json"
        for path, title in ((user_song, "User Source"), (legacy_song, "Legacy Source")):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({
                "schema_version": 1,
                "title": title,
                "events": [{"time": 0.0, "keys": ["a"], "duration": 0.1}],
            }), encoding="utf-8")
            self.addCleanup(lambda p=path: p.unlink(missing_ok=True))

        user_info = self.window._library_song_for_path(user_song)
        legacy_info = self.window._library_song_for_path(legacy_song)

        self.assertEqual(user_info.source_kind, "user")
        self.assertTrue(user_info.is_deletable)
        self.assertEqual(legacy_info.source_kind, "legacy")
        self.assertFalse(legacy_info.is_deletable)
        self.assertTrue(legacy_info.is_copyable)

    def test_save_song_adds_metadata_to_older_timed_json(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        gui.CFG.song_library_folder = Path(tmp.name) / "songs"
        source = Path(tmp.name) / "old_song.json"
        source.write_text(json.dumps({
            "schema_version": 1,
            "title": "Old Song",
            "events": [{"time": 0.0, "keys": ["a"], "duration": 0.1, "midi_notes": [60]}],
        }), encoding="utf-8")

        self.assertTrue(self.window._set_converted_song_path(source))
        with patch("gui.QInputDialog.getText", return_value=("Saved Metadata", True)):
            self.window.save_converted_song()

        saved = gui.core.converted_songs_dir() / "Saved Metadata.json"
        data = json.loads(saved.read_text(encoding="utf-8"))
        self.assertEqual(data["title"], "Saved Metadata")
        self.assertIn("saved_at", data)
        self.assertEqual(data["source_file"], str(source))
        self.assertIn("conversion_options", data)
        self.assertEqual(data["conversion_summary"]["events"], 1)
        self.assertEqual(data["conversion_summary"]["converted_notes"], 1)

    def test_legacy_copy_uses_suffix_instead_of_overwriting_existing_song(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        gui.CFG.song_library_folder = Path(tmp.name) / "songs"
        bundled = gui.core.bundled_converted_songs_dir() / "legacy_copy_test.json"
        bundled.parent.mkdir(parents=True, exist_ok=True)
        bundled.write_text(json.dumps({
            "schema_version": 1,
            "title": "Legacy",
            "events": [{"time": 0.0, "keys": ["a"], "duration": 0.1}],
        }), encoding="utf-8")
        self.addCleanup(lambda: bundled.unlink(missing_ok=True))
        existing = gui.core.converted_songs_dir() / bundled.name
        existing.write_text(json.dumps({
            "schema_version": 1,
            "title": "Existing",
            "events": [{"time": 0.0, "keys": ["s"], "duration": 0.1}],
        }), encoding="utf-8")

        copied = self.window._copy_song_to_user_library(bundled)

        self.assertEqual(copied.name, "legacy_copy_test (1).json")
        self.assertTrue(existing.exists())
        self.assertTrue(copied.exists())
        self.assertEqual(json.loads(existing.read_text(encoding="utf-8"))["title"], "Existing")

    def test_mapping_preview_reports_range_and_duplicate_physical_keys(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        mapping = Path(tmp.name) / "mapping.json"
        mapping.write_text(json.dumps({"name": "preview", "notes": {"60": "1", "61": "!"}}), encoding="utf-8")

        self.window.mapping_path = mapping
        self.window._update_mapping_label()

        self.assertIn("2 mapped notes", self.window.mapping_preview_label.text())
        self.assertIn("MIDI range 60-61", self.window.mapping_preview_label.text())
        self.assertIn("Physical-key overlaps: 1", self.window.mapping_preview_label.text())

    def test_search_table_headers_sort_results_and_toggle_direction(self):
        provider = FakeSearchProvider("Provider")
        self.window.search_results = [
            (gui.MidiSearchResult("Beta", "Provider", "https://example.com/b", import_mode="open_in_browser"), provider),
            (gui.MidiSearchResult("Alpha", "Provider", "https://example.com/a", import_mode="open_in_browser"), provider),
        ]

        self.window.sort_search_table_by_column(0)

        self.assertEqual(self.window.search_table.horizontalHeader().sortIndicatorSection(), 0)
        self.assertEqual(self.window.search_table.horizontalHeader().sortIndicatorOrder(), Qt.AscendingOrder)
        self.assertEqual(self.window.search_table.item(0, 0).text(), "Alpha")

        self.window.sort_search_table_by_column(0)

        self.assertEqual(self.window.search_table.horizontalHeader().sortIndicatorOrder(), Qt.DescendingOrder)
        self.assertEqual(self.window.search_table.item(0, 0).text(), "Beta")

    def test_search_table_shows_and_sorts_hamienet_stats(self):
        provider = FakeSearchProvider("HamieNET")
        low = gui.MidiSearchResult(
            "Low",
            "HamieNET",
            "https://example.com/low",
            import_mode="direct_download",
            stats={"length": "1:00", "length_seconds": 60, "snoops": 5, "added": "01-Jan-2024", "uploader": "A", "rating": "no rating"},
        )
        high = gui.MidiSearchResult(
            "High",
            "HamieNET",
            "https://example.com/high",
            import_mode="direct_download",
            stats={"length": "2:30", "length_seconds": 150, "snoops": 1200, "added": "02-Jan-2024", "uploader": "B", "rating": "4 stars"},
        )
        self.window.search_results = [(low, provider), (high, provider)]

        self.window.populate_search_results()

        headers = [self.window.search_table.horizontalHeaderItem(i).text() for i in range(self.window.search_table.columnCount())]
        self.assertEqual(headers[4:10], ["Action", "Length", "Snoops", "Added", "Uploader", "Rating"])
        self.assertEqual(self.window.search_table.item(0, 5).text(), "1:00")
        self.assertEqual(self.window.search_table.item(0, 6).text(), "5")

        self.window.sort_search_table_by_column(6)
        self.assertEqual(self.window.search_table.item(0, 0).text(), "Low")

        self.window.sort_search_table_by_column(6)
        self.assertEqual(self.window.search_table.item(0, 0).text(), "High")
        self.assertEqual(self.window.search_table.item(0, 6).text(), "1,200")


if __name__ == "__main__":
    unittest.main()
