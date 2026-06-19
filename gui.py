#!/usr/bin/env python3
"""PySide6 front-end for Midi Virtual Piano."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
import secrets
import shutil
import sys
import tempfile
import threading
import time
import webbrowser
from pathlib import Path
from queue import Empty, Queue
from typing import Callable

from PySide6.QtCore import QEvent, QPoint, QRect, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

import autoplayer_core as core
import input_backend
from midi_importer import ConversionOptions, convert_midi_to_timed_song, describe_midi_tracks, slugify, summary_as_dict
from midi_humanizer import HumanizerProfile, describe_profile
from midi_sources import ManualDownloadRequired, MidiSearchResult, MidiSourceProvider, default_providers
from note_mapper import NoteMapper
from security_limits import (
    DOWNLOAD_CHUNK_BYTES,
    MAX_MIDI_FILE_BYTES,
    MAX_PROVIDER_RESULTS,
    SecurityLimitError,
    require_file_size,
    require_https_url,
    require_midi_header,
    require_provider_host,
)
from storage_utils import require_inside, unique_path
from timed_player import TimedPlayer
from timed_song_schema import TimedSongValidationError, load_timed_song, save_timed_song, validate_timed_song


CFG = core.CFG
APP_TITLE = "Midi Virtual Piano"
ACCENT = "#2f80ed"
SEARCH_TABLE_COLUMNS = [
    ("title", "Title"),
    ("provider", "Provider"),
    ("license", "License"),
    ("mode", "Mode"),
    ("action", "Action"),
    ("length", "Length"),
    ("snoops", "Snoops"),
    ("added", "Added"),
    ("uploader", "Uploader"),
    ("rating", "Rating"),
]
SEARCH_TABLE_DEFAULT_WIDTHS = [260, 110, 115, 135, 90, 80, 85, 120, 120, 80]
LIBRARY_TABLE_COLUMNS = [
    ("favorite", "Favorite"),
    ("title", "Title"),
    ("length", "Length"),
    ("events", "Events"),
    ("notes", "Notes"),
    ("source", "Source"),
    ("modified", "Saved/Modified"),
    ("file", "File"),
]
LIBRARY_TABLE_DEFAULT_WIDTHS = [80, 260, 85, 85, 85, 110, 150, 220]
LIBRARY_SORT_OPTIONS = {
    "favorite_title": "Favorites then Title",
    "title": "Title",
    "modified_desc": "Newest Saved",
    "length_desc": "Longest",
    "events_desc": "Most Events",
    "source": "Source",
}


@dataclass(frozen=True)
class LibrarySong:
    path: Path
    title: str
    source_kind: str
    is_deletable: bool
    is_renameable: bool
    is_copyable: bool
    favorite_key: str
    valid: bool
    error: str = ""
    total_seconds: float = 0.0
    event_count: int = 0
    note_count: int = 0
    modified_ts: float = 0.0


@dataclass(frozen=True)
class TargetWindow:
    hwnd: int
    title: str
    class_name: str = ""


@dataclass(frozen=True)
class ConversionTask:
    midi_path: Path
    mapping_path: Path
    output_dir: Path
    options: ConversionOptions
    title: str
    request_id: int


@dataclass(frozen=True)
class LibraryScanResult:
    songs: list[LibrarySong]
    rows: list[dict[str, object]]
    legacy_paths: list[Path]
    error: str = ""
THEME_OPTIONS = {
    "system": "System",
    "dark": "Dark",
    "light": "Light",
    "github_dark": "GitHub Dark",
    "github_light": "GitHub Light",
    "vscode_dark": "VS Code Dark",
    "kiro": "Amazon Kiro",
    "dracula": "Dracula",
    "one_dark": "One Dark Pro",
    "monokai": "Monokai Pro",
    "nord": "Nord",
    "catppuccin_mocha": "Catppuccin Mocha",
    "tokyo_night": "Tokyo Night",
    "discord": "Discord",
    "solarized_dark": "Solarized Dark",
}


def app_path(value: str | Path | None) -> Path | None:
    if not value:
        return None
    path = Path(value)
    return path if path.is_absolute() else core.APP_DIR / path

def saved_song_dirs() -> list[Path]:
    dirs = [core.converted_songs_dir()]
    bundled = core.bundled_converted_songs_dir()
    try:
        if bundled.resolve() != dirs[0].resolve():
            dirs.append(bundled)
    except FileNotFoundError:
        dirs.append(bundled)
    return dirs


def display_name(path: str | Path | None, fallback: str = "None") -> str:
    if not path:
        return fallback
    return Path(path).stem.replace("_", " ")


def format_seconds(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    return f"{int(seconds // 60):02d}:{int(seconds % 60):02d}"


def app_icon() -> QIcon:
    for name in ("Icon.png", "Icon.ico"):
        path = Path(__file__).with_name(name)
        if path.exists():
            icon = QIcon(str(path))
            if not icon.isNull():
                return icon
    return QIcon()


def windows_app_theme_key() -> str | None:
    if sys.platform != "win32":
        return None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            value, _type = winreg.QueryValueEx(key, "AppsUseLightTheme")
        return "light" if int(value) else "dark"
    except Exception:
        return None


def _hex_color_to_colorref(value: str) -> int:
    raw = value.strip().removeprefix("#")
    if len(raw) != 6:
        raise ValueError(f"Expected #RRGGBB color, got {value!r}")
    red = int(raw[0:2], 16)
    green = int(raw[2:4], 16)
    blue = int(raw[4:6], 16)
    return red | (green << 8) | (blue << 16)


def _hex_color_is_dark(value: str) -> bool:
    raw = value.strip().removeprefix("#")
    if len(raw) != 6:
        return True
    red = int(raw[0:2], 16)
    green = int(raw[2:4], 16)
    blue = int(raw[4:6], 16)
    return (0.2126 * red + 0.7152 * green + 0.0722 * blue) < 128


def apply_windows_title_bar_theme(window: QMainWindow, theme: str) -> bool:
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        hwnd = int(window.winId())
        if not hwnd:
            return False

        palette = THEME_PALETTES.get(theme, THEME_PALETTES["dark"])
        caption_hex = str(palette.get("titlebar", palette["sidebar"]))
        text_hex = str(palette.get("titlebar_text", palette.get("sidebar_text", palette["text"])))
        border_hex = str(palette.get("titlebar_border", palette["border"]))

        dwmapi = ctypes.windll.dwmapi
        applied = False

        dark_mode = ctypes.c_int(1 if _hex_color_is_dark(caption_hex) else 0)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE, including older Windows 10 builds.
            result = dwmapi.DwmSetWindowAttribute(
                wintypes.HWND(hwnd),
                wintypes.DWORD(attr),
                ctypes.byref(dark_mode),
                ctypes.sizeof(dark_mode),
            )
            applied = applied or result == 0

        for attr, color_hex in (
            (35, caption_hex),  # DWMWA_CAPTION_COLOR
            (36, text_hex),     # DWMWA_TEXT_COLOR
            (34, border_hex),   # DWMWA_BORDER_COLOR
        ):
            color = ctypes.c_uint(_hex_color_to_colorref(color_hex))
            result = dwmapi.DwmSetWindowAttribute(
                wintypes.HWND(hwnd),
                wintypes.DWORD(attr),
                ctypes.byref(color),
                ctypes.sizeof(color),
            )
            applied = applied or result == 0

        return applied
    except Exception:
        return False


class HotkeyBridge(QObject):
    triggered = Signal()


class PlaybackHotkeyBridge(QObject):
    triggered = Signal(str)


class SearchBridge(QObject):
    finished = Signal(int, object, object, float)


class DownloadBridge(QObject):
    finished = Signal(int, object, object, object, object)


class ConvertBridge(QObject):
    finished = Signal(int, object, object, object, object)


class LibraryBridge(QObject):
    finished = Signal(int, object)


class StatusBanner(QFrame):
    action_activated = Signal(str)

    def __init__(self):
        super().__init__()
        self.setObjectName("statusBanner")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(4)
        self.label = QLabel("Ready.")
        self.label.setWordWrap(True)
        layout.addWidget(self.label)

        self.action_label = QLabel()
        self.action_label.setObjectName("statusAction")
        self.action_label.setTextFormat(Qt.RichText)
        self.action_label.setTextInteractionFlags(Qt.TextBrowserInteraction)
        self.action_label.setOpenExternalLinks(False)
        self.action_label.linkActivated.connect(self._activate_action)
        self.action_label.setVisible(False)
        self._action_url: str | None = None
        layout.addWidget(self.action_label, alignment=Qt.AlignLeft)

    def set_message(
        self,
        message: str,
        kind: str = "info",
        *,
        action_label: str | None = None,
        action_url: str | None = None,
    ) -> None:
        self.setProperty("kind", kind)
        self.style().unpolish(self)
        self.style().polish(self)
        self.label.setText(message)
        self._action_url = action_url if action_label and action_url else None
        if self._action_url:
            # The href is fixed so provider-controlled URLs never enter rich text.
            safe_label = action_label.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            self.action_label.setText(f'<a href="action">{safe_label}</a>')
            self.action_label.setVisible(True)
        else:
            self.action_label.clear()
            self.action_label.setVisible(False)

    def _activate_action(self, _href: str) -> None:
        if self._action_url:
            self.action_activated.emit(self._action_url)


class SeekProgressBar(QProgressBar):
    seek_requested = Signal(float)

    def __init__(self):
        super().__init__()
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Click to seek")

    def _ratio_from_x(self, x: float) -> float:
        width = max(1, self.width())
        return max(0.0, min(1.0, float(x) / width))

    def _emit_seek(self, event) -> None:
        self.seek_requested.emit(self._ratio_from_x(event.position().x()))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._emit_seek(event)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.LeftButton:
            self._emit_seek(event)
            event.accept()
            return
        super().mouseMoveEvent(event)


class PlaybackBar(QFrame):
    play_clicked = Signal()
    stop_clicked = Signal()
    save_clicked = Signal()
    seek_requested = Signal(float)
    humanizer_toggled = Signal(bool)
    speed_changed = Signal(float)

    def __init__(self):
        super().__init__()
        self.setObjectName("playbackBar")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 7, 16, 7)
        layout.setSpacing(5)
        controls = QHBoxLayout()
        controls.setSpacing(8)
        timeline = QHBoxLayout()
        timeline.setSpacing(10)

        self.title_label = QLabel("No song loaded")
        self.title_label.setMinimumWidth(130)
        self.title_label.setObjectName("playbackTitle")
        self.state_label = QLabel("No song loaded")
        self.state_label.setObjectName("muted")
        title_box = QVBoxLayout()
        title_box.setContentsMargins(0, 0, 0, 0)
        title_box.setSpacing(1)
        title_box.addWidget(self.title_label)
        title_box.addWidget(self.state_label)
        self.play_button = QPushButton("Play")
        self.stop_button = QPushButton("Stop")
        self.humanizer_check = QCheckBox("Humanize")
        self.speed_slider = QSlider(Qt.Horizontal)
        self.speed_slider.setRange(50, 200)
        self.speed_slider.setSingleStep(5)
        self.speed_slider.setPageStep(10)
        self.speed_slider.setFixedWidth(110)
        self.speed_slider.setToolTip("Playback speed")
        self.speed_button = QPushButton("1.00x")
        self.speed_button.setToolTip("Reset playback speed")
        self.speed_button.setFixedWidth(58)
        self.progress = SeekProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 1000)
        self.time_label = QLabel("00:00 / 00:00")
        self.save_button = QPushButton("Save Song")
        self.save_button.setEnabled(False)

        self.play_button.clicked.connect(self.play_clicked.emit)
        self.stop_button.clicked.connect(self.stop_clicked.emit)
        self.humanizer_check.toggled.connect(self.humanizer_toggled.emit)
        self.speed_slider.valueChanged.connect(self._speed_slider_changed)
        self.speed_button.clicked.connect(lambda: self.set_speed(1.0, emit=True))
        self.save_button.clicked.connect(self.save_clicked.emit)
        self.progress.seek_requested.connect(self.seek_requested.emit)

        controls.addLayout(title_box, 1)
        controls.addWidget(self.play_button)
        controls.addWidget(self.stop_button)
        controls.addWidget(self.humanizer_check)
        controls.addWidget(self.speed_slider)
        controls.addWidget(self.speed_button)
        controls.addWidget(self.save_button)
        timeline.addWidget(self.progress, 1)
        timeline.addWidget(self.time_label)
        layout.addLayout(controls)
        layout.addLayout(timeline)

    def set_playing(self, playing: bool) -> None:
        self.play_button.setText("Pause" if playing else "Play")

    def set_idle(self) -> None:
        self.set_playing(False)

    def set_progress(self, elapsed: float, total: float) -> None:
        total = max(0.01, float(total))
        self.progress.setValue(max(0, min(1000, int((elapsed / total) * 1000))))
        self.time_label.setText(f"{format_seconds(elapsed)} / {format_seconds(total)}")

    def set_save_enabled(self, enabled: bool) -> None:
        self.save_button.setEnabled(enabled)

    def set_state(self, text: str) -> None:
        self.state_label.setText(text)
        self.state_label.setToolTip(text)
        self.title_label.setToolTip(text)

    def set_speed(self, speed: float, *, emit: bool = False) -> None:
        value = max(50, min(200, int(round(float(speed) * 100))))
        self.speed_slider.blockSignals(not emit)
        self.speed_slider.setValue(value)
        self.speed_slider.blockSignals(False)
        self.speed_button.setText(f"{value / 100:.2f}x")

    def _speed_slider_changed(self, value: int) -> None:
        self.speed_button.setText(f"{value / 100:.2f}x")
        self.speed_changed.emit(value / 100.0)

    def set_humanizer_enabled(self, enabled: bool, *, emit: bool = False) -> None:
        self.humanizer_check.blockSignals(not emit)
        self.humanizer_check.setChecked(bool(enabled))
        self.humanizer_check.blockSignals(False)


class TitleBar(QFrame):
    def __init__(self, window: QMainWindow):
        super().__init__()
        self.owner = window
        self._drag_position: QPoint | None = None
        self.setObjectName("titleBar")
        self.setFixedHeight(38)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 0, 0, 0)
        layout.setSpacing(8)

        self.icon_label = QLabel()
        self.icon_label.setObjectName("titleBarIcon")
        icon = app_icon()
        if not icon.isNull():
            self.icon_label.setPixmap(icon.pixmap(18, 18))
        layout.addWidget(self.icon_label)

        self.title_label = QLabel(APP_TITLE)
        self.title_label.setObjectName("titleBarTitle")
        layout.addWidget(self.title_label)
        layout.addStretch(1)

        self.minimize_button = self._control_button("—", "Minimize")
        self.maximize_button = self._control_button("□", "Maximize")
        self.close_button = self._control_button("×", "Close")
        self.close_button.setObjectName("closeWindowButton")

        self.minimize_button.clicked.connect(window.showMinimized)
        self.maximize_button.clicked.connect(self.toggle_max_restore)
        self.close_button.clicked.connect(window.close)

        layout.addWidget(self.minimize_button)
        layout.addWidget(self.maximize_button)
        layout.addWidget(self.close_button)

    def _control_button(self, text: str, tooltip: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("windowControlButton")
        button.setToolTip(tooltip)
        button.setFixedSize(46, 38)
        button.setFocusPolicy(Qt.NoFocus)
        return button

    def toggle_max_restore(self) -> None:
        if self.owner.isMaximized():
            self.owner.showNormal()
        else:
            self.owner.showMaximized()
        self.sync_window_state()

    def sync_window_state(self) -> None:
        if self.owner.isMaximized():
            self.maximize_button.setText("❐")
            self.maximize_button.setToolTip("Restore")
        else:
            self.maximize_button.setText("□")
            self.maximize_button.setToolTip("Maximize")

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.toggle_max_restore()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._drag_position = event.globalPosition().toPoint() - self.owner.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.LeftButton:
            handle = self.owner.windowHandle()
            if handle and hasattr(handle, "startSystemMove") and handle.startSystemMove():
                self._drag_position = None
                event.accept()
                return
            if self._drag_position is not None:
                self.owner.move(event.globalPosition().toPoint() - self._drag_position)
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_position = None
        super().mouseReleaseEvent(event)


class SavedSongPicker(QDialog):
    def __init__(
        self,
        parent: QWidget,
        paths: list[Path],
        title_for: Callable[[Path], str],
        is_favorite: Callable[[Path], bool],
    ):
        super().__init__(parent)
        self.setWindowTitle("Open Saved Song")
        self.setMinimumSize(520, 420)
        self.selected_path: Path | None = None
        self._paths = paths
        self._title_for = title_for
        self._is_favorite = is_favorite

        layout = QVBoxLayout(self)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Search saved songs")
        self.list_widget = QListWidget()
        self.empty_label = QLabel("No saved songs found.")
        self.empty_label.setObjectName("muted")
        self.empty_label.setVisible(False)
        buttons = QDialogButtonBox(QDialogButtonBox.Open | QDialogButtonBox.Cancel)
        self.open_button = buttons.button(QDialogButtonBox.Open)
        self.open_button.setText("Open")
        self.open_button.setEnabled(False)

        self.filter_edit.textChanged.connect(self._populate)
        self.list_widget.currentItemChanged.connect(lambda _current, _previous: self.open_button.setEnabled(bool(self.current_path())))
        self.list_widget.itemDoubleClicked.connect(lambda _item: self.accept())
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout.addWidget(self.filter_edit)
        layout.addWidget(self.list_widget, 1)
        layout.addWidget(self.empty_label)
        layout.addWidget(buttons)
        self._populate()

    def _populate(self) -> None:
        query = self.filter_edit.text().strip().casefold()
        self.list_widget.clear()
        for path in self._paths:
            title = self._title_for(path)
            haystack = f"{title} {path.name}".casefold()
            if query and query not in haystack:
                continue
            suffix = " ⭐" if self._is_favorite(path) else ""
            item = QListWidgetItem(f"{title}{suffix}")
            item.setData(Qt.UserRole, str(path))
            item.setToolTip(str(path))
            self.list_widget.addItem(item)
        self.empty_label.setVisible(self.list_widget.count() == 0)
        if self.list_widget.count():
            self.list_widget.setCurrentRow(0)
        else:
            self.open_button.setEnabled(False)

    def current_path(self) -> Path | None:
        item = self.list_widget.currentItem()
        return Path(item.data(Qt.UserRole)) if item else None

    def accept(self) -> None:
        self.selected_path = self.current_path()
        if self.selected_path:
            super().accept()


class App(QMainWindow):
    page_keys = ("midi", "humanizer", "search", "library", "sheets", "settings")

    def __init__(self, *, start_hotkeys: bool = True, persist_on_close: bool = True):
        super().__init__()
        self.persist_on_close = persist_on_close
        self.setWindowTitle(APP_TITLE)
        icon = app_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)
        self.setMinimumSize(720, 480)
        self._resize_border_px = 8
        self._manual_resize_edges: tuple[str, ...] = ()
        self._manual_resize_start_pos: QPoint | None = None
        self._manual_resize_start_geometry: QRect | None = None
        self._apply_window_flags()

        self.queue: Queue = Queue()
        self.player: core.Player | TimedPlayer | None = None
        self.total_tokens = 0
        self.done_tokens = 0
        self.timed_total_seconds = 0.0
        self.current_timed_seconds = 0.0
        self.pending_timed_start = 0.0
        self.timed_mode = False
        self.preferred_mode = "timed"
        self.current_page_key = "midi"
        self.hotkey_bridge = HotkeyBridge()
        self.hotkey_bridge.triggered.connect(self.toggle_playback)
        self.playback_hotkey_bridge = PlaybackHotkeyBridge()
        self.playback_hotkey_bridge.triggered.connect(self._handle_playback_hotkey)
        self.hotkeys_enabled = start_hotkeys and os.environ.get("VP_AUTOPLAYER_DISABLE_HOTKEYS") != "1"
        self.hotkey_registered = False
        self.playback_hotkeys_registered: set[str] = set()
        self._quick_switch_active = False
        self._quick_switch_original: dict[str, object] | None = None
        self._active_humanizer_seed = int(getattr(CFG, "humanizer_seed", 1) or 1)
        self._applying_humanizer_preset = False
        self.search_bridge = SearchBridge()
        self.search_bridge.finished.connect(self.search_finished)
        self.download_bridge = DownloadBridge()
        self.download_bridge.finished.connect(self.download_finished)
        self.convert_bridge = ConvertBridge()
        self.convert_bridge.finished.connect(self.convert_finished)
        self.library_bridge = LibraryBridge()
        self.library_bridge.finished.connect(self.library_scan_finished)
        self.search_request_id = 0
        self.search_running = False
        self.search_cancel_requested = False
        self.download_request_id = 0
        self.download_running = False
        self.failed_download_result: tuple[MidiSearchResult, MidiSourceProvider] | None = None
        self.failed_download_action_url: str | None = None
        self.failed_download_action_label: str | None = None
        self.convert_request_id = 0
        self.convert_running = False
        self.library_scan_request_id = 0
        self.library_scan_running = False
        configured_sort = int(getattr(CFG, "search_sort_column", -1) or -1)
        self.search_sort_column: int | None = configured_sort if 0 <= configured_sort < len(SEARCH_TABLE_COLUMNS) else None
        self.search_sort_order = Qt.DescendingOrder if bool(getattr(CFG, "search_sort_desc", False)) else Qt.AscendingOrder
        self._applying_search_column_widths = False
        self._applying_library_column_widths = False
        self._loading_state = True

        self.all_providers = default_providers()
        self.search_results: list[tuple[MidiSearchResult, MidiSourceProvider]] = []
        self.visible_search_rows: list[tuple[MidiSearchResult, MidiSourceProvider]] = []
        self.visible_library_rows: list[dict[str, object]] = []
        self.library_songs_by_path: dict[str, LibrarySong] = {}
        self.library_cached_songs: list[LibrarySong] = []
        self.library_cached_rows: list[dict[str, object]] = []
        self.library_cache_ready = False
        self.live_windows: list[TargetWindow] = []
        self.midi_path: Path | None = None
        self.converted_path: Path | None = CFG.converted_song
        self.mapping_path = self._repair_mapping_path(CFG.mapping_path)
        CFG.mapping_path = self.mapping_path

        self._build_shell()
        self._build_pages()
        self._apply_theme()
        self._load_initial_state()
        self._loading_state = False
        self._connect_timer()
        self.quick_switch_release_timer = QTimer(self)
        self.quick_switch_release_timer.setInterval(20)
        self.quick_switch_release_timer.timeout.connect(self._check_quick_switch_release)
        QApplication.instance().installEventFilter(self)

        if self.hotkeys_enabled:
            self._register_hotkey()

    # shell -----------------------------------------------------------------
    def _apply_window_flags(self) -> None:
        flags = Qt.Window | Qt.FramelessWindowHint
        if bool(getattr(CFG, "always_on_top", True)):
            flags |= Qt.WindowStaysOnTopHint
        self.setWindowFlags(flags)

    def _build_shell(self) -> None:
        root = QWidget()
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        self.title_bar = TitleBar(self)
        root_layout.addWidget(self.title_bar)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        root_layout.addLayout(body, 1)

        self.sidebar = QFrame()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setFixedWidth(176)
        side = QVBoxLayout(self.sidebar)
        side.setContentsMargins(14, 16, 14, 16)
        side.setSpacing(8)
        title = QLabel(APP_TITLE)
        title.setObjectName("appTitle")
        side.addWidget(title)

        self.nav_buttons: dict[str, QPushButton] = {}
        labels = {
            "midi": "MIDI",
            "humanizer": "Humanizer",
            "search": "Search",
            "library": "Library",
            "sheets": "Sheet Player",
            "settings": "Settings",
        }
        for key in self.page_keys:
            button = QPushButton(labels[key])
            button.setCheckable(True)
            button.setObjectName("navButton")
            button.clicked.connect(lambda _=False, k=key: self.show_page(k))
            self.nav_buttons[key] = button
            side.addWidget(button)
        side.addStretch(1)

        self.stack = QStackedWidget()
        self.stack.setObjectName("contentStack")
        body.addWidget(self.sidebar)
        body.addWidget(self.stack, 1)

        self.playback = PlaybackBar()
        self.playback.play_clicked.connect(self.toggle_playback)
        self.playback.stop_clicked.connect(self.stop_player)
        self.playback.save_clicked.connect(self.save_converted_song)
        self.playback.seek_requested.connect(self.seek_playback)
        self.playback.humanizer_toggled.connect(self._footer_humanizer_toggled)
        self.playback.speed_changed.connect(self.set_playback_speed)
        self.save_song_button = self.playback.save_button
        self.export_json_button = self.save_song_button
        root_layout.addWidget(self.playback)
        self.setCentralWidget(root)

    def _page_scroller(self, page: QWidget) -> QScrollArea:
        scroller = QScrollArea()
        scroller.setWidgetResizable(True)
        scroller.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroller.setFrameShape(QFrame.NoFrame)
        scroller.setWidget(page)
        return scroller

    def _page(self, title: str, subtitle: str) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        h = QLabel(title)
        h.setObjectName("pageTitle")
        sub = QLabel(subtitle)
        sub.setObjectName("pageSubtitle")
        layout.addWidget(h)
        layout.addWidget(sub)
        return page, layout

    def _card(self, title: str | None = None) -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        if title:
            label = QLabel(title)
            label.setObjectName("sectionTitle")
            layout.addWidget(label)
        return card, layout

    def _primary_button(self, text: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("primaryButton")
        return button

    def _slider_value_row(self, slider: QSlider, value_label: QLabel) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        value_label.setMinimumWidth(44)
        value_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        layout.addWidget(slider, 1)
        layout.addWidget(value_label)
        self._update_percent_label(value_label, slider.value())
        return row

    def _update_percent_label(self, label: QLabel, value: int) -> None:
        label.setText(f"{int(value)}%")

    def _resize_border(self) -> int:
        return max(6, int(self._resize_border_px * max(1.0, float(self.devicePixelRatioF()))))

    def _resize_edges_at(self, global_pos: QPoint) -> tuple[str, ...]:
        if self.isMaximized():
            return ()
        rect = self.frameGeometry()
        border = self._resize_border()
        edges: list[str] = []
        if abs(global_pos.x() - rect.left()) <= border:
            edges.append("left")
        elif abs(global_pos.x() - rect.right()) <= border:
            edges.append("right")
        if abs(global_pos.y() - rect.top()) <= border:
            edges.append("top")
        elif abs(global_pos.y() - rect.bottom()) <= border:
            edges.append("bottom")
        return tuple(edges)

    def _resize_cursor_for_edges(self, edges: tuple[str, ...]):
        edge_set = set(edges)
        if edge_set in ({"top", "left"}, {"bottom", "right"}):
            return Qt.SizeFDiagCursor
        if edge_set in ({"top", "right"}, {"bottom", "left"}):
            return Qt.SizeBDiagCursor
        if edge_set & {"left", "right"}:
            return Qt.SizeHorCursor
        if edge_set & {"top", "bottom"}:
            return Qt.SizeVerCursor
        return Qt.ArrowCursor

    def _apply_manual_resize(self, global_pos: QPoint) -> None:
        if not self._manual_resize_edges or self._manual_resize_start_pos is None or self._manual_resize_start_geometry is None:
            return
        delta = global_pos - self._manual_resize_start_pos
        geometry = QRect(self._manual_resize_start_geometry)
        minimum = self.minimumSize()
        if "left" in self._manual_resize_edges:
            geometry.setLeft(min(geometry.left() + delta.x(), geometry.right() - minimum.width()))
        if "right" in self._manual_resize_edges:
            geometry.setRight(max(geometry.right() + delta.x(), geometry.left() + minimum.width()))
        if "top" in self._manual_resize_edges:
            geometry.setTop(min(geometry.top() + delta.y(), geometry.bottom() - minimum.height()))
        if "bottom" in self._manual_resize_edges:
            geometry.setBottom(max(geometry.bottom() + delta.y(), geometry.top() + minimum.height()))
        self.setGeometry(geometry)

    def _build_pages(self) -> None:
        self.pages: dict[str, QWidget] = {}
        self._build_midi_page()
        self._build_humanizer_page()
        self._build_search_page()
        self._build_library_page()
        self._build_sheet_page()
        self._build_settings_page()

    # MIDI page --------------------------------------------------------------
    def _build_midi_page(self) -> None:
        page, layout = self._page("MIDI", "Import, convert, and play Roblox Virtual Piano songs.")

        self.midi_status = StatusBanner()
        layout.addWidget(self.midi_status)

        choose_card, choose = self._card("1. Choose Song")
        choose_row = QHBoxLayout()
        self.search_online_button = self._primary_button("Search Internet")
        self.import_midi_button = QPushButton("Import MIDI File")
        self.open_saved_song_button = QPushButton("Open Saved Songs")
        self.search_online_button.clicked.connect(lambda: self.show_page("search"))
        self.import_midi_button.clicked.connect(self.import_local_midi)
        self.open_saved_song_button.clicked.connect(self.open_saved_song_picker)
        choose_row.addWidget(self.search_online_button, 1)
        choose_row.addWidget(self.import_midi_button, 1)
        choose_row.addWidget(self.open_saved_song_button, 1)
        choose.addLayout(choose_row)
        self.midi_file_label = QLabel("No MIDI selected")
        self.midi_file_label.setObjectName("muted")
        choose.addWidget(self.midi_file_label)
        layout.addWidget(choose_card)

        convert_card, convert = self._card("2. Convert")
        preset_row = QHBoxLayout()
        preset_row.addWidget(QLabel("Preset"))
        self.preset_group = QButtonGroup(self)
        self.preset_buttons: dict[str, QPushButton] = {}
        for preset in ("balanced", "melody", "full", "custom"):
            button = QPushButton(preset.title())
            button.setCheckable(True)
            button.setObjectName("segmentedButton")
            self.preset_group.addButton(button)
            self.preset_buttons[preset] = button
            preset_row.addWidget(button)
        self.preset_buttons[getattr(CFG, "conversion_preset", "balanced") if getattr(CFG, "conversion_preset", "balanced") in self.preset_buttons else "balanced"].setChecked(True)
        self.preset_group.buttonClicked.connect(lambda _button: self._preset_changed())
        preset_row.addStretch(1)
        self.mapping_summary_label = QLabel()
        self.mapping_summary_label.setObjectName("muted")
        self.change_mapping_link = QPushButton("Change Mapping")
        self.change_mapping_link.clicked.connect(lambda: self.show_page("settings"))
        preset_row.addWidget(self.mapping_summary_label)
        preset_row.addWidget(self.change_mapping_link)
        convert.addLayout(preset_row)
        self.advanced_group = self._build_advanced_controls()
        convert.addWidget(self.advanced_group)
        self.convert_button = self._primary_button("Convert")
        self.convert_button.clicked.connect(self.convert_midi)
        convert.addWidget(self.convert_button, alignment=Qt.AlignLeft)
        self.convert_summary = QLabel("Converted songs are auto-saved to the configured save folder.")
        self.convert_summary.setWordWrap(True)
        self.convert_summary.setObjectName("muted")
        convert.addWidget(self.convert_summary)
        layout.addWidget(convert_card)

        layout.addStretch(1)

        self.pages["midi"] = self._page_scroller(page)
        self.stack.addWidget(self.pages["midi"])

    def _build_advanced_controls(self) -> QGroupBox:
        group = QGroupBox("Custom conversion options")
        group.setObjectName("advancedBox")
        form = QFormLayout(group)
        def set_combo_text(combo: QComboBox, value: str) -> None:
            index = combo.findText(str(value))
            if index >= 0:
                combo.setCurrentIndex(index)

        self.transpose_spin = QSpinBox()
        self.transpose_spin.setRange(-48, 48)
        self.transpose_spin.setValue(int(getattr(CFG, "conversion_transpose", 0)))
        self.min_duration_spin = QDoubleSpinBox()
        self.min_duration_spin.setRange(0.0, 2.0)
        self.min_duration_spin.setSingleStep(0.01)
        self.min_duration_spin.setValue(float(getattr(CFG, "conversion_min_duration", 0.06)))
        self.merge_spin = QDoubleSpinBox()
        self.merge_spin.setRange(0.0, 0.5)
        self.merge_spin.setSingleStep(0.01)
        self.merge_spin.setValue(float(getattr(CFG, "conversion_chord_merge", 0.03)))
        self.max_keys_spin = QSpinBox()
        self.max_keys_spin.setRange(1, 16)
        self.max_keys_spin.setValue(int(getattr(CFG, "conversion_max_keys", getattr(CFG, "default_max_keys", 6))))
        self.range_combo = QComboBox()
        self.range_combo.addItems(["octave_shift", "skip"])
        set_combo_text(self.range_combo, getattr(CFG, "conversion_range_handling", "octave_shift"))
        self.arrangement_combo = QComboBox()
        self.arrangement_combo.addItems(["auto", "balanced", "melody", "full"])
        set_combo_text(self.arrangement_combo, getattr(CFG, "conversion_arrangement", "auto"))
        self.instrument_combo = QComboBox()
        self.instrument_combo.addItems(["auto", "piano", "all"])
        set_combo_text(self.instrument_combo, getattr(CFG, "conversion_instrument_filter", "auto"))
        self.max_duration_spin = QDoubleSpinBox()
        self.max_duration_spin.setRange(0.04, 10.0)
        self.max_duration_spin.setSingleStep(0.05)
        self.max_duration_spin.setValue(float(getattr(CFG, "conversion_max_duration", getattr(CFG, "default_max_duration", 0.35))))
        self.hold_scale_spin = QDoubleSpinBox()
        self.hold_scale_spin.setRange(0.05, 1.5)
        self.hold_scale_spin.setSingleStep(0.05)
        self.hold_scale_spin.setValue(float(getattr(CFG, "conversion_hold_scale", getattr(CFG, "default_hold_scale", 0.55))))
        self.ignore_drums_check = QCheckBox("Ignore percussion channel")
        self.ignore_drums_check.setChecked(bool(getattr(CFG, "conversion_ignore_drums", getattr(CFG, "default_ignore_drums", True))))
        self.track_combo = QComboBox()
        self.track_combo.setEditable(True)
        self.track_combo.addItem("Auto", "")
        remembered_track = str(getattr(CFG, "conversion_track", "") or "")
        if remembered_track:
            self.track_combo.addItem(remembered_track, remembered_track)
            self.track_combo.setCurrentIndex(1)
        self.track_edit = self.track_combo.lineEdit()
        if self.track_edit:
            self.track_edit.setPlaceholderText("Auto or zero-based track index")
        form.addRow("Transpose", self.transpose_spin)
        form.addRow("Minimum duration", self.min_duration_spin)
        form.addRow("Chord merge", self.merge_spin)
        form.addRow("Max simultaneous keys", self.max_keys_spin)
        form.addRow("Range handling", self.range_combo)
        form.addRow("Arrangement", self.arrangement_combo)
        form.addRow("Instrument filter", self.instrument_combo)
        form.addRow("Max hold duration", self.max_duration_spin)
        form.addRow("Hold scale", self.hold_scale_spin)
        form.addRow("Percussion", self.ignore_drums_check)
        form.addRow("Track", self.track_combo)
        for spin in (
            self.transpose_spin,
            self.min_duration_spin,
            self.merge_spin,
            self.max_keys_spin,
            self.max_duration_spin,
            self.hold_scale_spin,
        ):
            spin.valueChanged.connect(lambda *_: self._remember_conversion_settings(persist=True))
        for combo in (self.range_combo, self.arrangement_combo, self.instrument_combo):
            combo.currentTextChanged.connect(lambda *_: self._remember_conversion_settings(persist=True))
        self.ignore_drums_check.toggled.connect(lambda *_: self._remember_conversion_settings(persist=True))
        self.track_combo.currentTextChanged.connect(lambda *_: self._remember_conversion_settings(persist=True))
        if self.track_edit:
            self.track_edit.textChanged.connect(lambda *_: self._remember_conversion_settings(persist=True))
        group.setVisible(False)
        return group

    # Humanizer page --------------------------------------------------------
    def _build_humanizer_page(self) -> None:
        page, layout = self._page("Humanizer", "Add bounded performance variation to MIDI playback without changing saved songs.")
        self.humanizer_status = StatusBanner()
        self.humanizer_status.set_message("Humanization is generated in memory. Converted JSON files remain unchanged.")
        layout.addWidget(self.humanizer_status)

        performance_card, performance = self._card("Performance")
        enable_row = QHBoxLayout()
        self.humanizer_enable_check = QCheckBox("Enable MIDI humanizer")
        self.humanizer_enable_check.setChecked(bool(getattr(CFG, "humanizer_enabled", False)))
        enable_row.addWidget(self.humanizer_enable_check)
        enable_row.addStretch(1)
        performance.addLayout(enable_row)

        preset_row = QHBoxLayout()
        preset_row.addWidget(QLabel("Preset"))
        self.humanizer_preset_group = QButtonGroup(self)
        self.humanizer_preset_buttons: dict[str, QPushButton] = {}
        current_preset = str(getattr(CFG, "humanizer_preset", "natural") or "natural")
        for preset in ("subtle", "natural", "loose", "custom"):
            button = QPushButton(preset.title())
            button.setCheckable(True)
            button.setObjectName("segmentedButton")
            button.setChecked(preset == current_preset)
            self.humanizer_preset_group.addButton(button)
            self.humanizer_preset_buttons[preset] = button
            preset_row.addWidget(button)
        if not self.humanizer_preset_group.checkedButton():
            self.humanizer_preset_buttons["natural"].setChecked(True)
        preset_row.addStretch(1)
        performance.addLayout(preset_row)

        intensity_form = QFormLayout()
        self.humanizer_intensity_slider = QSlider(Qt.Horizontal)
        self.humanizer_intensity_slider.setRange(0, 100)
        self.humanizer_intensity_slider.setSingleStep(1)
        self.humanizer_intensity_slider.setPageStep(5)
        self.humanizer_intensity_slider.setTickInterval(5)
        self.humanizer_intensity_slider.setTickPosition(QSlider.TicksBelow)
        self.humanizer_intensity_slider.setToolTip("Drag or use arrow keys for 1% adjustments; track clicks move 5%.")
        self.humanizer_intensity_slider.setValue(int(getattr(CFG, "humanizer_intensity", 35)))
        self.humanizer_intensity_value = QLabel()
        self.humanizer_intensity_value.setObjectName("valueLabel")
        intensity_form.addRow(
            "Intensity",
            self._slider_value_row(self.humanizer_intensity_slider, self.humanizer_intensity_value),
        )
        performance.addLayout(intensity_form)
        self.humanizer_summary_label = QLabel()
        self.humanizer_summary_label.setObjectName("detailsText")
        self.humanizer_summary_label.setWordWrap(True)
        performance.addWidget(self.humanizer_summary_label)
        layout.addWidget(performance_card)

        effects_card, effects = self._card("Effects")
        effects_grid = QGridLayout()
        self.humanizer_timing_check = QCheckBox("Timing variation")
        self.humanizer_hold_check = QCheckBox("Hold variation")
        self.humanizer_chord_check = QCheckBox("Chord spread")
        self.humanizer_drift_check = QCheckBox("Phrase drift")
        self.humanizer_wrong_check = QCheckBox("Adjacent wrong keys")
        self.humanizer_repeat_check = QCheckBox("Repeat the same performance")
        effect_values = (
            (self.humanizer_timing_check, "humanizer_timing", True),
            (self.humanizer_hold_check, "humanizer_hold", True),
            (self.humanizer_chord_check, "humanizer_chord_spread", True),
            (self.humanizer_drift_check, "humanizer_phrase_drift", True),
            (self.humanizer_wrong_check, "humanizer_wrong_notes", True),
            (self.humanizer_repeat_check, "humanizer_repeat_performance", False),
        )
        for index, (check, field, default) in enumerate(effect_values):
            check.setChecked(bool(getattr(CFG, field, default)))
            effects_grid.addWidget(check, index // 2, index % 2)
        effects.addLayout(effects_grid)
        layout.addWidget(effects_card)

        tools_card, tools = self._card("Performance Tools")
        silence_row = QHBoxLayout()
        self.auto_skip_silence_check = QCheckBox("Automatically skip silent gaps longer than")
        self.auto_skip_silence_check.setChecked(bool(getattr(CFG, "auto_skip_silence", False)))
        self.auto_skip_threshold_spin = QDoubleSpinBox()
        self.auto_skip_threshold_spin.setRange(0.5, 30.0)
        self.auto_skip_threshold_spin.setSingleStep(0.5)
        self.auto_skip_threshold_spin.setSuffix(" s")
        self.auto_skip_threshold_spin.setValue(float(getattr(CFG, "auto_skip_threshold", 3.0)))
        silence_row.addWidget(self.auto_skip_silence_check)
        silence_row.addWidget(self.auto_skip_threshold_spin)
        silence_row.addStretch(1)
        tools.addLayout(silence_row)

        alternate_row = QHBoxLayout()
        alternate_row.addWidget(QLabel("F1 hold song"))
        self.quick_switch_song_label = QLabel("No alternate song selected")
        self.quick_switch_song_label.setObjectName("songName")
        self.select_quick_switch_button = QPushButton("Choose Song")
        self.clear_quick_switch_button = QPushButton("Clear")
        self.select_quick_switch_button.clicked.connect(self.select_quick_switch_song)
        self.clear_quick_switch_button.clicked.connect(self.clear_quick_switch_song)
        alternate_row.addWidget(self.quick_switch_song_label, 1)
        alternate_row.addWidget(self.select_quick_switch_button)
        alternate_row.addWidget(self.clear_quick_switch_button)
        tools.addLayout(alternate_row)
        shortcut_note = QLabel("Hold the configured switch key during MIDI playback to temporarily play this song. Release it to resume the original.")
        shortcut_note.setObjectName("muted")
        shortcut_note.setWordWrap(True)
        tools.addWidget(shortcut_note)
        layout.addWidget(tools_card)

        reset = QPushButton("Reset Humanizer")
        reset.clicked.connect(self.reset_humanizer_settings)
        layout.addWidget(reset, alignment=Qt.AlignRight)
        layout.addStretch(1)

        self.humanizer_enable_check.toggled.connect(self._humanizer_settings_changed)
        self.humanizer_intensity_slider.valueChanged.connect(self._humanizer_settings_changed)
        self.humanizer_preset_group.buttonClicked.connect(self._humanizer_preset_clicked)
        for check in (
            self.humanizer_timing_check,
            self.humanizer_hold_check,
            self.humanizer_chord_check,
            self.humanizer_drift_check,
            self.humanizer_wrong_check,
            self.humanizer_repeat_check,
            self.auto_skip_silence_check,
        ):
            check.toggled.connect(self._humanizer_settings_changed)
        self.auto_skip_threshold_spin.valueChanged.connect(self._humanizer_settings_changed)
        self._update_humanizer_ui()

        self.pages["humanizer"] = self._page_scroller(page)
        self.stack.addWidget(self.pages["humanizer"])

    # Search page ------------------------------------------------------------
    def _build_search_page(self) -> None:
        page, layout = self._page("Search", "Find MIDI files and import them safely.")
        self.search_status = StatusBanner()
        layout.addWidget(self.search_status)
        top = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search song name")
        self.search_edit.setText(str(getattr(CFG, "last_search_query", "") or ""))
        self.search_edit.returnPressed.connect(self.search_online)
        self.search_button = self._primary_button("Search")
        self.search_button.clicked.connect(self.search_online)
        self.cancel_search_button = QPushButton("Cancel")
        self.cancel_search_button.setEnabled(False)
        self.cancel_search_button.clicked.connect(self.cancel_search)
        self.search_status.action_activated.connect(self.open_failed_download_action)
        top.addWidget(self.search_edit, 1)
        top.addWidget(self.search_button)
        top.addWidget(self.cancel_search_button)
        layout.addLayout(top)

        filter_row = QHBoxLayout()
        self.import_filter = QComboBox()
        self.import_filter.addItems(["All", "Direct Import", "Manual"])
        mode_filter = str(getattr(CFG, "search_mode_filter", "All") or "All")
        self.import_filter.setCurrentText(mode_filter if self.import_filter.findText(mode_filter) >= 0 else "All")
        self.license_filter = QComboBox()
        self.license_filter.addItems(["All", "Clean", "Unknown", "Manual Check"])
        license_filter = str(getattr(CFG, "search_license_filter", "All") or "All")
        self.license_filter.setCurrentText(license_filter if self.license_filter.findText(license_filter) >= 0 else "All")
        self.import_filter.currentTextChanged.connect(self.search_filter_changed)
        self.license_filter.currentTextChanged.connect(self.search_filter_changed)
        filter_row.addWidget(QLabel("Mode"))
        filter_row.addWidget(self.import_filter)
        filter_row.addWidget(QLabel("License"))
        filter_row.addWidget(self.license_filter)
        filter_row.addStretch(1)
        layout.addLayout(filter_row)

        self.search_table = QTableWidget(0, len(SEARCH_TABLE_COLUMNS))
        self.search_table.setHorizontalHeaderLabels([label for _key, label in SEARCH_TABLE_COLUMNS])
        search_header = self.search_table.horizontalHeader()
        search_header.setSectionsClickable(True)
        search_header.setSortIndicatorShown(False)
        search_header.sectionClicked.connect(self.sort_search_table_by_column)
        search_header.setStretchLastSection(False)
        search_header.setMinimumSectionSize(48)
        search_header.setSectionsMovable(False)
        search_header.setSectionResizeMode(QHeaderView.Interactive)
        search_header.sectionResized.connect(self.search_column_resized)
        self.search_table.setHorizontalScrollMode(QTableWidget.ScrollPerPixel)
        self._apply_search_column_widths()
        self.search_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.search_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.search_table.currentCellChanged.connect(lambda _row, _col, _prev_row, _prev_col: self.update_search_details())
        layout.addWidget(self.search_table, 1)

        details_card, details_layout = self._card("Result Details")
        self.search_details = QLabel("Select a search result.")
        self.search_details.setObjectName("detailsText")
        self.search_details.setWordWrap(True)
        details_layout.addWidget(self.search_details)
        layout.addWidget(details_card)

        issues_row = QHBoxLayout()
        self.provider_issues_button = QPushButton("Provider issues")
        self.provider_issues_button.setCheckable(True)
        self.provider_issues_button.setEnabled(False)
        self.provider_issues_button.clicked.connect(lambda checked: self.provider_errors.setVisible(checked))
        self.copy_provider_errors_button = QPushButton("Copy details")
        self.copy_provider_errors_button.setEnabled(False)
        self.copy_provider_errors_button.clicked.connect(self.copy_provider_errors)
        issues_row.addWidget(self.provider_issues_button)
        issues_row.addWidget(self.copy_provider_errors_button)
        issues_row.addStretch(1)
        layout.addLayout(issues_row)
        self.provider_errors = QPlainTextEdit()
        self.provider_errors.setReadOnly(True)
        self.provider_errors.setVisible(False)
        layout.addWidget(self.provider_errors)
        self.pages["search"] = self._page_scroller(page)
        self.stack.addWidget(self.pages["search"])

    def _apply_search_column_widths(self) -> None:
        widths = list(getattr(CFG, "search_column_widths", []) or [])
        if len(widths) != len(SEARCH_TABLE_COLUMNS):
            widths = SEARCH_TABLE_DEFAULT_WIDTHS
        self._applying_search_column_widths = True
        try:
            for col, width in enumerate(widths):
                self.search_table.setColumnWidth(col, max(48, int(width)))
        finally:
            self._applying_search_column_widths = False

    def search_column_resized(self, _logical_index: int, _old_size: int, _new_size: int) -> None:
        if self._applying_search_column_widths or not hasattr(self, "search_table"):
            return
        CFG.search_column_widths = [self.search_table.columnWidth(col) for col in range(len(SEARCH_TABLE_COLUMNS))]
        if not self._loading_state and self.persist_on_close:
            core.save_cfg()

    # Library page -----------------------------------------------------------
    def _build_library_page(self) -> None:
        page, layout = self._page("Library", "Saved songs that were automatically converted and kept for replay.")
        self.legacy_library_banner = StatusBanner()
        self.legacy_library_banner.label.setVisible(False)
        self.legacy_library_banner.setVisible(False)
        legacy_row = QHBoxLayout()
        self.legacy_library_message = QLabel()
        self.legacy_library_message.setWordWrap(True)
        self.copy_legacy_button = QPushButton("Copy All To Library")
        self.dismiss_legacy_button = QPushButton("Dismiss")
        self.copy_legacy_button.clicked.connect(self.copy_legacy_songs_to_library)
        self.dismiss_legacy_button.clicked.connect(self.dismiss_legacy_library_notice)
        legacy_row.addWidget(self.legacy_library_message, 1)
        legacy_row.addWidget(self.copy_legacy_button)
        legacy_row.addWidget(self.dismiss_legacy_button)
        self.legacy_library_banner.layout().addLayout(legacy_row)
        layout.addWidget(self.legacy_library_banner)

        toolbar = QHBoxLayout()
        self.library_filter = QLineEdit()
        self.library_filter.setPlaceholderText("Search library")
        self.library_filter_timer = QTimer(self)
        self.library_filter_timer.setSingleShot(True)
        self.library_filter_timer.setInterval(90)
        self.library_filter_timer.timeout.connect(self._render_library_rows)
        self.library_filter.textChanged.connect(self._schedule_library_filter)
        self.library_favorites_only_check = QCheckBox("Favorites only")
        self.library_favorites_only_check.setChecked(bool(getattr(CFG, "library_favorites_only", False)))
        self.library_favorites_only_check.toggled.connect(self.library_filter_changed)
        self.library_sort_combo = QComboBox()
        for key, label in LIBRARY_SORT_OPTIONS.items():
            self.library_sort_combo.addItem(label, key)
        sort_index = self.library_sort_combo.findData(getattr(CFG, "library_sort", "favorite_title"))
        self.library_sort_combo.setCurrentIndex(sort_index if sort_index >= 0 else 0)
        self.library_sort_combo.currentIndexChanged.connect(self.library_filter_changed)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.refresh_library_async)
        toolbar.addWidget(self.library_filter, 1)
        toolbar.addWidget(self.library_favorites_only_check)
        toolbar.addWidget(QLabel("Sort"))
        toolbar.addWidget(self.library_sort_combo)
        toolbar.addWidget(refresh)
        layout.addLayout(toolbar)

        self.library_table = QTableWidget(0, len(LIBRARY_TABLE_COLUMNS))
        self.library_table.setHorizontalHeaderLabels([label for _key, label in LIBRARY_TABLE_COLUMNS])
        library_header = self.library_table.horizontalHeader()
        library_header.setStretchLastSection(False)
        library_header.setMinimumSectionSize(48)
        library_header.setSectionsMovable(False)
        library_header.setSectionResizeMode(QHeaderView.Interactive)
        library_header.sectionResized.connect(self.library_column_resized)
        self.library_table.setHorizontalScrollMode(QTableWidget.ScrollPerPixel)
        self._apply_library_column_widths()
        self.library_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.library_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.library_table.currentCellChanged.connect(lambda _row, _col, _prev_row, _prev_col: self.library_selection_changed())
        layout.addWidget(self.library_table, 1)

        self.library_details = QLabel("Select a converted song.")
        self.library_details.setObjectName("detailsText")
        self.library_details.setWordWrap(True)
        detail_card, detail_layout = self._card("Selected Song")
        detail_layout.addWidget(self.library_details)
        button_row = QHBoxLayout()
        self.library_play_button = self._primary_button("Play")
        self.library_favorite_button = QPushButton("Star")
        self.library_rename_button = QPushButton("Rename")
        self.library_copy_button = QPushButton("Copy to My Library")
        self.library_open_button = QPushButton("Open Folder")
        self.library_delete_button = QPushButton("Delete")
        self.library_delete_button.setObjectName("dangerButton")
        self.library_play_button.clicked.connect(self.play_library_selection)
        self.library_favorite_button.clicked.connect(self.toggle_library_favorite)
        self.library_rename_button.clicked.connect(self.rename_library_selection)
        self.library_copy_button.clicked.connect(self.copy_library_selection_to_user_library)
        self.library_open_button.clicked.connect(self.open_library_folder)
        self.library_delete_button.clicked.connect(self.delete_library_selection)
        for button in (
            self.library_play_button,
            self.library_favorite_button,
            self.library_rename_button,
            self.library_copy_button,
            self.library_open_button,
            self.library_delete_button,
        ):
            button_row.addWidget(button)
        button_row.addStretch(1)
        detail_layout.addLayout(button_row)
        layout.addWidget(detail_card)
        self.pages["library"] = self._page_scroller(page)
        self.stack.addWidget(self.pages["library"])

    def _apply_library_column_widths(self) -> None:
        widths = list(getattr(CFG, "library_column_widths", []) or [])
        if len(widths) != len(LIBRARY_TABLE_COLUMNS):
            widths = LIBRARY_TABLE_DEFAULT_WIDTHS
        self._applying_library_column_widths = True
        try:
            for col, width in enumerate(widths):
                self.library_table.setColumnWidth(col, max(48, int(width)))
        finally:
            self._applying_library_column_widths = False

    def library_column_resized(self, _logical_index: int, _old_size: int, _new_size: int) -> None:
        if self._applying_library_column_widths or not hasattr(self, "library_table"):
            return
        CFG.library_column_widths = [self.library_table.columnWidth(col) for col in range(len(LIBRARY_TABLE_COLUMNS))]
        if not self._loading_state and self.persist_on_close:
            core.save_cfg()

    # Sheet page -------------------------------------------------------------
    def _build_sheet_page(self) -> None:
        page, layout = self._page("Sheet Player", "Classic VP Autoplayer text sheets.")
        self.sheet_status = StatusBanner()
        self.sheet_status.set_message("Sheet mode uses BPM and subdivision. MIDI songs use timestamped timing.")
        layout.addWidget(self.sheet_status)
        content = QHBoxLayout()

        choose_card, choose = self._card("Choose Sheet")
        folder_row = QHBoxLayout()
        self.sheet_folder_edit = QLineEdit(str(CFG.folder))
        self.sheet_folder_edit.setReadOnly(True)
        browse = QPushButton("Browse")
        browse.clicked.connect(self.pick_sheet_folder)
        folder_row.addWidget(self.sheet_folder_edit, 1)
        folder_row.addWidget(browse)
        choose.addLayout(folder_row)
        self.sheet_combo = QComboBox()
        self.sheet_combo.currentTextChanged.connect(self.sheet_changed)
        choose.addWidget(self.sheet_combo)
        self.sheet_preview = QPlainTextEdit()
        self.sheet_preview.setReadOnly(True)
        choose.addWidget(self.sheet_preview, 1)
        content.addWidget(choose_card, 1)

        timing_card, timing = self._card("Timing")
        form = QFormLayout()
        self.bpm_spin = QSpinBox()
        self.bpm_spin.setRange(1, 400)
        self.subdiv_spin = QDoubleSpinBox()
        self.subdiv_spin.setRange(0.1, 32)
        self.subdiv_spin.setSingleStep(0.1)
        self.human_slider = QSlider(Qt.Horizontal)
        self.human_slider.setRange(0, 100)
        self.hold_slider = QSlider(Qt.Horizontal)
        self.hold_slider.setRange(0, 100)
        self.human_value_label = QLabel()
        self.hold_value_label = QLabel()
        self.human_value_label.setObjectName("valueLabel")
        self.hold_value_label.setObjectName("valueLabel")
        self.human_slider.valueChanged.connect(lambda value: self._update_percent_label(self.human_value_label, value))
        self.hold_slider.valueChanged.connect(lambda value: self._update_percent_label(self.hold_value_label, value))
        self.note_edit = QTextEdit()
        self.note_edit.setFixedHeight(90)
        form.addRow("BPM", self.bpm_spin)
        form.addRow("Subdivision", self.subdiv_spin)
        form.addRow("Humanise %", self._slider_value_row(self.human_slider, self.human_value_label))
        form.addRow("Hold %", self._slider_value_row(self.hold_slider, self.hold_value_label))
        form.addRow("Note", self.note_edit)
        timing.addLayout(form)
        sheet_buttons = QHBoxLayout()
        play_sheet = self._primary_button("Play Sheet")
        save_sheet = QPushButton("Save Sheet Settings")
        play_sheet.clicked.connect(self.play_sheet)
        save_sheet.clicked.connect(self.save_sheet_settings)
        sheet_buttons.addWidget(save_sheet)
        sheet_buttons.addWidget(play_sheet)
        timing.addLayout(sheet_buttons)
        content.addWidget(timing_card, 1)

        layout.addLayout(content, 1)
        self.pages["sheets"] = self._page_scroller(page)
        self.stack.addWidget(self.pages["sheets"])

    # Settings page ----------------------------------------------------------
    def _build_settings_page(self) -> None:
        page, layout = self._page("Settings", "Playback, mappings, providers, and defaults.")

        playback_card, playback = self._card("Playback")
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.target_combo = QComboBox()
        self.target_combo.setEditable(True)
        self.refresh_windows_button = QPushButton("Refresh Windows")
        self.refresh_windows_button.clicked.connect(self.refresh_windows)
        target_row = QHBoxLayout()
        target_row.addWidget(self.target_combo, 1)
        target_row.addWidget(self.refresh_windows_button)
        self.auto_pause_check = QCheckBox("Auto-pause when Roblox is not focused")
        self.always_on_top_check = QCheckBox(f"Keep {APP_TITLE} above other windows")
        self.always_on_top_check.setChecked(bool(getattr(CFG, "always_on_top", True)))
        self.always_on_top_check.toggled.connect(self.always_on_top_changed)
        self.hotkey_edit = QLineEdit(CFG.toggle)
        self.quick_switch_hotkey_edit = QLineEdit(str(getattr(CFG, "quick_switch_hotkey", "f1")))
        self.speed_up_hotkey_edit = QLineEdit(str(getattr(CFG, "speed_up_hotkey", "up")))
        self.speed_down_hotkey_edit = QLineEdit(str(getattr(CFG, "speed_down_hotkey", "down")))
        self.skip_next_hotkey_edit = QLineEdit(str(getattr(CFG, "skip_next_hotkey", "right")))
        form.addRow("Target window", target_row)
        form.addRow("Auto-pause", self.auto_pause_check)
        form.addRow("Always on top", self.always_on_top_check)
        form.addRow("Play / pause", self.hotkey_edit)
        form.addRow("Hold alternate song", self.quick_switch_hotkey_edit)
        form.addRow("Speed up", self.speed_up_hotkey_edit)
        form.addRow("Speed down", self.speed_down_hotkey_edit)
        form.addRow("Next note", self.skip_next_hotkey_edit)
        shortcut_note = QLabel("Playback-control shortcuts are global only while a MIDI song is active.")
        shortcut_note.setObjectName("muted")
        shortcut_note.setWordWrap(True)
        form.addRow("", shortcut_note)
        playback.addLayout(form)
        layout.addWidget(playback_card)

        appearance_card, appearance = self._card("Appearance")
        appearance_form = QFormLayout()
        appearance_form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.theme_combo = QComboBox()
        for key, label in THEME_OPTIONS.items():
            self.theme_combo.addItem(label, key)
        current_theme = self._configured_theme_key()
        index = max(0, self.theme_combo.findData(current_theme))
        self.theme_combo.setCurrentIndex(index)
        self.theme_combo.currentTextChanged.connect(self.theme_changed)
        appearance_form.addRow("Theme", self.theme_combo)
        appearance_note = QLabel("System follows your Windows app theme. Other themes are built-in and remembered.")
        appearance_note.setObjectName("muted")
        appearance_note.setWordWrap(True)
        appearance.addLayout(appearance_form)
        appearance.addWidget(appearance_note)
        layout.addWidget(appearance_card)

        storage_card, storage = self._card("Storage")
        storage_intro = QLabel("Saved JSON songs and imported MIDI files are kept here. Missing folders are created automatically.")
        storage_intro.setObjectName("muted")
        storage_intro.setWordWrap(True)
        self.song_library_path_edit = QLineEdit()
        self.song_library_path_edit.setReadOnly(True)
        change_storage = QPushButton("Change")
        open_storage = QPushButton("Open Saved Songs")
        open_data = QPushButton("Open Data Folder")
        reset_storage = QPushButton("Use Default")
        reset_layout = QPushButton("Reset Window Layout")
        change_storage.clicked.connect(self.select_song_library_folder)
        open_storage.clicked.connect(lambda: self.open_folder(core.song_library_dir()))
        open_data.clicked.connect(self.open_data_folder)
        reset_storage.clicked.connect(self.reset_song_library_folder)
        reset_layout.clicked.connect(self.reset_window_layout)
        storage_row = QHBoxLayout()
        storage_row.addWidget(change_storage)
        storage_row.addWidget(open_storage)
        storage_row.addWidget(open_data)
        storage_row.addWidget(reset_storage)
        storage_row.addWidget(reset_layout)
        storage_row.addStretch(1)
        storage.addWidget(storage_intro)
        storage.addWidget(self.song_library_path_edit)
        storage.addLayout(storage_row)
        layout.addWidget(storage_card)

        mapping_card, mapping = self._card("Mapping")
        mapping_intro = QLabel("Mappings convert MIDI notes into Roblox keyboard keys. Keep mapping JSON separate from saved song JSON.")
        mapping_intro.setObjectName("muted")
        mapping_intro.setWordWrap(True)
        self.mapping_label = QLabel()
        self.mapping_label.setObjectName("songName")
        self.mapping_path_edit = QLineEdit()
        self.mapping_path_edit.setReadOnly(True)
        self.mapping_preview_label = QLabel()
        self.mapping_preview_label.setObjectName("detailsText")
        self.mapping_preview_label.setWordWrap(True)
        change_map = QPushButton("Change")
        edit_map = QPushButton("Edit Mapping")
        open_map = QPushButton("Open Folder")
        change_map.clicked.connect(self.select_mapping)
        edit_map.clicked.connect(self.edit_mapping)
        open_map.clicked.connect(lambda: self.open_folder(self.mapping_path.parent))
        mapping.addWidget(mapping_intro)
        mapping.addWidget(self.mapping_label)
        mapping.addWidget(self.mapping_preview_label)
        mapping.addWidget(self.mapping_path_edit)
        mapping_row = QHBoxLayout()
        mapping_row.addWidget(change_map)
        mapping_row.addWidget(edit_map)
        mapping_row.addWidget(open_map)
        mapping_row.addStretch(1)
        mapping.addLayout(mapping_row)
        layout.addWidget(mapping_card)

        defaults_card, defaults = self._card("Conversion Defaults")
        defaults_form = QFormLayout()
        defaults_form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.default_preset_combo = QComboBox()
        self.default_preset_combo.addItems(["balanced", "melody", "full", "custom"])
        self.default_preset_combo.setCurrentText(getattr(CFG, "conversion_preset", "balanced"))
        self.default_max_keys_spin = QSpinBox()
        self.default_max_keys_spin.setRange(1, 16)
        self.default_max_keys_spin.setValue(int(getattr(CFG, "default_max_keys", 6)))
        self.default_hold_spin = QDoubleSpinBox()
        self.default_hold_spin.setRange(0.05, 1.5)
        self.default_hold_spin.setSingleStep(0.05)
        self.default_hold_spin.setValue(float(getattr(CFG, "default_hold_scale", 0.55)))
        self.default_max_duration_spin = QDoubleSpinBox()
        self.default_max_duration_spin.setRange(0.04, 10.0)
        self.default_max_duration_spin.setSingleStep(0.05)
        self.default_max_duration_spin.setValue(float(getattr(CFG, "default_max_duration", 0.35)))
        self.default_ignore_drums_check = QCheckBox("Ignore drums by default")
        self.default_ignore_drums_check.setChecked(bool(getattr(CFG, "default_ignore_drums", True)))
        defaults_form.addRow("Preset", self.default_preset_combo)
        defaults_form.addRow("Max Keys", self.default_max_keys_spin)
        defaults_form.addRow("Hold", self.default_hold_spin)
        defaults_form.addRow("Max Duration", self.default_max_duration_spin)
        defaults_form.addRow("No drums", self.default_ignore_drums_check)
        defaults.addLayout(defaults_form)
        layout.addWidget(defaults_card)

        providers_card, providers_layout = self._card("MIDI Providers")
        self.provider_checks: dict[str, QCheckBox] = {}
        saved_providers = list(getattr(CFG, "enabled_providers", []) or [])
        provider_selection_configured = bool(
            getattr(CFG, "enabled_providers_configured", False) or saved_providers
        )
        enabled = set(saved_providers if provider_selection_configured else [p.name for p in self.all_providers])
        providers_grid = QGridLayout()
        providers_grid.setHorizontalSpacing(18)
        providers_grid.setVerticalSpacing(6)
        for index, provider in enumerate(self.all_providers):
            check = QCheckBox(provider.name)
            check.setChecked(provider.name in enabled)
            self.provider_checks[provider.name] = check
            providers_grid.addWidget(check, index // 2, index % 2)
            check.toggled.connect(self.provider_selection_changed)
        providers_layout.addLayout(providers_grid)
        layout.addWidget(providers_card)

        legal = QLabel(
            f"Security: {APP_TITLE} sends keyboard input only after you press Play and a live target window is selected. "
            "It does not collect telemetry, credentials, browser cookies, tokens, or Roblox data. "
            "Each provider session is temporary and local to this app process; users never share an account through the app. "
            "A provider may still apply guest limits to people sharing the same public network address. "
            "Only import files you have rights to use. Roblox experiences may have rules about automation."
        )
        legal.setObjectName("muted")
        legal.setWordWrap(True)
        save = self._primary_button("Save Settings")
        save.clicked.connect(self.save_settings)
        layout.addWidget(legal)
        layout.addWidget(save, alignment=Qt.AlignRight)
        layout.addStretch(1)
        self.pages["settings"] = self._page_scroller(page)
        self.stack.addWidget(self.pages["settings"])

    # lifecycle/state --------------------------------------------------------
    def _load_initial_state(self) -> None:
        self.refresh_windows()
        self.refresh_sheets()
        self.refresh_library()
        self.auto_pause_check.setChecked(CFG.auto_pause)
        self.always_on_top_check.setChecked(bool(getattr(CFG, "always_on_top", True)))
        theme_index = self.theme_combo.findData(self._configured_theme_key())
        if theme_index >= 0:
            self.theme_combo.setCurrentIndex(theme_index)
        self.human_slider.setValue(int(CFG.human * 100))
        self.hold_slider.setValue(int(CFG.hold * 100))
        self._update_percent_label(self.human_value_label, self.human_slider.value())
        self._update_percent_label(self.hold_value_label, self.hold_slider.value())
        self.bpm_spin.setValue(max(1, int(CFG.bpm)))
        self.subdiv_spin.setValue(float(CFG.subdiv))
        self._update_mapping_label()
        self._update_storage_label()
        quick_switch = app_path(getattr(CFG, "quick_switch_song", None))
        if not quick_switch or not quick_switch.exists():
            CFG.quick_switch_song = None
        self.playback.set_speed(float(getattr(CFG, "playback_speed", 1.0)))
        self.playback.set_humanizer_enabled(bool(getattr(CFG, "humanizer_enabled", False)))
        self._update_humanizer_ui()
        self._refresh_track_picker()
        remembered_song = app_path(self.converted_path) if self.converted_path else None
        if remembered_song and remembered_song.exists():
            if not self._set_converted_song_path(remembered_song):
                self.converted_path = None
                CFG.converted_song = None
                self._update_midi_labels()
        else:
            self.converted_path = None
            CFG.converted_song = None
            self._update_midi_labels()
        self._preset_changed()
        initial = getattr(CFG, "ui_last_page", "midi")
        self.show_page(initial if initial in self.page_keys else "midi")
        if getattr(CFG, "window_geometry", ""):
            try:
                x, y, w, h = [int(part) for part in str(CFG.window_geometry).split(",")]
                self.setGeometry(x, y, w, h)
            except Exception:
                CFG.window_geometry = ""

    def _connect_timer(self) -> None:
        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self.poll_player_queue)
        self.poll_timer.start(50)

    def show_page(self, key: str) -> None:
        if key not in self.page_keys:
            key = "midi"
        self.current_page_key = key
        self.stack.setCurrentWidget(self.pages[key])
        for name, button in self.nav_buttons.items():
            button.setChecked(name == key)
        CFG.ui_last_page = key
        if key == "library":
            self.refresh_library()
        elif key == "sheets":
            self.refresh_sheets()

    # humanizer/settings helpers -------------------------------------------
    def _current_humanizer_profile(self) -> HumanizerProfile:
        return HumanizerProfile(
            enabled=bool(getattr(CFG, "humanizer_enabled", False)),
            intensity=int(getattr(CFG, "humanizer_intensity", 35)),
            timing=bool(getattr(CFG, "humanizer_timing", True)),
            hold=bool(getattr(CFG, "humanizer_hold", True)),
            chord_spread=bool(getattr(CFG, "humanizer_chord_spread", True)),
            phrase_drift=bool(getattr(CFG, "humanizer_phrase_drift", True)),
            wrong_notes=bool(getattr(CFG, "humanizer_wrong_notes", True)),
        )

    def _store_humanizer_settings(self) -> None:
        CFG.humanizer_enabled = self.humanizer_enable_check.isChecked()
        CFG.humanizer_intensity = self.humanizer_intensity_slider.value()
        CFG.humanizer_timing = self.humanizer_timing_check.isChecked()
        CFG.humanizer_hold = self.humanizer_hold_check.isChecked()
        CFG.humanizer_chord_spread = self.humanizer_chord_check.isChecked()
        CFG.humanizer_phrase_drift = self.humanizer_drift_check.isChecked()
        CFG.humanizer_wrong_notes = self.humanizer_wrong_check.isChecked()
        CFG.humanizer_repeat_performance = self.humanizer_repeat_check.isChecked()
        CFG.auto_skip_silence = self.auto_skip_silence_check.isChecked()
        CFG.auto_skip_threshold = self.auto_skip_threshold_spin.value()

    def _update_humanizer_ui(self) -> None:
        self._update_percent_label(self.humanizer_intensity_value, self.humanizer_intensity_slider.value())
        self.humanizer_summary_label.setText(describe_profile(self._current_humanizer_profile()))
        self.auto_skip_threshold_spin.setEnabled(self.auto_skip_silence_check.isChecked())
        self.playback.set_humanizer_enabled(bool(getattr(CFG, "humanizer_enabled", False)))
        self._update_quick_switch_label()

    def _humanizer_settings_changed(self, *_args) -> None:
        if self._applying_humanizer_preset:
            return
        if not self._loading_state:
            CFG.humanizer_preset = "custom"
            if "custom" in self.humanizer_preset_buttons:
                self.humanizer_preset_buttons["custom"].setChecked(True)
        self._store_humanizer_settings()
        self._update_humanizer_ui()
        if not self._loading_state:
            core.save_cfg()
            self._restart_timed_for_profile_change()

    def _humanizer_preset_clicked(self, button: QPushButton) -> None:
        preset = next((name for name, candidate in self.humanizer_preset_buttons.items() if candidate is button), "custom")
        if preset == "custom":
            CFG.humanizer_preset = "custom"
            core.save_cfg()
            return
        values = {
            "subtle": (20, True, True, True, True, False),
            "natural": (35, True, True, True, True, True),
            "loose": (70, True, True, True, True, True),
        }[preset]
        self._applying_humanizer_preset = True
        try:
            self.humanizer_intensity_slider.setValue(values[0])
            for check, checked in zip(
                (
                    self.humanizer_timing_check,
                    self.humanizer_hold_check,
                    self.humanizer_chord_check,
                    self.humanizer_drift_check,
                    self.humanizer_wrong_check,
                ),
                values[1:],
            ):
                check.setChecked(checked)
        finally:
            self._applying_humanizer_preset = False
        CFG.humanizer_preset = preset
        self._store_humanizer_settings()
        self._update_humanizer_ui()
        core.save_cfg()
        self._restart_timed_for_profile_change()

    def reset_humanizer_settings(self) -> None:
        self._applying_humanizer_preset = True
        try:
            self.humanizer_enable_check.setChecked(False)
            self.humanizer_intensity_slider.setValue(35)
            for check in (
                self.humanizer_timing_check,
                self.humanizer_hold_check,
                self.humanizer_chord_check,
                self.humanizer_drift_check,
                self.humanizer_wrong_check,
            ):
                check.setChecked(True)
            self.humanizer_repeat_check.setChecked(False)
            self.auto_skip_silence_check.setChecked(False)
            self.auto_skip_threshold_spin.setValue(3.0)
            self.humanizer_preset_buttons["natural"].setChecked(True)
        finally:
            self._applying_humanizer_preset = False
        CFG.humanizer_preset = "natural"
        self._store_humanizer_settings()
        self._update_humanizer_ui()
        core.save_cfg()
        self._restart_timed_for_profile_change()

    def _update_quick_switch_label(self) -> None:
        path = app_path(getattr(CFG, "quick_switch_song", None))
        if path and path.exists():
            self.quick_switch_song_label.setText(self._timed_song_title(path))
            self.quick_switch_song_label.setToolTip(str(path))
            self.clear_quick_switch_button.setEnabled(True)
        else:
            self.quick_switch_song_label.setText("No alternate song selected")
            self.quick_switch_song_label.setToolTip("")
            self.clear_quick_switch_button.setEnabled(False)

    def select_quick_switch_song(self) -> None:
        paths = self._saved_song_paths()
        if not paths:
            self.humanizer_status.set_message("No saved songs are available.", "info")
            return
        dialog = SavedSongPicker(self, paths, self._timed_song_title, self._is_favorite_song)
        dialog.setWindowTitle("Choose Alternate Song")
        if dialog.exec() == QDialog.Accepted and dialog.selected_path:
            CFG.quick_switch_song = dialog.selected_path
            self._update_quick_switch_label()
            if isinstance(self.player, TimedPlayer):
                self._unregister_playback_hotkeys()
                self._register_playback_hotkeys()
            core.save_cfg()
            self.humanizer_status.set_message(f"Alternate song selected: {self._timed_song_title(dialog.selected_path)}", "success")

    def clear_quick_switch_song(self) -> None:
        CFG.quick_switch_song = None
        self._update_quick_switch_label()
        if isinstance(self.player, TimedPlayer):
            self._unregister_playback_hotkeys()
            self._register_playback_hotkeys()
        core.save_cfg()
        self.humanizer_status.set_message("Alternate song cleared.", "info")

    def _footer_humanizer_toggled(self, enabled: bool) -> None:
        if self.humanizer_enable_check.isChecked() != bool(enabled):
            self.humanizer_enable_check.setChecked(bool(enabled))

    # validation/helpers -----------------------------------------------------
    def _default_mapping_path(self) -> Path:
        return core.APP_DIR / "mappings" / "default_virtual_piano.json"

    def _mapping_validation_error(self, path: str | Path | None) -> str | None:
        resolved = app_path(path)
        if not resolved:
            return "Mapping path is empty."
        if not resolved.exists():
            return f"Mapping file does not exist: {resolved}"
        try:
            NoteMapper.from_file(resolved)
        except Exception as exc:
            return str(exc)
        return None

    def _repair_mapping_path(self, path: str | Path | None) -> Path:
        resolved = app_path(path) or self._default_mapping_path()
        if not self._mapping_validation_error(resolved):
            return resolved
        return self._default_mapping_path()

    def _is_timed_song_json(self, path: str | Path) -> bool:
        try:
            data = load_timed_song(path)
        except Exception:
            return False
        return isinstance(data, dict) and data.get("schema_version") == 1 and "events" in data

    @staticmethod
    def _timed_song_total_seconds(song: dict) -> float:
        return max(
            (float(event["time"]) + float(event.get("duration", 0.06)) for event in song.get("events", [])),
            default=0.0,
        )

    def _timed_song_title(self, path: str | Path | None) -> str:
        if not path:
            return "No converted song loaded"
        resolved = app_path(path) or Path(path)
        try:
            song = load_timed_song(resolved)
            title = str(song.get("title") or "").strip()
        except Exception:
            title = ""
        file_name = display_name(resolved)
        if title and title.casefold() != file_name.casefold():
            return f"{title} ({file_name})"
        return title or file_name

    def _saved_song_paths(self) -> list[Path]:
        return [song.path for song in self._library_songs()]

    def _path_key(self, path: str | Path) -> str:
        return str(Path(path).resolve()).casefold()

    def _library_source_kind(self, path: str | Path) -> str:
        resolved = Path(path).resolve()
        user_root = core.converted_songs_dir().resolve()
        try:
            resolved.relative_to(user_root)
            return "user"
        except ValueError:
            pass
        bundled_root = core.bundled_converted_songs_dir().resolve()
        try:
            resolved.relative_to(bundled_root)
            return "bundled" if getattr(sys, "frozen", False) else "legacy"
        except ValueError:
            return "external"

    def _library_song_for_path(self, path: str | Path) -> LibrarySong:
        resolved = Path(path).resolve()
        source_kind = self._library_source_kind(resolved)
        total_seconds = 0.0
        event_count = 0
        note_count = 0
        try:
            song = load_timed_song(resolved)
            raw_title = str(song.get("title") or "").strip()
            file_name = display_name(resolved)
            title = f"{raw_title} ({file_name})" if raw_title and raw_title.casefold() != file_name.casefold() else raw_title or file_name
            events = list(song.get("events", []))
            total_seconds = self._timed_song_total_seconds(song)
            event_count = len(events)
            note_count = sum(len(event.get("midi_notes", [])) for event in events)
            valid = True
            error = ""
        except Exception as exc:
            title = display_name(resolved)
            valid = False
            error = str(exc)
        try:
            modified_ts = resolved.stat().st_mtime
        except OSError:
            modified_ts = 0.0
        return LibrarySong(
            path=resolved,
            title=title,
            source_kind=source_kind,
            is_deletable=source_kind == "user",
            is_renameable=source_kind == "user",
            is_copyable=source_kind != "user",
            favorite_key=self._library_song_key(resolved),
            valid=valid,
            error=error,
            total_seconds=total_seconds,
            event_count=event_count,
            note_count=note_count,
            modified_ts=modified_ts,
        )

    def _library_songs(self) -> list[LibrarySong]:
        songs: list[LibrarySong] = []
        seen: set[str] = set()
        for index, folder in enumerate(saved_song_dirs()):
            if index == 0:
                folder.mkdir(parents=True, exist_ok=True)
            if not folder.exists():
                continue
            for path in folder.glob("*.json"):
                key = self._path_key(path)
                if key in seen:
                    continue
                seen.add(key)
                songs.append(self._library_song_for_path(path))
        songs.sort(key=lambda song: (not self._is_favorite_song(song.path), song.title.casefold(), song.path.name.casefold()))
        return songs

    def _is_user_library_song(self, path: str | Path) -> bool:
        return self._library_source_kind(path) == "user"

    def _is_bundled_library_song(self, path: str | Path) -> bool:
        return self._library_source_kind(path) in {"bundled", "legacy"}

    def _legacy_library_paths(self) -> list[Path]:
        bundled = core.bundled_converted_songs_dir()
        try:
            if bundled.resolve() == core.converted_songs_dir().resolve():
                return []
        except FileNotFoundError:
            return []
        if not bundled.exists():
            return []
        return sorted(bundled.glob("*.json"))

    def _legacy_library_fingerprint(self, paths: list[Path] | None = None) -> str:
        items = []
        for path in paths if paths is not None else self._legacy_library_paths():
            try:
                stat = path.stat()
                items.append(f"{path.name}:{int(stat.st_mtime)}:{stat.st_size}")
            except OSError:
                items.append(path.name)
        return "|".join(sorted(items))

    def refresh_saved_song_combo(self) -> None:
        if hasattr(self, "open_saved_song_button"):
            if self.library_cache_ready:
                has_songs = bool(self.library_cached_songs)
            else:
                has_songs = bool(self._saved_song_paths())
            self.open_saved_song_button.setEnabled(has_songs)

    def current_saved_song_path(self) -> Path | None:
        return None

    def saved_song_selected(self, _index: int) -> None:
        self.open_saved_song_picker()

    def open_saved_song_picker(self) -> None:
        paths = self._saved_song_paths()
        if not paths:
            self.show_page("library")
            self.midi_status.set_message("No saved songs found yet.", "info")
            return
        dialog = SavedSongPicker(self, paths, self._timed_song_title, self._is_favorite_song)
        if dialog.exec() == QDialog.Accepted and dialog.selected_path:
            if self._set_converted_song_path(dialog.selected_path):
                self.midi_status.set_message(f"Loaded saved song: {self._timed_song_title(dialog.selected_path)}", "success")

    def import_local_midi(self) -> None:
        filename, _filter = QFileDialog.getOpenFileName(
            self,
            "Import MIDI File",
            str(Path.home()),
            "MIDI files (*.mid *.midi);;All files (*)",
        )
        if not filename:
            return
        try:
            imported = self._copy_local_midi(Path(filename))
        except Exception as exc:
            self.midi_status.set_message(f"Import failed: {exc}", "error")
            return
        self._set_imported_midi_path(imported)
        self.midi_status.set_message(f"Imported {imported.name}. Choose a preset and click Convert.", "success")

    def _copy_local_midi(self, source: Path) -> Path:
        source = source.expanduser().resolve()
        if source.suffix.lower() not in {".mid", ".midi"}:
            raise ValueError("Choose a .mid or .midi file.")
        require_file_size(source, MAX_MIDI_FILE_BYTES, "MIDI file")
        with source.open("rb") as handle:
            require_midi_header(handle.read(4))
        describe_midi_tracks(source)

        out_dir = core.imported_songs_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        target = unique_path(out_dir / f"{slugify(source.stem)}{source.suffix.lower()}")
        fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(out_dir))
        temp = Path(temp_name)
        try:
            with source.open("rb") as src, os.fdopen(fd, "wb") as dst:
                shutil.copyfileobj(src, dst, length=DOWNLOAD_CHUNK_BYTES)
                dst.flush()
                os.fsync(dst.fileno())
            os.replace(temp, target)
        except Exception:
            try:
                temp.unlink(missing_ok=True)
            finally:
                raise
        return target

    def _set_imported_midi_path(self, path: Path) -> None:
        self._stop_player_if_replacing_timed_song(path)
        self.midi_path = path
        self.converted_path = None
        CFG.converted_song = None
        self.preferred_mode = "timed"
        self.current_timed_seconds = 0.0
        self.pending_timed_start = 0.0
        self.timed_total_seconds = 0.0
        self.convert_summary.setText("Converted songs are auto-saved to the configured save folder.")
        self.playback.title_label.setText("No song loaded")
        self.playback.set_progress(0, 0)
        self._refresh_track_picker()
        self._update_midi_labels()

    def _update_saved_song_action_buttons(self) -> None:
        self.refresh_saved_song_combo()

    def toggle_saved_song_favorite(self) -> None:
        self.show_page("library")

    def _is_player_for_timed_song(self, path: str | Path | None) -> bool:
        if not isinstance(self.player, TimedPlayer) or not path:
            return False
        try:
            return self.player.song_path.resolve() == Path(path).resolve()
        except Exception:
            return False

    def _stop_player_if_replacing_timed_song(self, path: str | Path) -> None:
        if self.player and not self._is_player_for_timed_song(path):
            self.stop_player()

    def rename_saved_song_selection(self) -> None:
        self.show_page("library")

    def delete_saved_song_selection(self) -> None:
        self.show_page("library")

    def _set_converted_song_path(self, path: str | Path) -> bool:
        resolved = app_path(path)
        if not resolved or not resolved.exists():
            self.midi_status.set_message("Converted song does not exist.", "error")
            return False
        try:
            song = load_timed_song(resolved)
        except Exception as exc:
            self.midi_status.set_message(f"Invalid converted song: {exc}", "error")
            return False
        self._stop_player_if_replacing_timed_song(resolved)
        self.converted_path = resolved
        CFG.converted_song = resolved
        self.preferred_mode = "timed"
        self.current_timed_seconds = 0.0
        self.pending_timed_start = 0.0
        self.timed_total_seconds = self._timed_song_total_seconds(song)
        self.playback.set_progress(0, self.timed_total_seconds)
        self._update_midi_labels()
        self.refresh_library()
        self.refresh_saved_song_combo()
        return True

    def _update_mapping_label(self) -> None:
        text = f"Mapping: {display_name(self.mapping_path, 'Default Virtual Piano')}"
        if hasattr(self, "mapping_summary_label"):
            self.mapping_summary_label.setText(text)
        if hasattr(self, "mapping_label"):
            self.mapping_label.setText(display_name(self.mapping_path, "Default Virtual Piano"))
        if hasattr(self, "mapping_preview_label"):
            try:
                mapper = NoteMapper.from_file(self.mapping_path)
                keys = list(mapper.mapping.values())
                physical_counts: dict[str, int] = {}
                for key in keys:
                    physical_counts[core.key_base(key)] = physical_counts.get(core.key_base(key), 0) + 1
                duplicate_count = sum(1 for count in physical_counts.values() if count > 1)
                note_range = f"{mapper.min_note}-{mapper.max_note}" if mapper.min_note is not None and mapper.max_note is not None else "none"
                warning = f"Physical-key overlaps: {duplicate_count}" if duplicate_count else "No duplicate physical-key overlaps"
                self.mapping_preview_label.setText(f"{len(mapper.mapping)} mapped notes | MIDI range {note_range} | {warning}")
            except Exception as exc:
                self.mapping_preview_label.setText(f"Mapping needs review: {exc}")
        if hasattr(self, "mapping_path_edit"):
            self.mapping_path_edit.setText(str(self.mapping_path))

    def _update_storage_label(self) -> None:
        core.converted_songs_dir()
        core.imported_songs_dir()
        if hasattr(self, "song_library_path_edit"):
            self.song_library_path_edit.setText(str(core.song_library_dir()))

    def _update_midi_labels(self) -> None:
        self.midi_file_label.setText(f"MIDI: {self.midi_path.name}" if self.midi_path else "No MIDI selected")
        ready = bool(self.converted_path and self.converted_path.exists())
        self.export_json_button.setEnabled(ready)
        self.playback.set_save_enabled(ready)
        if ready:
            self.playback.title_label.setText(self._timed_song_title(self.converted_path))
            source_kind = self._library_source_kind(self.converted_path)
            if source_kind == "user":
                self.playback.set_state(f"Saved song: {self.converted_path.name}")
            elif source_kind == "bundled":
                self.playback.set_state(f"Bundled example: {self.converted_path.name}")
            elif source_kind == "legacy":
                self.playback.set_state(f"Legacy app-folder song: {self.converted_path.name}")
            else:
                self.playback.set_state(f"Converted song: {self.converted_path.name}")
        elif self.midi_path:
            self.playback.set_state(f"Imported MIDI waiting for conversion: {self.midi_path.name}")
        elif self.preferred_mode == "timed":
            self.playback.title_label.setText("No song loaded")
            self.playback.set_state("No song loaded")
            self.playback.set_progress(0, 0)
        self.refresh_saved_song_combo()

    def _active_providers(self) -> list[MidiSourceProvider]:
        if hasattr(self, "provider_checks"):
            enabled = {name for name, check in self.provider_checks.items() if check.isChecked()}
            return [provider for provider in self.all_providers if provider.name in enabled]
        saved = list(getattr(CFG, "enabled_providers", []) or [])
        configured = bool(getattr(CFG, "enabled_providers_configured", False) or saved)
        enabled_cfg = set(saved if configured else [p.name for p in self.all_providers])
        return [provider for provider in self.all_providers if provider.name in enabled_cfg]

    def provider_selection_changed(self, _checked: bool = False) -> None:
        if not hasattr(self, "provider_checks"):
            return
        CFG.enabled_providers = [name for name, check in self.provider_checks.items() if check.isChecked()]
        CFG.enabled_providers_configured = True
        if not self._loading_state and self.persist_on_close:
            core.save_cfg()

    def _selected_preset(self) -> str:
        for name, button in self.preset_buttons.items():
            if button.isChecked():
                return name
        return "balanced"

    def _preset_changed(self) -> None:
        preset = self._selected_preset()
        self.default_preset_combo.setCurrentText(preset) if hasattr(self, "default_preset_combo") else None
        self.advanced_group.setVisible(preset == "custom")
        self._remember_conversion_settings(persist=True)

    def _selected_track_text(self) -> str:
        if not hasattr(self, "track_combo"):
            return ""
        data = self.track_combo.currentData()
        if data not in (None, ""):
            return str(data).strip()
        text = self.track_combo.currentText().strip()
        return "" if text.casefold() == "auto" else text

    def _refresh_track_picker(self) -> None:
        if not hasattr(self, "track_combo"):
            return
        remembered = self._selected_track_text() or str(getattr(CFG, "conversion_track", "") or "")
        self.track_combo.blockSignals(True)
        self.track_combo.clear()
        self.track_combo.addItem("Auto", "")
        if self.midi_path and self.midi_path.exists():
            try:
                for track in describe_midi_tracks(self.midi_path):
                    index = str(track["index"])
                    marker = "piano" if track.get("is_piano") else "track"
                    label = f"{index}: {track['name']} ({track['note_count']} notes, {marker})"
                    self.track_combo.addItem(label, index)
            except Exception as exc:
                self.midi_status.set_message(f"Could not inspect MIDI tracks: {exc}", "error")
        if remembered:
            idx = self.track_combo.findData(remembered)
            if idx >= 0:
                self.track_combo.setCurrentIndex(idx)
            else:
                self.track_combo.addItem(remembered, remembered)
                self.track_combo.setCurrentIndex(self.track_combo.count() - 1)
        else:
            self.track_combo.setCurrentIndex(0)
        self.track_combo.blockSignals(False)

    def _remember_conversion_settings(self, persist: bool = False) -> None:
        if not hasattr(self, "transpose_spin"):
            return
        CFG.conversion_preset = self._selected_preset()
        CFG.conversion_transpose = self.transpose_spin.value()
        CFG.conversion_min_duration = self.min_duration_spin.value()
        CFG.conversion_chord_merge = self.merge_spin.value()
        CFG.conversion_max_keys = self.max_keys_spin.value()
        CFG.conversion_range_handling = self.range_combo.currentText()
        CFG.conversion_arrangement = self.arrangement_combo.currentText()
        CFG.conversion_instrument_filter = self.instrument_combo.currentText()
        CFG.conversion_max_duration = self.max_duration_spin.value()
        CFG.conversion_hold_scale = self.hold_scale_spin.value()
        CFG.conversion_ignore_drums = self.ignore_drums_check.isChecked()
        CFG.conversion_track = self._selected_track_text()
        if hasattr(self, "default_preset_combo"):
            self.default_preset_combo.setCurrentText(CFG.conversion_preset)
        if persist and not self._loading_state and self.persist_on_close:
            core.save_cfg()

    def _conversion_options(self) -> ConversionOptions | None:
        preset = self._selected_preset()
        self._remember_conversion_settings(persist=True)
        try:
            if preset == "balanced":
                return ConversionOptions(
                    arrangement="auto",
                    instrument_filter="auto",
                    max_simultaneous_keys=int(getattr(CFG, "default_max_keys", 6)),
                    max_note_duration=float(getattr(CFG, "default_max_duration", 0.35)),
                    hold_scale=float(getattr(CFG, "default_hold_scale", 0.55)),
                    ignore_percussion=bool(getattr(CFG, "default_ignore_drums", True)),
                )
            if preset == "melody":
                return ConversionOptions(arrangement="melody", instrument_filter="auto", max_simultaneous_keys=3)
            if preset == "full":
                return ConversionOptions(arrangement="full", instrument_filter="all", max_simultaneous_keys=10)
            track_text = self._selected_track_text()
            if track_text:
                try:
                    selected_track = int(track_text)
                except ValueError:
                    self.midi_status.set_message("Track must be a zero-based number, or blank for automatic track selection.", "error")
                    return None
                if selected_track < 0:
                    self.midi_status.set_message("Track must be zero or higher.", "error")
                    return None
            else:
                selected_track = None
            return ConversionOptions(
                transpose=self.transpose_spin.value(),
                min_note_duration=self.min_duration_spin.value(),
                max_note_duration=self.max_duration_spin.value(),
                hold_scale=self.hold_scale_spin.value(),
                chord_merge_threshold=self.merge_spin.value(),
                max_simultaneous_keys=self.max_keys_spin.value(),
                ignore_percussion=self.ignore_drums_check.isChecked(),
                range_handling=self.range_combo.currentText(),
                selected_track=selected_track,
                arrangement=self.arrangement_combo.currentText(),
                instrument_filter=self.instrument_combo.currentText(),
            )
        except Exception as exc:
            self.midi_status.set_message(f"Conversion option error: {exc}", "error")
            return None

    # MIDI actions -----------------------------------------------------------
    def convert_midi(self) -> None:
        if not self.midi_path:
            self.midi_status.set_message("Search Internet and import a MIDI first.", "error")
            return
        if self.convert_running:
            self.midi_status.set_message("Conversion is already running.", "info")
            return
        mapping_error = self._mapping_validation_error(self.mapping_path)
        if mapping_error:
            self.mapping_path = self._default_mapping_path()
            CFG.mapping_path = self.mapping_path
            self._update_mapping_label()
        options = self._conversion_options()
        if options is None:
            return
        self.convert_request_id += 1
        request_id = self.convert_request_id
        task = ConversionTask(
            midi_path=self.midi_path,
            mapping_path=self.mapping_path,
            output_dir=core.converted_songs_dir(),
            options=options,
            title=self.midi_path.stem,
            request_id=request_id,
        )
        self.convert_running = True
        self.convert_button.setEnabled(False)
        self.convert_button.setText("Converting...")
        self.playback.set_save_enabled(False)
        self.midi_status.set_message(f"Converting {self.midi_path.name} in the background...", "info")
        threading.Thread(target=self._convert_worker, args=(task,), daemon=True).start()

    def _convert_worker(self, task: ConversionTask) -> None:
        try:
            out, summary, _song = convert_midi_to_timed_song(
                task.midi_path,
                task.mapping_path,
                task.output_dir,
                options=task.options,
                title=task.title,
            )
        except Exception as exc:
            self.convert_bridge.finished.emit(task.request_id, None, None, None, str(exc))
            return
        self.convert_bridge.finished.emit(task.request_id, out, summary, _song, "")

    def convert_finished(self, request_id: int, out: Path | None, summary: object, _song: object, error: str) -> None:
        if request_id != self.convert_request_id:
            return
        self.convert_running = False
        self.convert_button.setEnabled(True)
        self.convert_button.setText("Convert")
        if error or out is None or summary is None:
            self.midi_status.set_message(f"Conversion failed: {error}", "error")
            self._update_midi_labels()
            return
        self._stop_player_if_replacing_timed_song(out)
        self.converted_path = out
        CFG.converted_song = out
        self.preferred_mode = "timed"
        data = summary_as_dict(summary)
        self.current_timed_seconds = 0.0
        self.pending_timed_start = 0.0
        self.timed_total_seconds = float(data["song_length_seconds"])
        self.playback.set_progress(0, self.timed_total_seconds)
        self.convert_summary.setText(
            "{converted_notes}/{total_notes} notes, {events} events, {skipped_notes} skipped, "
            "{tempo_changes} tempo changes, tracks {selected_tracks}, {song_length_seconds:.2f}s.".format(**data)
        )
        self.midi_status.set_message(f"Converted and saved: {out.name}", "success")
        self._update_midi_labels()
        self.refresh_library()
        core.save_cfg()

    def _ensure_saved_song_metadata(self, song: dict, title: str, source_path: Path | None = None) -> None:
        events = song.get("events", [])
        note_count = sum(len(event.get("midi_notes", [])) for event in events if isinstance(event, dict))
        song["title"] = title
        song["saved_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        song.setdefault("source_file", str(source_path) if source_path else "")
        song.setdefault("conversion_options", {})
        song.setdefault("conversion_summary", {
            "events": len(events) if isinstance(events, list) else 0,
            "converted_notes": note_count,
            "song_length_seconds": self._timed_song_total_seconds(song),
        })

    def save_converted_song(self) -> None:
        if not self.converted_path or not self.converted_path.exists():
            self.midi_status.set_message("Convert or open a timed song first.", "error")
            return
        try:
            song = load_timed_song(self.converted_path)
        except Exception as exc:
            self.midi_status.set_message(f"Could not save song: {exc}", "error")
            return
        default_name = str(song.get("title") or display_name(self.converted_path)).strip()
        name, ok = QInputDialog.getText(self, "Save Song", "Song name", text=default_name)
        if not ok or not name.strip():
            return
        safe_name = "".join(ch for ch in name.strip() if ch not in '<>:"/\\|?*').strip() or "song"
        out_dir = core.converted_songs_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = unique_path(out_dir / f"{safe_name}.json")
        self._ensure_saved_song_metadata(song, name.strip(), self.converted_path)
        save_timed_song(song, out_path)
        self._stop_player_if_replacing_timed_song(out_path)
        self.converted_path = out_path
        CFG.converted_song = out_path
        self.pending_timed_start = 0.0
        self.current_timed_seconds = 0.0
        self.timed_total_seconds = self._timed_song_total_seconds(song)
        self._update_midi_labels()
        self.refresh_library()
        core.save_cfg()
        self.midi_status.set_message(f"Saved song: {out_path.name}", "success")

    def export_converted_json(self) -> None:
        self.save_converted_song()

    # Search actions ---------------------------------------------------------
    def search_online(self) -> None:
        query = self.search_edit.text().strip()
        if not query:
            self.search_status.set_message("Enter a song name to search.", "error")
            return
        if self.search_running:
            self.search_status.set_message("Search is already running.", "info")
            return
        providers = self._active_providers()
        if not providers:
            self.search_status.set_message("No MIDI providers are enabled.", "error")
            return
        self.search_request_id += 1
        request_id = self.search_request_id
        self.search_running = True
        self.search_cancel_requested = False
        self.failed_download_result = None
        self.failed_download_action_url = None
        self.failed_download_action_label = None
        CFG.last_search_query = query
        if not self._loading_state and self.persist_on_close:
            core.save_cfg()
        self.search_button.setEnabled(False)
        self.search_button.setText("Searching...")
        self.cancel_search_button.setEnabled(True)
        self.search_status.set_message(f"Searching {len(providers)} provider(s) in the background...", "info")
        self.search_results.clear()
        self.search_table.setRowCount(0)
        self.provider_errors.setPlainText("")
        self.provider_errors.setVisible(False)
        self.provider_issues_button.setEnabled(False)
        self.provider_issues_button.setChecked(False)
        self.copy_provider_errors_button.setEnabled(False)
        self.search_details.setText("Search is running.")
        thread = threading.Thread(
            target=self._search_worker,
            args=(request_id, query, providers),
            daemon=True,
        )
        thread.start()

    def cancel_search(self) -> None:
        if not self.search_running:
            return
        self.search_cancel_requested = True
        self.search_request_id += 1
        self.search_running = False
        self.search_button.setEnabled(True)
        self.search_button.setText("Search")
        self.cancel_search_button.setEnabled(False)
        self.search_status.set_message("Search cancelled.", "info")

    def _search_worker(self, request_id: int, query: str, providers: list[MidiSourceProvider]) -> None:
        started = time.monotonic()
        buckets: list[list[tuple[MidiSearchResult, MidiSourceProvider]]] = [[] for _ in providers]
        error_buckets: list[str | None] = [None for _ in providers]

        def run_provider(index: int, provider: MidiSourceProvider):
            try:
                limit_results = getattr(provider, "_limit_results", lambda results: results[:MAX_PROVIDER_RESULTS])
                results = limit_results(provider.search(query))
                return index, [(result, provider) for result in results], None
            except Exception as exc:
                return index, [], f"{provider.name}: {exc}"

        max_workers = max(1, min(len(providers), 12))
        with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="midi-search") as executor:
            futures = [executor.submit(run_provider, index, provider) for index, provider in enumerate(providers)]
            for future in as_completed(futures):
                index, results, error = future.result()
                buckets[index] = results
                if error:
                    error_buckets[index] = error

        ordered_results = [item for bucket in buckets for item in bucket]
        errors = [error for error in error_buckets if error]
        self.search_bridge.finished.emit(request_id, ordered_results, errors, time.monotonic() - started)

    def search_finished(
        self,
        request_id: int,
        results: list[tuple[MidiSearchResult, MidiSourceProvider]],
        errors: list[str],
        elapsed_seconds: float,
    ) -> None:
        if request_id != self.search_request_id or self.search_cancel_requested:
            return
        self.search_running = False
        self.search_button.setEnabled(True)
        self.search_button.setText("Search")
        self.cancel_search_button.setEnabled(False)
        self.search_results = results
        self.provider_errors.setPlainText("\n".join(errors))
        self.provider_errors.setVisible(False)
        self.provider_issues_button.setEnabled(bool(errors))
        self.provider_issues_button.setChecked(False)
        self.provider_issues_button.setText(f"Provider issues ({len(errors)})" if errors else "Provider issues")
        self.copy_provider_errors_button.setEnabled(bool(errors))
        self.populate_search_results()
        self.search_status.set_message(
            f"Found {len(self.search_results)} result(s) in {elapsed_seconds:.1f}s.",
            "success" if self.search_results else "info",
        )

    def populate_search_results(self) -> None:
        if not hasattr(self, "search_table"):
            return
        mode_filter = self.import_filter.currentText() if hasattr(self, "import_filter") else "All"
        license_filter = self.license_filter.currentText() if hasattr(self, "license_filter") else "All"
        rows: list[tuple[MidiSearchResult, MidiSourceProvider]] = []
        for result, provider in self.search_results:
            if mode_filter == "Direct Import" and result.import_mode != "direct_download":
                continue
            if mode_filter == "Manual" and result.import_mode == "direct_download":
                continue
            if license_filter != "All" and result.license_confidence.replace("_", " ").lower() != license_filter.lower():
                continue
            rows.append((result, provider))
        rows = self._sorted_search_rows(rows)
        self.visible_search_rows = rows
        header = self.search_table.horizontalHeader()
        if self.search_sort_column is not None:
            header.setSortIndicatorShown(True)
            header.setSortIndicator(self.search_sort_column, self.search_sort_order)
        else:
            header.setSortIndicatorShown(False)
        self.search_table.setRowCount(len(rows))
        for row, (result, provider) in enumerate(rows):
            action = "Import" if result.import_mode == "direct_download" else "Open"
            values = {
                "title": result.title,
                "provider": result.source,
                "license": result.license_confidence.replace("_", " "),
                "mode": result.import_mode.replace("_", " "),
                "action": action,
                "length": str(result.stats.get("length") or ""),
                "snoops": self._format_stat_number(result.stats.get("snoops")),
                "added": str(result.stats.get("added") or ""),
                "uploader": str(result.stats.get("uploader") or ""),
                "rating": str(result.stats.get("rating") or ""),
            }
            for col, (key, _label) in enumerate(SEARCH_TABLE_COLUMNS):
                item = QTableWidgetItem(values[key])
                item.setToolTip(f"{_label}: {values[key]}\nURL: {result.url}".strip())
                self.search_table.setItem(row, col, item)
            button = QPushButton(action)
            button.clicked.connect(lambda _=False, r=result, p=provider: self.import_or_open_result(r, p))
            self.search_table.setCellWidget(row, 4, button)
        self.update_search_details()

    def search_filter_changed(self) -> None:
        if not hasattr(self, "import_filter"):
            return
        CFG.search_mode_filter = self.import_filter.currentText()
        CFG.search_license_filter = self.license_filter.currentText()
        if not self._loading_state and self.persist_on_close:
            core.save_cfg()
        self.populate_search_results()

    @staticmethod
    def _format_stat_number(value: object) -> str:
        return f"{int(value):,}" if isinstance(value, int) else ""

    @staticmethod
    def _date_sort_value(value: object) -> int | None:
        if not value:
            return None
        for fmt in ("%d-%b-%Y", "%d-%B-%Y"):
            try:
                return datetime.strptime(str(value), fmt).toordinal()
            except ValueError:
                continue
        return None

    def _search_sort_value(self, result: MidiSearchResult, provider: MidiSourceProvider, key: str) -> tuple[bool, object]:
        action = "Import" if result.import_mode == "direct_download" else "Open"
        stats = result.stats or {}
        values: dict[str, object | None] = {
            "title": result.title.casefold(),
            "provider": provider.name.casefold(),
            "license": result.license_confidence.replace("_", " ").casefold(),
            "mode": result.import_mode.replace("_", " ").casefold(),
            "action": action.casefold(),
            "length": stats.get("length_seconds"),
            "snoops": stats.get("snoops"),
            "added": self._date_sort_value(stats.get("added")),
            "uploader": str(stats.get("uploader") or "").casefold() or None,
            "rating": str(stats.get("rating") or "").casefold() or None,
        }
        value = values.get(key)
        return value is None or value == "", value or 0

    def _sorted_search_rows(self, rows: list[tuple[MidiSearchResult, MidiSourceProvider]]) -> list[tuple[MidiSearchResult, MidiSourceProvider]]:
        if self.search_sort_column is None:
            return rows
        key = SEARCH_TABLE_COLUMNS[self.search_sort_column][0]
        known: list[tuple[MidiSearchResult, MidiSourceProvider]] = []
        missing: list[tuple[MidiSearchResult, MidiSourceProvider]] = []
        for row in rows:
            is_missing, _value = self._search_sort_value(*row, key)
            (missing if is_missing else known).append(row)
        reverse = self.search_sort_order == Qt.DescendingOrder
        known.sort(key=lambda row: self._search_sort_value(*row, key)[1], reverse=reverse)
        return known + missing

    def sort_search_table_by_column(self, column: int) -> None:
        if column < 0 or column >= len(SEARCH_TABLE_COLUMNS):
            return
        if column == self.search_sort_column:
            self.search_sort_order = Qt.DescendingOrder if self.search_sort_order == Qt.AscendingOrder else Qt.AscendingOrder
        else:
            self.search_sort_column = column
            self.search_sort_order = Qt.AscendingOrder
        CFG.search_sort_column = column
        CFG.search_sort_desc = self.search_sort_order == Qt.DescendingOrder
        if not self._loading_state and self.persist_on_close:
            core.save_cfg()
        self.populate_search_results()

    def update_search_details(self) -> None:
        if not hasattr(self, "search_details"):
            return
        row = self.search_table.currentRow() if hasattr(self, "search_table") else -1
        rows = getattr(self, "visible_search_rows", [])
        if row < 0 or row >= len(rows):
            self.search_details.setText("Select a search result.")
            return
        result, provider = rows[row]
        stats = result.stats or {}
        stat_parts = []
        for key in ("length", "snoops", "added", "uploader", "rating"):
            if stats.get(key) not in (None, ""):
                stat_parts.append(f"{key.title()}: {stats[key]}")
        stats_text = "\n".join(stat_parts) if stat_parts else "No provider stats."
        self.search_details.setText(
            f"{result.title}\n"
            f"Provider: {provider.name}\n"
            f"License: {result.license_confidence.replace('_', ' ')}\n"
            f"Mode: {result.import_mode.replace('_', ' ')}\n"
            f"URL: {result.url}\n"
            f"{stats_text}"
        )

    def copy_provider_errors(self) -> None:
        text = self.provider_errors.toPlainText() if hasattr(self, "provider_errors") else ""
        if text:
            QApplication.clipboard().setText(text)
            self.search_status.set_message("Provider issue details copied.", "success")

    def import_or_open_result(self, result: MidiSearchResult, provider: MidiSourceProvider) -> None:
        if result.import_mode != "direct_download":
            webbrowser.open(result.url)
            self.search_status.set_message("Opened provider page for manual download/import.", "info")
            return
        try:
            require_https_url(result.url)
            require_provider_host(result.url, getattr(provider, "base_url", None))
        except SecurityLimitError as exc:
            self.search_status.set_message(f"Direct import blocked: {exc}", "error")
            return
        if self.download_running:
            self.search_status.set_message("Another import is already running.", "info")
            return
        self.download_request_id += 1
        request_id = self.download_request_id
        self.download_running = True
        self.failed_download_result = None
        self.failed_download_action_url = None
        self.failed_download_action_label = None
        self.search_table.setEnabled(False)
        self.search_status.set_message(f"Importing {result.title} in the background...", "info")
        threading.Thread(target=self._download_worker, args=(request_id, result, provider), daemon=True).start()

    def _download_worker(self, request_id: int, result: MidiSearchResult, provider: MidiSourceProvider) -> None:
        try:
            downloaded = provider.download(result, core.imported_songs_dir())
        except Exception as exc:
            self.download_bridge.finished.emit(request_id, None, result, provider, exc)
            return
        self.download_bridge.finished.emit(request_id, downloaded, result, provider, None)

    def download_finished(
        self,
        request_id: int,
        downloaded: Path | None,
        result: MidiSearchResult,
        provider: MidiSourceProvider,
        error: object,
    ) -> None:
        if request_id != self.download_request_id:
            return
        self.download_running = False
        self.search_table.setEnabled(True)
        if error or downloaded is None:
            self.failed_download_result = (result, provider)
            prefix = "Direct import unavailable" if isinstance(error, ManualDownloadRequired) else "Download failed"
            message = str(error).strip() if error else "The provider did not return a file."
            action_url = getattr(error, "action_url", None) if isinstance(error, ManualDownloadRequired) else None
            action_label = getattr(error, "action_label", None) if isinstance(error, ManualDownloadRequired) else None
            if action_url:
                try:
                    require_https_url(action_url)
                    require_provider_host(action_url, getattr(provider, "base_url", None))
                except (SecurityLimitError, ValueError):
                    action_url = None
                    action_label = None
            if isinstance(error, ManualDownloadRequired) and not action_url:
                try:
                    require_https_url(result.url)
                    require_provider_host(result.url, getattr(provider, "base_url", None))
                    action_url = result.url
                    action_label = action_label or "Open provider page"
                except (SecurityLimitError, ValueError):
                    action_url = None
                    action_label = None
            self.failed_download_action_url = action_url
            self.failed_download_action_label = action_label
            self.search_status.set_message(
                f"{prefix}: {message}",
                "error",
                action_label=action_label,
                action_url=action_url,
            )
            return
        self.failed_download_result = None
        self.failed_download_action_url = None
        self.failed_download_action_label = None
        self._set_imported_midi_path(downloaded)
        self.show_page("midi")
        self.midi_status.set_message(f"Imported {downloaded.name}. Choose a preset and click Convert.", "success")

    def open_failed_download_action(self, action_url: str | None = None) -> None:
        url = action_url or self.failed_download_action_url
        if not url:
            return
        webbrowser.open(url)
        action_label = self.failed_download_action_label or "Open provider page"
        self.search_status.set_message(
            "Opened the provider page in your browser. HamieNET may still require you to press its reset button or sign in; the app does not submit that form or share browser sessions.",
            "info",
            action_label=action_label,
            action_url=url,
        )

    def open_failed_download_result(self) -> None:
        """Compatibility wrapper for older callers."""
        self.open_failed_download_action()

    # Library actions --------------------------------------------------------
    def _library_song_key(self, path: str | Path) -> str:
        resolved = Path(path).resolve()
        for root in (core.USER_DATA_DIR, core.APP_DIR):
            try:
                return str(resolved.relative_to(root.resolve())).replace("\\", "/").casefold()
            except ValueError:
                continue
        return str(resolved).casefold()

    def _favorite_song_keys(self) -> set[str]:
        return {str(item).casefold() for item in getattr(CFG, "favorite_songs", [])}

    def _is_favorite_song(self, path: str | Path) -> bool:
        return self._library_song_key(path) in self._favorite_song_keys()

    def _set_favorite_song(self, path: str | Path, favorite: bool) -> None:
        key = self._library_song_key(path)
        keys = self._favorite_song_keys()
        if favorite:
            keys.add(key)
        else:
            keys.discard(key)
        CFG.favorite_songs = sorted(keys)
        core.save_cfg()

    def _move_favorite_song_key(self, old_path: Path, new_path: Path) -> None:
        was_favorite = self._is_favorite_song(old_path)
        self._set_favorite_song(old_path, False)
        if was_favorite:
            self._set_favorite_song(new_path, True)

    def _rename_saved_song(self, path: Path) -> Path | None:
        song_info = self.library_songs_by_path.get(self._path_key(path), self._library_song_for_path(path))
        name, ok = QInputDialog.getText(self, "Rename Saved Song", "Song name", text=path.stem)
        if not ok or not name.strip():
            return None
        safe_name = "".join(ch for ch in name.strip() if ch not in '<>:"/\\|?*').strip() or "song"
        if song_info.is_renameable:
            path = require_inside(path, core.converted_songs_dir(), "rename")
            requested_path = path.with_name(f"{safe_name}.json")
        else:
            requested_path = core.converted_songs_dir() / f"{safe_name}.json"
        new_path = requested_path if requested_path == path else unique_path(requested_path)
        require_inside(new_path, core.converted_songs_dir(), "create")
        if new_path == path:
            return None
        if song_info.is_renameable:
            path.rename(new_path)
        else:
            new_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                song = load_timed_song(path)
                save_timed_song(song, new_path)
            except Exception:
                shutil.copy2(path, new_path)
        try:
            song = load_timed_song(new_path)
            self._ensure_saved_song_metadata(song, name.strip(), path)
            save_timed_song(song, new_path)
        except Exception:  # nosec B110
            pass
        self._move_favorite_song_key(path, new_path)
        if self.converted_path and self.converted_path.resolve() == path.resolve():
            self.converted_path = new_path
            CFG.converted_song = new_path
        self.refresh_library()
        self._update_midi_labels()
        self.refresh_saved_song_combo()
        return new_path

    def _delete_saved_song(self, path: Path) -> bool:
        song_info = self.library_songs_by_path.get(self._path_key(path), self._library_song_for_path(path))
        if not song_info.is_deletable:
            self.midi_status.set_message("Bundled/example songs cannot be deleted. Copy it to your library first.", "info")
            return False
        path = require_inside(path, core.converted_songs_dir(), "delete")
        answer = QMessageBox.question(self, "Delete Saved Song", f"Delete {path.name} from saved songs?")  # nosec
        if answer != QMessageBox.Yes:
            return False
        path.unlink()
        self._set_favorite_song(path, False)
        if self.converted_path and self.converted_path.resolve() == path.resolve():
            self.converted_path = None
            CFG.converted_song = None
        self.refresh_library()
        self._update_midi_labels()
        self.refresh_saved_song_combo()
        return True

    def _copy_song_to_user_library(self, path: Path) -> Path | None:
        if not path.exists():
            return None
        out_dir = core.converted_songs_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = unique_path(out_dir / path.name)
        require_inside(out_path, out_dir, "copy")
        try:
            song = load_timed_song(path)
            self._ensure_saved_song_metadata(song, str(song.get("title") or display_name(path)), path)
            save_timed_song(song, out_path)
        except Exception:
            shutil.copy2(path, out_path)
        if self._is_favorite_song(path):
            self._set_favorite_song(out_path, True)
        if self.converted_path and self.converted_path.resolve() == path.resolve():
            self.converted_path = out_path
            CFG.converted_song = out_path
            self._update_midi_labels()
        self.refresh_saved_song_combo()
        return out_path

    def _library_row_data(self, path_or_song: Path | LibrarySong) -> dict[str, object]:
        song_info = path_or_song if isinstance(path_or_song, LibrarySong) else self._library_song_for_path(path_or_song)
        path = song_info.path
        favorite = self._is_favorite_song(path)
        source_labels = {
            "user": "My Library",
            "bundled": "Bundled",
            "legacy": "Legacy",
            "external": "External",
        }
        source = source_labels.get(song_info.source_kind, song_info.source_kind.title())
        total = song_info.total_seconds
        modified_ts = song_info.modified_ts
        modified = datetime.fromtimestamp(modified_ts).strftime("%Y-%m-%d %H:%M") if modified_ts else ""
        return {
            "path": path,
            "favorite": favorite,
            "title": song_info.title,
            "length_seconds": total,
            "length": format_seconds(total),
            "events": song_info.event_count,
            "notes": song_info.note_count,
            "source": source,
            "modified": modified,
            "modified_ts": modified_ts,
            "file": path.name,
            "valid": song_info.valid,
            "source_kind": song_info.source_kind,
            "deletable": song_info.is_deletable,
            "renameable": song_info.is_renameable,
            "copyable": song_info.is_copyable,
            "error": song_info.error,
        }

    def _sorted_library_rows(self, rows: list[dict[str, object]]) -> list[dict[str, object]]:
        sort_key = self.library_sort_combo.currentData() if hasattr(self, "library_sort_combo") else getattr(CFG, "library_sort", "favorite_title")
        if sort_key == "title":
            return sorted(rows, key=lambda row: str(row["title"]).casefold())
        if sort_key == "modified_desc":
            return sorted(rows, key=lambda row: float(row["modified_ts"]), reverse=True)
        if sort_key == "length_desc":
            return sorted(rows, key=lambda row: float(row["length_seconds"]), reverse=True)
        if sort_key == "events_desc":
            return sorted(rows, key=lambda row: int(row["events"]), reverse=True)
        if sort_key == "source":
            return sorted(rows, key=lambda row: (str(row["source"]).casefold(), str(row["title"]).casefold()))
        return sorted(rows, key=lambda row: (not bool(row["favorite"]), str(row["title"]).casefold(), str(row["file"]).casefold()))

    def _update_legacy_library_banner(self) -> None:
        if not hasattr(self, "legacy_library_banner"):
            return
        legacy = self._legacy_library_paths()
        fingerprint = self._legacy_library_fingerprint(legacy)
        dismissed = bool(getattr(CFG, "dismissed_legacy_library_notice", False))
        visible = bool(legacy) and (not dismissed or fingerprint != getattr(CFG, "dismissed_legacy_library_fingerprint", ""))
        self.legacy_library_banner.setVisible(visible)
        if visible:
            self.legacy_library_message.setText(f"{len(legacy)} bundled or old app-folder song(s) are available outside your save folder.")

    def _schedule_library_filter(self, _text: str = "") -> None:
        self.library_filter_timer.start()

    def _render_library_rows(self) -> None:
        if not hasattr(self, "library_table"):
            return
        self._update_legacy_library_banner()
        query = self.library_filter.text().strip().casefold() if hasattr(self, "library_filter") else ""
        favorites_only = self.library_favorites_only_check.isChecked() if hasattr(self, "library_favorites_only_check") else False
        selected = self.current_library_path()
        rows: list[dict[str, object]] = []
        for row in self.library_cached_rows:
            if favorites_only and not row["favorite"]:
                continue
            if query and query not in f"{row['title']} {row['file']} {row['source']}".casefold():
                continue
            rows.append(row)
        rows = self._sorted_library_rows(rows)
        self.visible_library_rows = rows
        self.library_table.setRowCount(len(rows))
        for table_row, row in enumerate(rows):
            values = {
                "favorite": "⭐" if row["favorite"] else "",
                "title": str(row["title"]),
                "length": str(row["length"]),
                "events": str(row["events"]),
                "notes": str(row["notes"]),
                "source": str(row["source"]),
                "modified": str(row["modified"]),
                "file": str(row["file"]),
            }
            for col, (key, _label) in enumerate(LIBRARY_TABLE_COLUMNS):
                item = QTableWidgetItem(values[key])
                item.setData(Qt.UserRole, str(row["path"]))
                item.setToolTip(f"{_label}: {values[key]}\nPath: {row['path']}".strip())
                self.library_table.setItem(table_row, col, item)
            if selected and Path(row["path"]).resolve() == selected.resolve():
                self.library_table.selectRow(table_row)
        if rows and self.library_table.currentRow() < 0:
            self.library_table.selectRow(0)
        self.library_selection_changed()
        self.refresh_saved_song_combo()

    def refresh_library(self) -> None:
        if not hasattr(self, "library_table"):
            return
        core.converted_songs_dir().mkdir(parents=True, exist_ok=True)
        songs = self._library_songs()
        self.library_cached_songs = songs
        self.library_cached_rows = [self._library_row_data(song) for song in songs]
        self.library_songs_by_path = {self._path_key(song.path): song for song in songs}
        self.library_cache_ready = True
        self._render_library_rows()

    def refresh_library_async(self) -> None:
        if self.library_scan_running:
            return
        self.library_scan_request_id += 1
        request_id = self.library_scan_request_id
        self.library_scan_running = True
        self.library_details.setText("Scanning library...") if hasattr(self, "library_details") else None
        thread = threading.Thread(target=self._library_scan_worker, args=(request_id,), daemon=True)
        thread.start()

    def _library_scan_worker(self, request_id: int) -> None:
        try:
            songs = self._library_songs()
            rows = [self._library_row_data(song) for song in songs]
            result = LibraryScanResult(songs=songs, rows=rows, legacy_paths=self._legacy_library_paths())
        except Exception as exc:
            result = LibraryScanResult(songs=[], rows=[], legacy_paths=[], error=str(exc))
        self.library_bridge.finished.emit(request_id, result)

    def library_scan_finished(self, request_id: int, result: LibraryScanResult) -> None:
        if request_id != self.library_scan_request_id:
            return
        self.library_scan_running = False
        if result.error:
            self.library_details.setText(f"Library scan failed: {result.error}") if hasattr(self, "library_details") else None
            return
        self.library_cached_songs = result.songs
        self.library_cached_rows = result.rows
        self.library_songs_by_path = {self._path_key(song.path): song for song in result.songs}
        self.library_cache_ready = True
        self._render_library_rows()

    def current_library_path(self) -> Path | None:
        if not hasattr(self, "library_table"):
            return None
        row = self.library_table.currentRow()
        if row < 0:
            return None
        item = self.library_table.item(row, 0)
        return Path(item.data(Qt.UserRole)) if item else None

    def library_selection_changed(self) -> None:
        if not hasattr(self, "library_details"):
            return
        path = self.current_library_path()
        for button in (
            self.library_play_button,
            self.library_favorite_button,
            self.library_rename_button,
            self.library_copy_button,
            self.library_open_button,
            self.library_delete_button,
        ):
            button.setEnabled(bool(path))
        if not path:
            self.library_details.setText("Select a converted song.")
            self.library_favorite_button.setText("Star")
            self.library_copy_button.setVisible(False)
            return
        song_info = self.library_songs_by_path.get(self._path_key(path), self._library_song_for_path(path))
        is_favorite = self._is_favorite_song(path)
        is_user = song_info.source_kind == "user"
        self.library_favorite_button.setText("Unstar" if is_favorite else "Star")
        self.library_copy_button.setVisible(song_info.is_copyable)
        self.library_delete_button.setEnabled(song_info.is_deletable)
        self.library_rename_button.setText("Rename" if song_info.is_renameable else "Copy + Rename")
        try:
            song = load_timed_song(path)
            events = song.get("events", [])
            total = self._timed_song_total_seconds(song)
            note_count = sum(len(event.get("midi_notes", [])) for event in events)
            self.library_details.setText(
                f"{self._timed_song_title(path)}\n\n"
                f"Favorite: {'yes' if is_favorite else 'no'}\n"
                f"Source: {song_info.source_kind.title()}\n"
                f"File: {path.name}\n"
                f"Title: {song.get('title', display_name(path))}\n"
                f"{note_count} notes\n{len(events)} events\n{format_seconds(total)} length\n{path}"
            )
        except Exception as exc:
            self.library_details.setText(
                f"{self._timed_song_title(path)}\n\nFavorite: {'yes' if is_favorite else 'no'}\nNeeds review: {exc}\n{path}"
            )

    def play_library_selection(self) -> None:
        path = self.current_library_path()
        if path and self._set_converted_song_path(path):
            self.play_converted()

    def toggle_library_favorite(self) -> None:
        path = self.current_library_path()
        if not path:
            return
        self._set_favorite_song(path, not self._is_favorite_song(path))
        self.refresh_library()

    def rename_library_selection(self) -> None:
        path = self.current_library_path()
        if not path:
            return
        self._rename_saved_song(path)

    def open_library_folder(self) -> None:
        path = self.current_library_path()
        if path:
            self.open_folder(path.parent)

    def copy_library_selection_to_user_library(self) -> None:
        path = self.current_library_path()
        if not path:
            return
        copied = self._copy_song_to_user_library(path)
        if copied:
            self.refresh_library()
            self.midi_status.set_message(f"Copied to My Library: {copied.name}", "success")

    def delete_library_selection(self) -> None:
        path = self.current_library_path()
        if not path:
            return
        self._delete_saved_song(path)

    def library_filter_changed(self) -> None:
        CFG.library_favorites_only = self.library_favorites_only_check.isChecked()
        CFG.library_sort = str(self.library_sort_combo.currentData() or "favorite_title")
        if not self._loading_state and self.persist_on_close:
            core.save_cfg()
        self._render_library_rows()

    def copy_legacy_songs_to_library(self) -> None:
        copied = 0
        for path in self._legacy_library_paths():
            if self._copy_song_to_user_library(path):
                copied += 1
        CFG.dismissed_legacy_library_notice = True
        CFG.dismissed_legacy_library_fingerprint = self._legacy_library_fingerprint()
        core.save_cfg()
        self.refresh_library()
        self.midi_status.set_message(f"Copied {copied} song(s) to My Library.", "success")

    def dismiss_legacy_library_notice(self) -> None:
        CFG.dismissed_legacy_library_notice = True
        CFG.dismissed_legacy_library_fingerprint = self._legacy_library_fingerprint()
        core.save_cfg()
        self._update_legacy_library_banner()

    # Sheet actions ----------------------------------------------------------
    def refresh_sheets(self) -> None:
        if not hasattr(self, "sheet_combo"):
            return
        folder = app_path(CFG.folder) or core.APP_DIR / "Sheets"
        self.sheet_folder_edit.setText(str(folder))
        current = self.sheet_combo.currentText()
        self.sheet_combo.blockSignals(True)
        self.sheet_combo.clear()
        if folder.exists():
            self.sheet_combo.addItems([path.name for path in sorted(folder.glob("*.txt"))])
        self.sheet_combo.blockSignals(False)
        if current:
            self.sheet_combo.setCurrentText(current)
        elif CFG.sheet and Path(CFG.sheet).exists():
            self.sheet_combo.setCurrentText(Path(CFG.sheet).name)
        self.sheet_changed()

    def pick_sheet_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Sheet Folder", str(CFG.folder))
        if folder:
            CFG.folder = Path(folder)
            self.refresh_sheets()

    def sheet_changed(self) -> None:
        if not hasattr(self, "sheet_combo"):
            return
        name = self.sheet_combo.currentText()
        folder = app_path(CFG.folder) or core.APP_DIR / "Sheets"
        path = folder / name if name else None
        if not path or not path.exists():
            self.sheet_preview.setPlainText("")
            return
        CFG.sheet = path
        meta = core.read_sheet_meta(path)
        self.bpm_spin.setValue(int(meta.get("bpm", CFG.bpm)))
        self.subdiv_spin.setValue(float(meta.get("subdiv", CFG.subdiv)))
        self.note_edit.setPlainText(str(meta.get("note", "")))
        try:
            self.sheet_preview.setPlainText(path.read_text(encoding="utf-8")[:5000])
        except Exception as exc:
            self.sheet_preview.setPlainText(f"Could not read sheet: {exc}")

    def save_sheet_settings(self) -> bool:
        if not CFG.sheet or not Path(CFG.sheet).exists():
            self.sheet_status.set_message("Select a sheet first.", "error")
            return False
        CFG.bpm = self.bpm_spin.value()
        CFG.subdiv = self.subdiv_spin.value()
        CFG.human = self.human_slider.value() / 100
        CFG.hold = self.hold_slider.value() / 100
        core.write_sheet_meta(CFG.sheet, CFG.bpm, CFG.subdiv, self.note_edit.toPlainText().strip())
        self.sheet_status.set_message("Sheet settings saved.", "success")
        return True

    def play_sheet(self) -> None:
        if not self._require_target_for_playback():
            return
        if not self.save_sheet_settings() or not self.apply_common_settings():
            return
        self.preferred_mode = "sheet"
        self.stop_player()
        self.timed_mode = False
        self.total_tokens = self.done_tokens = 0
        self.playback.progress.setValue(0)
        self.playback.title_label.setText(display_name(CFG.sheet))
        self.playback.set_state(f"Text sheet: {Path(CFG.sheet).name}")
        self.player = core.Player(CFG.sheet, self.queue)
        self.player.start()
        self.playback.set_playing(True)

    # Settings actions -------------------------------------------------------
    def refresh_windows(self) -> None:
        if not hasattr(self, "target_combo"):
            return
        current = self.target_combo.currentText().strip() if self.target_combo.currentText() else ""
        remembered = str(CFG.target_title or "").strip()
        remembered_hwnd = int(getattr(CFG, "target_hwnd", 0) or 0)
        self.target_combo.blockSignals(True)
        self.target_combo.clear()
        self.live_windows = []
        self.target_combo.addItem("", None)
        selected_index = 0
        for handle, title in core.windows():
            class_name = ""
            try:
                class_name = core.win32gui.GetClassName(handle)
            except Exception:
                class_name = ""
            target = TargetWindow(int(handle), title, class_name)
            self.live_windows.append(target)
            self.target_combo.addItem(title, target)
            row = self.target_combo.count() - 1
            if current and title == current:
                selected_index = row
            elif not current and remembered_hwnd and int(handle) == remembered_hwnd:
                selected_index = row
            elif not current and remembered and title == remembered and selected_index == 0:
                selected_index = row
        self.target_combo.setCurrentIndex(selected_index)
        self.target_combo.blockSignals(False)

    def _selected_target_window(self) -> TargetWindow | None:
        text = self.target_combo.currentText().strip() if hasattr(self, "target_combo") else ""
        if not text:
            return None
        data = self.target_combo.currentData() if hasattr(self, "target_combo") else None
        if isinstance(data, TargetWindow) and data.title == text:
            return data
        for target in self.live_windows:
            if target.title == text:
                return target
        return None

    def _target_window_is_live(self, target: TargetWindow | None) -> bool:
        if target is None:
            return False
        try:
            return bool(core.win32gui.IsWindow(target.hwnd)) and core.win32gui.GetWindowText(target.hwnd) == target.title
        except Exception:
            return False

    def select_mapping(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select Mapping", str(self._default_mapping_path().parent), "Mapping JSON (*.json);;All files (*.*)")
        if not path:
            return
        if self._is_timed_song_json(path):
            self.midi_status.set_message("That JSON is a converted song. Open it from Library instead.", "error")
            return
        error = self._mapping_validation_error(path)
        if error:
            QMessageBox.warning(self, "Invalid mapping", error)
            return
        self.mapping_path = Path(path)
        CFG.mapping_path = self.mapping_path
        self._update_mapping_label()
        self.midi_status.set_message(f"Mapping selected: {self.mapping_path.name}", "success")

    def edit_mapping(self) -> None:
        self.open_folder(self.mapping_path.parent)

    def select_song_library_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Saved Songs Folder", str(core.song_library_dir()))
        if not folder:
            return
        CFG.song_library_folder = Path(folder)
        core.converted_songs_dir()
        core.imported_songs_dir()
        self._update_storage_label()
        self.refresh_saved_song_combo()
        self.refresh_library()
        core.save_cfg()
        self.midi_status.set_message(f"Save folder selected: {core.song_library_dir()}", "success")

    def reset_song_library_folder(self) -> None:
        CFG.song_library_folder = None
        core.converted_songs_dir()
        core.imported_songs_dir()
        self._update_storage_label()
        self.refresh_saved_song_combo()
        self.refresh_library()
        core.save_cfg()
        self.midi_status.set_message(f"Save folder reset: {core.song_library_dir()}", "success")

    def open_data_folder(self) -> None:
        core.USER_DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.open_folder(core.USER_DATA_DIR)

    def reset_window_layout(self) -> None:
        CFG.window_geometry = ""
        CFG.ui_last_page = "midi"
        self.resize(1080, 720)
        self.show_page("midi")
        core.save_cfg()
        self.midi_status.set_message("Window layout reset.", "success")

    def _configured_theme_key(self) -> str:
        theme = str(getattr(CFG, "theme", "") or "").casefold()
        if theme in THEME_OPTIONS:
            return theme
        return "dark" if getattr(CFG, "dark", False) else "light"

    def theme_changed(self, value: str) -> None:
        theme_key = self.theme_combo.currentData() if hasattr(self, "theme_combo") else None
        CFG.theme = str(theme_key or self._configured_theme_key())
        CFG.dark = CFG.theme not in ("light", "github_light")
        self._apply_theme()

    def always_on_top_changed(self, checked: bool) -> None:
        CFG.always_on_top = bool(checked)
        self._apply_window_flags()
        self.show()
        self._apply_theme()

    def save_settings(self) -> None:
        if not self.apply_common_settings():
            return
        self._store_humanizer_settings()
        CFG.always_on_top = self.always_on_top_check.isChecked()
        CFG.theme = str(self.theme_combo.currentData() or self._configured_theme_key())
        CFG.dark = CFG.theme not in ("light", "github_light")
        CFG.conversion_preset = self.default_preset_combo.currentText()
        CFG.default_max_keys = self.default_max_keys_spin.value()
        CFG.default_hold_scale = self.default_hold_spin.value()
        CFG.default_max_duration = self.default_max_duration_spin.value()
        CFG.default_ignore_drums = self.default_ignore_drums_check.isChecked()
        if hasattr(self, "song_library_path_edit") and self.song_library_path_edit.text().strip():
            current_root = Path(self.song_library_path_edit.text().strip())
            CFG.song_library_folder = None if current_root == core.default_song_library_dir() else current_root
            core.converted_songs_dir()
            core.imported_songs_dir()
            self._update_storage_label()
        CFG.enabled_providers = [name for name, check in self.provider_checks.items() if check.isChecked()]
        CFG.enabled_providers_configured = True
        CFG.last_search_query = self.search_edit.text().strip() if hasattr(self, "search_edit") else getattr(CFG, "last_search_query", "")
        CFG.search_sort_column = self.search_sort_column if self.search_sort_column is not None else -1
        CFG.search_sort_desc = self.search_sort_order == Qt.DescendingOrder
        if hasattr(self, "search_table"):
            CFG.search_column_widths = [self.search_table.columnWidth(col) for col in range(len(SEARCH_TABLE_COLUMNS))]
        CFG.library_favorites_only = self.library_favorites_only_check.isChecked()
        CFG.library_sort = str(self.library_sort_combo.currentData() or "favorite_title")
        if hasattr(self, "library_table"):
            CFG.library_column_widths = [self.library_table.columnWidth(col) for col in range(len(LIBRARY_TABLE_COLUMNS))]
        if CFG.conversion_preset in self.preset_buttons:
            self.preset_buttons[CFG.conversion_preset].setChecked(True)
            self._preset_changed()
        if self.hotkeys_enabled:
            self._register_hotkey()
            if isinstance(self.player, TimedPlayer):
                self._unregister_playback_hotkeys()
                self._register_playback_hotkeys()
        core.save_cfg()
        self.midi_status.set_message("Settings saved.", "success")

    def _require_target_for_playback(self) -> bool:
        target = self._selected_target_window()
        if self._target_window_is_live(target):
            return True
        QMessageBox.warning(self, "Target window required", "select a target window before playing")
        self.midi_status.set_message("select a target window before playing", "error")
        self.playback.set_state("select a target window before playing")
        return False

    def _register_hotkey(self) -> bool:
        if not self.hotkeys_enabled:
            return False
        try:
            input_backend.unregister_hotkey("toggle")
            input_backend.register_hotkey(CFG.toggle or "f4", int(self.winId()), self._emit_hotkey_trigger)
            self.hotkey_registered = True
            return True
        except Exception as exc:
            self.hotkey_registered = False
            message = f"Global hotkey disabled: {exc}"
            if hasattr(self, "midi_status"):
                self.midi_status.set_message(message, "error")
            if hasattr(self, "playback"):
                self.playback.set_state(message)
            return False

    def _unregister_hotkey(self) -> None:
        input_backend.unregister_hotkey()
        self.hotkey_registered = False
        self.playback_hotkeys_registered.clear()

    def _emit_hotkey_trigger(self) -> None:
        self.hotkey_bridge.triggered.emit()

    def _register_playback_hotkeys(self) -> bool:
        if not self.hotkeys_enabled or self.playback_hotkeys_registered:
            return bool(self.playback_hotkeys_registered)
        bindings = {
            "speed_up": str(getattr(CFG, "speed_up_hotkey", "up") or "up"),
            "speed_down": str(getattr(CFG, "speed_down_hotkey", "down") or "down"),
            "skip_next": str(getattr(CFG, "skip_next_hotkey", "right") or "right"),
        }
        alternate = app_path(getattr(CFG, "quick_switch_song", None))
        if alternate and alternate.exists():
            bindings["quick_switch"] = str(getattr(CFG, "quick_switch_hotkey", "f1") or "f1")
        try:
            input_backend.validate_hotkey_bindings({"toggle": CFG.toggle or "f4", **bindings})
            for action, expression in bindings.items():
                input_backend.register_named_hotkey(
                    action,
                    expression,
                    int(self.winId()),
                    lambda selected=action: self.playback_hotkey_bridge.triggered.emit(selected),
                )
                self.playback_hotkeys_registered.add(action)
            return True
        except Exception as exc:
            self._unregister_playback_hotkeys()
            self.playback.set_state(f"Playback shortcuts disabled: {exc}")
            return False

    def _unregister_playback_hotkeys(self) -> None:
        for action in tuple(self.playback_hotkeys_registered):
            input_backend.unregister_hotkey(action)
        self.playback_hotkeys_registered.clear()

    def _handle_playback_hotkey(self, action: str) -> None:
        if action == "speed_up":
            self.adjust_playback_speed(0.05)
        elif action == "speed_down":
            self.adjust_playback_speed(-0.05)
        elif action == "skip_next":
            self.skip_to_next_note()
        elif action == "quick_switch":
            self._begin_quick_switch()

    def apply_common_settings(self) -> bool:
        try:
            target = self._selected_target_window()
            CFG.target_title = target.title if target else None
            CFG.target_hwnd = target.hwnd if target else None
            CFG.target_class = target.class_name if target else ""
            CFG.auto_pause = self.auto_pause_check.isChecked()
            CFG.toggle = self.hotkey_edit.text().strip() or "f4"
            CFG.quick_switch_hotkey = self.quick_switch_hotkey_edit.text().strip() or "f1"
            CFG.speed_up_hotkey = self.speed_up_hotkey_edit.text().strip() or "up"
            CFG.speed_down_hotkey = self.speed_down_hotkey_edit.text().strip() or "down"
            CFG.skip_next_hotkey = self.skip_next_hotkey_edit.text().strip() or "right"
            CFG.human = self.human_slider.value() / 100
            CFG.hold = self.hold_slider.value() / 100
            input_backend.validate_hotkey_bindings({
                "toggle": CFG.toggle,
                "quick_switch": CFG.quick_switch_hotkey,
                "speed_up": CFG.speed_up_hotkey,
                "speed_down": CFG.speed_down_hotkey,
                "skip_next": CFG.skip_next_hotkey,
            })
        except Exception as exc:
            QMessageBox.warning(self, "Settings error", str(exc))
            return False
        return True

    # Playback ---------------------------------------------------------------
    def play_converted(self) -> None:
        if not self.converted_path or not self.converted_path.exists():
            self.midi_status.set_message("Convert or open a timed song first.", "error")
            return
        if not self._require_target_for_playback():
            return
        if not self.apply_common_settings():
            return
        self.preferred_mode = "timed"
        start_at = max(0.0, min(self.pending_timed_start, self.timed_total_seconds or self.pending_timed_start))
        self.stop_player()
        self._launch_timed_player(self.converted_path, start_at=start_at)

    def _next_humanizer_seed(self) -> int:
        if bool(getattr(CFG, "humanizer_repeat_performance", False)):
            seed = int(getattr(CFG, "humanizer_seed", 1) or 1)
            CFG.humanizer_seed = seed
            return seed
        return secrets.randbits(63)

    def _launch_timed_player(
        self,
        path: Path,
        *,
        start_at: float,
        seed: int | None = None,
        speed: float | None = None,
        profile: HumanizerProfile | None = None,
        temporary: bool = False,
    ) -> None:
        song = load_timed_song(path)
        self.timed_total_seconds = self._timed_song_total_seconds(song)
        start_at = max(0.0, min(float(start_at), self.timed_total_seconds))
        selected_speed = max(0.5, min(2.0, float(speed if speed is not None else getattr(CFG, "playback_speed", 1.0))))
        CFG.playback_speed = selected_speed
        selected_profile = profile or self._current_humanizer_profile()
        selected_seed = int(seed if seed is not None else self._next_humanizer_seed())
        self._active_humanizer_seed = selected_seed
        self.timed_mode = True
        self.total_tokens = self.done_tokens = 0
        self.current_timed_seconds = start_at
        self.pending_timed_start = start_at
        self.playback.set_progress(start_at, self.timed_total_seconds)
        self.playback.set_speed(selected_speed)
        title = self._timed_song_title(path)
        self.playback.title_label.setText(title)
        self.player = TimedPlayer(
            path,
            self.queue,
            start_at=start_at,
            speed=selected_speed,
            humanizer_profile=selected_profile,
            humanizer_seed=selected_seed,
            auto_skip_silence=bool(getattr(CFG, "auto_skip_silence", False)),
            auto_skip_threshold=float(getattr(CFG, "auto_skip_threshold", 3.0)),
        )
        self.player.start()
        self._register_playback_hotkeys()
        self.playback.set_playing(True)
        if temporary:
            self.playback.set_state("Temporary song - release the switch key to return")
        else:
            self.midi_status.set_message(f"Starting playback: {title}", "success")

    def _drain_player_queue(self) -> None:
        try:
            while True:
                self.queue.get_nowait()
        except Empty:
            pass

    def _stop_active_player(self, *, drain: bool = True) -> None:
        player = self.player
        self.player = None
        if player:
            player.stop()
            if isinstance(player, TimedPlayer) and player.is_alive() and player is not threading.current_thread():
                player.join(timeout=0.5)
        self._release_keyboard_safely()
        if drain:
            self._drain_player_queue()

    def _restart_timed_for_profile_change(self) -> None:
        if self._loading_state or self._quick_switch_active or not isinstance(self.player, TimedPlayer):
            return
        path = self.player.song_path
        position = self.player.current_position()
        speed = self.player.speed()
        seed = self._active_humanizer_seed
        self._stop_active_player()
        try:
            self._launch_timed_player(path, start_at=position, seed=seed, speed=speed)
            self.humanizer_status.set_message("Humanizer updated from the current song position.", "success")
        except Exception as exc:
            self.stop_player()
            self.humanizer_status.set_message(f"Could not apply humanizer settings: {exc}", "error")

    def set_playback_speed(self, speed: float) -> None:
        selected = max(0.5, min(2.0, round(float(speed) / 0.05) * 0.05))
        CFG.playback_speed = selected
        self.playback.set_speed(selected)
        if isinstance(self.player, TimedPlayer):
            self.player.set_speed(selected)
            self.playback.set_state(f"Playback speed: {selected:.2f}x")

    def adjust_playback_speed(self, delta: float) -> None:
        self.set_playback_speed(float(getattr(CFG, "playback_speed", 1.0)) + float(delta))

    def skip_to_next_note(self) -> None:
        if not isinstance(self.player, TimedPlayer):
            return
        target = self.player.skip_to_next_event()
        if target is None:
            self.playback.set_state("No later note in this song.")
            return
        self.current_timed_seconds = target
        self.pending_timed_start = target
        self.playback.set_progress(target, self.timed_total_seconds)
        self.playback.set_state(f"Skipped to next note at {format_seconds(target)}")

    def _begin_quick_switch(self) -> None:
        if self._quick_switch_active or not isinstance(self.player, TimedPlayer):
            return
        alternate = app_path(getattr(CFG, "quick_switch_song", None))
        if not alternate or not alternate.exists():
            return
        try:
            load_timed_song(alternate)
            if alternate.resolve() == self.player.song_path.resolve():
                self.playback.set_state("The alternate song is already playing.")
                return
        except Exception as exc:
            self.playback.set_state(f"Alternate song unavailable: {exc}")
            return
        target = self._selected_target_window()
        if not self._target_window_is_live(target):
            return

        self._quick_switch_original = {
            "path": self.player.song_path,
            "position": self.player.current_position(),
            "speed": self.player.speed(),
            "seed": self._active_humanizer_seed,
            "profile": self.player.humanizer_profile,
        }
        self._quick_switch_active = True
        self._stop_active_player()
        try:
            self._launch_timed_player(
                alternate,
                start_at=0.0,
                speed=float(self._quick_switch_original["speed"]),
                temporary=True,
            )
            self.quick_switch_release_timer.start()
        except Exception as exc:
            self._quick_switch_active = False
            original = self._quick_switch_original
            self._quick_switch_original = None
            if original:
                self._launch_timed_player(
                    Path(original["path"]),
                    start_at=float(original["position"]),
                    speed=float(original["speed"]),
                    seed=int(original["seed"]),
                    profile=original["profile"],
                )
            self.playback.set_state(f"Could not start alternate song: {exc}")

    def _check_quick_switch_release(self) -> None:
        if not self._quick_switch_active:
            self.quick_switch_release_timer.stop()
            return
        try:
            held = input_backend.is_hotkey_down(str(getattr(CFG, "quick_switch_hotkey", "f1") or "f1"))
        except Exception:
            held = False
        if not held:
            self._end_quick_switch()

    def _end_quick_switch(self) -> None:
        if not self._quick_switch_active:
            return
        self.quick_switch_release_timer.stop()
        original = self._quick_switch_original
        self._quick_switch_active = False
        self._quick_switch_original = None
        self._stop_active_player()
        if not original:
            self.stop_player()
            return
        path = Path(original["path"])
        if not path.exists():
            self.stop_player()
            self.playback.set_state("The original song is no longer available.")
            return
        try:
            self._launch_timed_player(
                path,
                start_at=float(original["position"]),
                speed=float(original["speed"]),
                seed=int(original["seed"]),
                profile=original["profile"],
            )
            self.playback.set_state("Original song resumed.")
        except Exception as exc:
            self.stop_player()
            self.playback.set_state(f"Could not resume original song: {exc}")

    def seek_playback(self, ratio: float) -> None:
        if self.current_page_key == "sheets" or (self.player and not isinstance(self.player, TimedPlayer)):
            self.midi_status.set_message("Seeking is available for converted MIDI songs, not text sheets.", "info")
            return
        if not self.converted_path or not self.converted_path.exists():
            self.midi_status.set_message("Open or convert a timed song before seeking.", "error")
            return
        if self.timed_total_seconds <= 0:
            try:
                self.timed_total_seconds = self._timed_song_total_seconds(load_timed_song(self.converted_path))
            except Exception as exc:
                self.midi_status.set_message(f"Could not seek: {exc}", "error")
                return
        target = max(0.0, min(self.timed_total_seconds, self.timed_total_seconds * ratio))
        self.pending_timed_start = target
        self.current_timed_seconds = target
        self.playback.set_progress(target, self.timed_total_seconds)
        if isinstance(self.player, TimedPlayer):
            self.player.seek(target)
            self.midi_status.set_message(f"Jumping to {format_seconds(target)}.", "info")
        else:
            self.midi_status.set_message(f"Start point set to {format_seconds(target)}.", "info")

    def toggle_playback(self) -> None:
        if self._quick_switch_active:
            self.stop_player()
            return
        if self.player:
            if self.preferred_mode == "timed" and not self._is_player_for_timed_song(self.converted_path):
                self.stop_player()
            else:
                self.player.toggle()
                self.playback.set_playing(self.player.resume_evt.is_set())
                return
        if self.current_page_key == "sheets" or self.preferred_mode == "sheet":
            self.play_sheet()
        else:
            self.play_converted()

    def stop_player(self) -> None:
        if hasattr(self, "quick_switch_release_timer"):
            self.quick_switch_release_timer.stop()
        self._quick_switch_active = False
        self._quick_switch_original = None
        self._stop_active_player()
        self._unregister_playback_hotkeys()
        self.playback.set_idle()

    def _release_keyboard_safely(self) -> None:
        try:
            core.release_all()
        except Exception as exc:
            if hasattr(self, "playback"):
                self.playback.set_state(f"Keyboard release warning: {exc}")

    def poll_player_queue(self) -> None:
        try:
            while True:
                tag, *data = self.queue.get_nowait()
                if tag == "total":
                    self.total_tokens = int(data[0])
                    self.playback.set_progress(0, self.total_tokens * CFG.sec_per_tok())
                elif tag == "progress":
                    self.done_tokens = int(data[0])
                    self.playback.set_progress(self.done_tokens * CFG.sec_per_tok(), self.total_tokens * CFG.sec_per_tok())
                elif tag == "timed_total":
                    self.total_tokens = int(data[0])
                    self.timed_total_seconds = float(data[1])
                    self.pending_timed_start = min(self.pending_timed_start, self.timed_total_seconds)
                    self.current_timed_seconds = min(self.current_timed_seconds, self.timed_total_seconds)
                    self.playback.set_progress(self.current_timed_seconds, self.timed_total_seconds)
                elif tag in ("timed_progress", "timed_clock"):
                    elapsed = float(data[-1])
                    self.current_timed_seconds = max(0.0, min(elapsed, self.timed_total_seconds or elapsed))
                    self.playback.set_progress(elapsed, self.timed_total_seconds)
                elif tag == "error":
                    self.midi_status.set_message(str(data[-1]), "error")
                    self.playback.set_state(str(data[-1]))
                elif tag == "status":
                    self.midi_status.set_message(str(data[0]), "info")
                    self.playback.set_state(str(data[0]))
                elif tag == "done":
                    completed = bool(data[0]) if data else True
                    if self._quick_switch_active:
                        self._stop_active_player(drain=False)
                        self.playback.set_idle()
                        self.playback.set_state("Temporary song finished - release the switch key to return")
                        continue
                    if self.timed_mode and completed:
                        self.current_timed_seconds = self.timed_total_seconds
                        self.pending_timed_start = 0.0
                        self.playback.set_progress(self.timed_total_seconds, self.timed_total_seconds)
                    elif self.timed_mode:
                        self.playback.set_progress(self.current_timed_seconds, self.timed_total_seconds)
                    elif self.total_tokens:
                        self.playback.set_progress(self.total_tokens * CFG.sec_per_tok(), self.total_tokens * CFG.sec_per_tok())
                    self.stop_player()
        except Empty:
            pass

    # misc -------------------------------------------------------------------
    def open_folder(self, path: Path) -> None:
        try:
            os.startfile(str(path))  # nosec
        except Exception as exc:
            QMessageBox.warning(self, "Open Folder failed", str(exc))

    def _apply_theme(self) -> None:
        theme = self._configured_theme_key()
        if theme == "system":
            theme = windows_app_theme_key() or "dark"
        self.setStyleSheet(build_theme_qss(theme))
        apply_windows_title_bar_theme(self, theme)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if hasattr(self, "title_bar") and event.type() == event.Type.WindowStateChange:
            self.title_bar.sync_window_state()

    def eventFilter(self, obj, event) -> bool:
        try:
            if not isinstance(obj, QWidget) or obj.window() is not self:
                return False
        except RuntimeError:
            return False

        event_type = event.type()
        if event_type == QEvent.Type.Wheel and hasattr(self, "pages"):
            settings_scroller = self.pages.get("settings")
            control = obj
            while control is not None and control is not settings_scroller:
                if isinstance(control, (QComboBox, QSpinBox, QDoubleSpinBox, QSlider)):
                    if settings_scroller is not None and settings_scroller.isAncestorOf(control):
                        pixel_delta = event.pixelDelta().y()
                        scroll_delta = pixel_delta if pixel_delta else int(event.angleDelta().y() / 120 * 60)
                        bar = settings_scroller.verticalScrollBar()
                        bar.setValue(bar.value() - scroll_delta)
                        event.accept()
                        return True
                    break
                control = control.parentWidget()
        if event_type == event.Type.MouseButtonPress and event.button() == Qt.LeftButton:
            edges = self._resize_edges_at(event.globalPosition().toPoint())
            if edges:
                self._manual_resize_edges = edges
                self._manual_resize_start_pos = event.globalPosition().toPoint()
                self._manual_resize_start_geometry = QRect(self.geometry())
                self.setCursor(self._resize_cursor_for_edges(edges))
                return True
        elif event_type == event.Type.MouseMove:
            pos = event.globalPosition().toPoint()
            if self._manual_resize_edges:
                self._apply_manual_resize(pos)
                return True
            edges = self._resize_edges_at(pos)
            if edges:
                self.setCursor(self._resize_cursor_for_edges(edges))
            else:
                self.unsetCursor()
        elif event_type == event.Type.MouseButtonRelease and self._manual_resize_edges:
            self._manual_resize_edges = ()
            self._manual_resize_start_pos = None
            self._manual_resize_start_geometry = None
            self.unsetCursor()
            return True
        return False

    def nativeEvent(self, event_type, message):
        if sys.platform != "win32":
            return super().nativeEvent(event_type, message)
        try:
            import ctypes
            from ctypes import wintypes

            msg = wintypes.MSG.from_address(int(message))
            if msg.message == input_backend.WM_HOTKEY:
                handled = input_backend.dispatch_hotkey(int(msg.wParam))
                return (True, 0) if handled else super().nativeEvent(event_type, message)

            if self.isMaximized():
                return super().nativeEvent(event_type, message)
            if msg.message != 0x0084:  # WM_NCHITTEST
                return super().nativeEvent(event_type, message)

            def signed_word(value: int) -> int:
                return ctypes.c_short(value & 0xFFFF).value

            x = signed_word(int(msg.lParam))
            y = signed_word(int(msg.lParam) >> 16)

            rect = wintypes.RECT()
            ctypes.windll.user32.GetWindowRect(wintypes.HWND(msg.hwnd), ctypes.byref(rect))

            scale = max(1.0, float(self.devicePixelRatioF()))
            border = max(6, int(self._resize_border_px * scale))
            left = x < rect.left + border
            right = x >= rect.right - border
            top = y < rect.top + border
            bottom = y >= rect.bottom - border

            if top and left:
                return True, 13  # HTTOPLEFT
            if top and right:
                return True, 14  # HTTOPRIGHT
            if bottom and left:
                return True, 16  # HTBOTTOMLEFT
            if bottom and right:
                return True, 17  # HTBOTTOMRIGHT
            if left:
                return True, 10  # HTLEFT
            if right:
                return True, 11  # HTRIGHT
            if top:
                return True, 12  # HTTOP
            if bottom:
                return True, 15  # HTBOTTOM
        except Exception:
            return super().nativeEvent(event_type, message)
        return super().nativeEvent(event_type, message)

    def closeEvent(self, event: QCloseEvent) -> None:
        self.stop_player()
        self._unregister_hotkey()
        self._release_keyboard_safely()
        QApplication.instance().removeEventFilter(self)
        if not self.persist_on_close:
            super().closeEvent(event)
            return
        geo = self.geometry()
        CFG.window_geometry = f"{geo.x()},{geo.y()},{geo.width()},{geo.height()}"
        CFG.ui_last_page = self.current_page_key
        self._remember_conversion_settings(persist=False)
        CFG.mapping_path = self.mapping_path
        self.save_settings()
        core.save_cfg()
        super().closeEvent(event)


THEME_PALETTES = {
    "dark": {
        "bg": "#15171b", "text": "#edf0f5", "sidebar": "#101217", "card": "#1d2027",
        "panel": "#12151a", "border": "#343945", "muted": "#a8adb7", "button": "#262b34",
        "button_hover": "#303743", "accent": "#2f80ed", "accent_text": "#ffffff",
        "success": "#163323", "success_border": "#236b45", "error": "#3b1e22", "error_border": "#8b3442",
    },
    "light": {
        "bg": "#f6f8fb", "text": "#15171b", "sidebar": "#ffffff", "card": "#ffffff",
        "panel": "#ffffff", "border": "#ccd3df", "muted": "#586174", "button": "#f0f3f8",
        "button_hover": "#e5eaf2", "accent": "#2f80ed", "accent_text": "#ffffff",
        "success": "#e8f7ee", "success_border": "#6bc38a", "error": "#fdecef", "error_border": "#d65f72",
    },
    "github_dark": {
        "bg": "#0d1117", "text": "#e6edf3", "sidebar": "#010409", "card": "#161b22",
        "panel": "#0d1117", "border": "#30363d", "muted": "#8b949e", "button": "#21262d",
        "button_hover": "#30363d", "accent": "#238636", "accent_text": "#ffffff",
        "success": "#132d20", "success_border": "#238636", "error": "#3d1519", "error_border": "#da3633",
    },
    "github_light": {
        "bg": "#ffffff", "text": "#24292f", "sidebar": "#f6f8fa", "card": "#ffffff",
        "panel": "#f6f8fa", "border": "#d0d7de", "muted": "#57606a", "button": "#f6f8fa",
        "button_hover": "#eef1f4", "accent": "#0969da", "accent_text": "#ffffff",
        "success": "#dafbe1", "success_border": "#2da44e", "error": "#ffebe9", "error_border": "#cf222e",
    },
    "vscode_dark": {
        "bg": "#1e1e1e", "text": "#d4d4d4", "sidebar": "#181818", "card": "#252526",
        "panel": "#1b1b1b", "border": "#3c3c3c", "muted": "#9cdcfe", "button": "#2d2d30",
        "button_hover": "#3e3e42", "accent": "#007acc", "accent_text": "#ffffff",
        "success": "#123524", "success_border": "#2ea043", "error": "#442326", "error_border": "#f14c4c",
    },
    "kiro": {
        "bg": "#19161d", "text": "#ffffff", "sidebar": "#28242e", "card": "#211d25",
        "panel": "#28242e", "border": "#403848", "muted": "#938f9b", "button": "#7138cc",
        "button_hover": "#8e47ff", "accent": "#b080ff", "accent_text": "#19161d",
        "success": "#1f3a2b", "success_border": "#80ffb5", "error": "#3b2028", "error_border": "#ff8080",
        "titlebar": "#19161d", "titlebar_text": "#ffffff", "titlebar_border": "#403848",
    },
    "dracula": {
        "bg": "#282a36", "text": "#f8f8f2", "sidebar": "#21222c", "card": "#2f3140",
        "panel": "#1e1f29", "border": "#44475a", "muted": "#bd93f9", "button": "#343746",
        "button_hover": "#44475a", "accent": "#bd93f9", "accent_text": "#191a21",
        "success": "#253d34", "success_border": "#50fa7b", "error": "#4b2734", "error_border": "#ff5555",
    },
    "one_dark": {
        "bg": "#282c34", "text": "#abb2bf", "sidebar": "#21252b", "card": "#2c313c",
        "panel": "#1f2329", "border": "#3e4451", "muted": "#7f848e", "button": "#333842",
        "button_hover": "#3e4451", "accent": "#61afef", "accent_text": "#111318",
        "success": "#233726", "success_border": "#98c379", "error": "#44272a", "error_border": "#e06c75",
    },
    "monokai": {
        "bg": "#2d2a2e", "text": "#fcfcfa", "sidebar": "#221f22", "card": "#343136",
        "panel": "#1f1d20", "border": "#5b565f", "muted": "#939293", "button": "#403d43",
        "button_hover": "#4b4850", "accent": "#ffd866", "accent_text": "#221f22",
        "success": "#263a2e", "success_border": "#a9dc76", "error": "#472b36", "error_border": "#ff6188",
    },
    "nord": {
        "bg": "#2e3440", "text": "#eceff4", "sidebar": "#242933", "card": "#3b4252",
        "panel": "#2b303b", "border": "#4c566a", "muted": "#d8dee9", "button": "#434c5e",
        "button_hover": "#4c566a", "accent": "#88c0d0", "accent_text": "#1f242d",
        "success": "#2d3f3a", "success_border": "#a3be8c", "error": "#49343d", "error_border": "#bf616a",
    },
    "catppuccin_mocha": {
        "bg": "#1e1e2e", "text": "#cdd6f4", "sidebar": "#181825", "card": "#252538",
        "panel": "#11111b", "border": "#45475a", "muted": "#a6adc8", "button": "#313244",
        "button_hover": "#45475a", "accent": "#cba6f7", "accent_text": "#11111b",
        "success": "#253a35", "success_border": "#a6e3a1", "error": "#422b36", "error_border": "#f38ba8",
    },
    "tokyo_night": {
        "bg": "#1a1b26", "text": "#c0caf5", "sidebar": "#16161e", "card": "#24283b",
        "panel": "#15161f", "border": "#414868", "muted": "#a9b1d6", "button": "#292e42",
        "button_hover": "#3b4261", "accent": "#7aa2f7", "accent_text": "#11131a",
        "success": "#21362c", "success_border": "#9ece6a", "error": "#3d2633", "error_border": "#f7768e",
    },
    "discord": {
        "bg": "#313338", "text": "#f2f3f5", "sidebar": "#1e1f22", "card": "#2b2d31",
        "panel": "#1e1f22", "border": "#3f4147", "muted": "#b5bac1", "button": "#383a40",
        "button_hover": "#4e5058", "accent": "#5865f2", "accent_text": "#ffffff",
        "success": "#20362a", "success_border": "#3ba55d", "error": "#3f2429", "error_border": "#ed4245",
    },
    "solarized_dark": {
        "bg": "#002b36", "text": "#eee8d5", "sidebar": "#073642", "card": "#073642",
        "panel": "#00212a", "border": "#586e75", "muted": "#93a1a1", "button": "#0b3a46",
        "button_hover": "#164d59", "accent": "#268bd2", "accent_text": "#ffffff",
        "success": "#123a31", "success_border": "#859900", "error": "#4b2a31", "error_border": "#dc322f",
    },
}


def build_theme_qss(theme: str) -> str:
    p = THEME_PALETTES.get(theme, THEME_PALETTES["dark"])
    sidebar_text = p.get("sidebar_text", p["text"])
    titlebar_bg = p.get("titlebar", p["sidebar"])
    titlebar_text = p.get("titlebar_text", sidebar_text)
    titlebar_border = p.get("titlebar_border", p["border"])
    return f"""
QWidget {{
    background: {p['bg']};
    color: {p['text']};
    font-family: Segoe UI;
    font-size: 10pt;
}}
QScrollArea, QStackedWidget#contentStack {{
    background: {p['bg']};
    border: 0;
}}
QFrame#sidebar {{
    background: {p['sidebar']};
    border-right: 1px solid {p['border']};
}}
QFrame#titleBar {{
    background: {titlebar_bg};
    border-bottom: 1px solid {titlebar_border};
}}
QLabel#titleBarTitle {{
    color: {titlebar_text};
    font-weight: 600;
}}
QLabel#titleBarIcon {{
    background: transparent;
}}
QFrame#sidebar QLabel, QFrame#sidebar QPushButton {{
    color: {sidebar_text};
}}
QLabel#appTitle {{
    font-size: 17pt;
    font-weight: 700;
    padding-bottom: 12px;
}}
QLabel#pageTitle {{
    font-size: 24pt;
    font-weight: 700;
}}
QLabel#pageSubtitle, QLabel#muted {{
    color: {p['muted']};
}}
QLabel#sectionTitle {{
    font-size: 13pt;
    font-weight: 700;
}}
QLabel#songName, QLabel#playbackTitle {{
    font-weight: 700;
}}
QFrame#card, QGroupBox#advancedBox {{
    background: {p['card']};
    border: 1px solid {p['border']};
    border-radius: 8px;
}}
QFrame#statusBanner {{
    background: {p['card']};
    border: 1px solid {p['accent']};
    border-radius: 8px;
}}
QFrame#statusBanner[kind="success"] {{
    background: {p['success']};
    border-color: {p['success_border']};
}}
QFrame#statusBanner[kind="error"] {{
    background: {p['error']};
    border-color: {p['error_border']};
}}
QFrame#playbackBar {{
    background: {p['sidebar']};
    border-top: 1px solid {p['border']};
}}
QPushButton {{
    background: {p['button']};
    border: 1px solid {p['border']};
    border-radius: 7px;
    padding: 8px 12px;
}}
QPushButton:hover {{
    background: {p['button_hover']};
}}
QPushButton:disabled {{
    color: {p['muted']};
}}
QPushButton#primaryButton {{
    background: {p['accent']};
    border-color: {p['accent']};
    color: {p['accent_text']};
    font-weight: 700;
}}
QPushButton#dangerButton:hover {{
    background: {p['error_border']};
    border-color: {p['error_border']};
    color: #ffffff;
}}
QPushButton#navButton {{
    text-align: left;
    padding: 10px 12px;
    border: 0;
}}
QPushButton#navButton:checked {{
    background: {p['accent']};
    color: {p['accent_text']};
}}
QPushButton#segmentedButton:checked {{
    background: {p['accent']};
    color: {p['accent_text']};
}}
QPushButton#windowControlButton, QPushButton#closeWindowButton {{
    background: transparent;
    border: 0;
    border-radius: 0;
    padding: 0;
    color: {titlebar_text};
    font-size: 11pt;
}}
QPushButton#windowControlButton:hover {{
    background: {p['button_hover']};
}}
QPushButton#closeWindowButton:hover {{
    background: #d83b3b;
    color: #ffffff;
}}
QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox, QDoubleSpinBox, QListWidget, QTableWidget {{
    background: {p['panel']};
    border: 1px solid {p['border']};
    border-radius: 6px;
    padding: 6px;
    selection-background-color: {p['accent']};
}}
QComboBox, QSpinBox, QDoubleSpinBox {{
    min-height: 28px;
}}
QComboBox {{
    padding: 5px 34px 5px 8px;
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 28px;
    border-left: 1px solid {p['border']};
    border-top-right-radius: 6px;
    border-bottom-right-radius: 6px;
}}
QComboBox::down-arrow {{
    width: 10px;
    height: 10px;
}}
QComboBox QAbstractItemView {{
    background: {p['panel']};
    color: {p['text']};
    border: 1px solid {p['border']};
    padding: 4px;
    selection-background-color: {p['accent']};
    selection-color: {p['accent_text']};
    outline: 0;
}}
QComboBox QAbstractItemView::item {{
    min-height: 24px;
    padding: 4px 8px;
}}
QHeaderView::section {{
    background: {p['card']};
    color: {p['text']};
    border: 0;
    padding: 7px;
}}
QProgressBar {{
    border: 1px solid {p['border']};
    border-radius: 5px;
    background: {p['panel']};
}}
QProgressBar::chunk {{
    background: {p['accent']};
    border-radius: 5px;
}}
"""


DARK_QSS = build_theme_qss("dark")
LIGHT_QSS = build_theme_qss("light")


def main() -> int:
    app = QApplication(sys.argv)
    icon = app_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)
    window = App()
    window.show()
    window._apply_theme()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
