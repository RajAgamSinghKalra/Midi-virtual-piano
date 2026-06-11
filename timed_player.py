from __future__ import annotations

from bisect import bisect_left
from pathlib import Path
from queue import Queue
import heapq
import threading
import time

import win32gui

import autoplayer_core as core
from timed_song_schema import load_timed_song


class TimedPlayer(threading.Thread):
    def __init__(self, song_path: str | Path, queue: Queue, trim_leading_silence: bool = True, start_at: float = 0.0):
        super().__init__(daemon=True)
        self.song_path = Path(song_path)
        self.q = queue
        self.trim_leading_silence = trim_leading_silence
        self.start_at = max(0.0, float(start_at))
        self.resume_evt = threading.Event()
        self.resume_evt.set()
        self.stop_evt = threading.Event()
        self._last_wait_status = ""
        self._active_keys: dict[str, tuple[float, str]] = {}
        self._seek_lock = threading.Lock()
        self._seek_target: float | None = None

    def toggle(self):
        self.resume_evt.clear() if self.resume_evt.is_set() else self.resume_evt.set()

    def stop(self):
        self.stop_evt.set()

    def seek(self, seconds: float) -> None:
        with self._seek_lock:
            self._seek_target = max(0.0, float(seconds))

    def _consume_seek(self) -> float | None:
        with self._seek_lock:
            target = self._seek_target
            self._seek_target = None
        return target

    @staticmethod
    def _event_index_at(event_times: list[float], seconds: float) -> int:
        return bisect_left(event_times, max(0.0, float(seconds)))

    def _focus_ok(self) -> bool:
        if not core.CFG.auto_pause or not core.CFG.target_title:
            return True
        try:
            return win32gui.GetWindowText(win32gui.GetForegroundWindow()) == core.CFG.target_title
        except Exception as exc:
            self.q.put(("error", 0, f"Window focus check failed: {exc}"))
            return False

    def _playable_status(self) -> str:
        if not self.resume_evt.is_set():
            return "Timed playback paused."
        if core.CFG.auto_pause and core.CFG.target_title:
            try:
                current = win32gui.GetWindowText(win32gui.GetForegroundWindow())
            except Exception as exc:
                return f"Window focus check failed: {exc}"
            if current != core.CFG.target_title:
                return f"Waiting for target window: {core.CFG.target_title}"
        return "Timed playback running."

    def _emit_status(self, message: str) -> None:
        if message != self._last_wait_status:
            self._last_wait_status = message
            self.q.put(("status", message))

    def _wait_playable(self, start_time: float) -> float | None:
        paused_at: float | None = None
        while not self.stop_evt.is_set():
            if self.resume_evt.is_set() and self._focus_ok():
                if paused_at is not None:
                    start_time += time.monotonic() - paused_at
                self._emit_status("Timed playback running.")
                return start_time
            if paused_at is None:
                paused_at = time.monotonic()
            self._emit_status(self._playable_status())
            time.sleep(0.02)
        return None

    def _sleep_until(self, target_time: float, start_time: float) -> float | None:
        last_progress = 0.0
        while not self.stop_evt.is_set():
            adjusted = self._wait_playable(start_time)
            if adjusted is None:
                return None
            start_time = adjusted
            elapsed = max(0.0, time.monotonic() - start_time)
            if time.monotonic() - last_progress >= 0.1:
                self.q.put(("timed_clock", elapsed))
                last_progress = time.monotonic()
            remaining = start_time + target_time - time.monotonic()
            if remaining <= 0:
                return start_time
            time.sleep(min(remaining, 0.02))
        return None

    def _release_key(self, key: str) -> None:
        try:
            core.release(key)
        except Exception as exc:
            self.q.put(("error", 0, f"Keyboard release failed for {key!r}: {exc}"))

    def _release_all(self) -> None:
        for base, (_release_time, key) in list(self._active_keys.items()):
            self._release_key(key)
            self._active_keys.pop(base, None)
        core.release_all()

    def _press_key(self, key: str, release_time: float, releases: list[tuple[float, int, str]], seq: int) -> None:
        base = core.key_base(key)
        if base in self._active_keys:
            self._release_key(self._active_keys[base][1])
            self._active_keys.pop(base, None)
        core.press(key)
        self._active_keys[base] = (release_time, key)
        heapq.heappush(releases, (release_time, seq, key))

    def _release_due(self, releases: list[tuple[float, int, str]], song_time: float) -> None:
        while releases and releases[0][0] <= song_time + 0.0005:
            release_time, _seq, key = heapq.heappop(releases)
            base = core.key_base(key)
            if self._active_keys.get(base) != (release_time, key):
                continue
            self._release_key(key)
            self._active_keys.pop(base, None)

    def _event_durations(self, event: dict) -> list[float]:
        keys = event.get("keys", [])
        durations = event.get("durations")
        if isinstance(durations, list) and len(durations) == len(keys):
            return [max(0.0, float(d)) for d in durations]
        return [max(0.0, float(event.get("duration", 0.06)))] * len(keys)

    def _wait_until_scheduler_time(
        self,
        target_time: float,
        start_time: float,
        releases: list[tuple[float, int, str]],
    ) -> tuple[float, float | None] | None:
        last_progress = 0.0
        released_for_pause = False
        while not self.stop_evt.is_set():
            seek_target = self._consume_seek()
            if seek_target is not None:
                self._release_all()
                releases.clear()
                self.q.put(("timed_clock", seek_target))
                return time.monotonic() - seek_target, seek_target

            if not self.resume_evt.is_set() or not self._focus_ok():
                if not released_for_pause:
                    self._release_all()
                    releases.clear()
                    released_for_pause = True
                paused_at = time.monotonic()
                self._emit_status(self._playable_status())
                while not self.stop_evt.is_set() and (not self.resume_evt.is_set() or not self._focus_ok()):
                    seek_target = self._consume_seek()
                    if seek_target is not None:
                        self._release_all()
                        releases.clear()
                        self.q.put(("timed_clock", seek_target))
                        return time.monotonic() - seek_target, seek_target
                    time.sleep(0.02)
                if self.stop_evt.is_set():
                    return None
                start_time += time.monotonic() - paused_at
                released_for_pause = False
                self._emit_status("Timed playback running.")

            now = time.monotonic()
            song_time = max(0.0, now - start_time)
            self._release_due(releases, song_time)
            if now - last_progress >= 0.1:
                self.q.put(("timed_clock", song_time))
                last_progress = now
            if song_time >= target_time:
                return start_time, None
            next_release = releases[0][0] if releases else target_time
            next_time = min(target_time, next_release)
            sleep_for = max(0.001, min(0.02, start_time + next_time - time.monotonic()))
            time.sleep(sleep_for)
        return None

    def _press_event(
        self,
        event: dict,
        releases: list[tuple[float, int, str]],
        seq: int,
    ) -> int:
        event_time = float(event["time"])
        keys = list(event["keys"])
        durations = self._event_durations(event)
        for key, duration in zip(keys, durations):
            try:
                self._press_key(key, event_time + duration, releases, seq)
                seq += 1
            except Exception as exc:
                self.q.put(("error", 0, f"Keyboard press failed for {key!r}: {exc}"))
        return seq

    def run(self):
        try:
            song = load_timed_song(self.song_path)
        except Exception as exc:
            self.q.put(("error", 0, f"Timed song load failed: {exc}"))
            self.q.put(("done", 1))
            return

        events = song.get("events", [])
        first_time = float(events[0]["time"]) if events else 0.0
        if self.trim_leading_silence and first_time > 0:
            events = [dict(e, time=max(0.0, float(e["time"]) - first_time)) for e in events]
            self.q.put(("status", f"Skipped {first_time:.2f}s of MIDI leading silence."))
        total_seconds = max((float(e["time"]) + float(e.get("duration", 0.06)) for e in events), default=0.0)
        self.q.put(("timed_total", len(events), total_seconds))
        if not events:
            self.q.put(("error", 0, "Timed song has no playable events. Reconvert with a wider mapping or octave-shift enabled."))
            self.q.put(("done", 1))
            return
        self.q.put(("status", f"Ready: {len(events)} events, {total_seconds:.2f}s."))
        event_times = [float(event["time"]) for event in events]
        idx = self._event_index_at(event_times, min(self.start_at, total_seconds))
        start_time = time.monotonic() - min(self.start_at, total_seconds)
        if self.start_at:
            self.q.put(("timed_clock", min(self.start_at, total_seconds)))
        releases: list[tuple[float, int, str]] = []
        seq = 0

        while not self.stop_evt.is_set():
            if idx < len(events):
                event = events[idx]
                wait_result = self._wait_until_scheduler_time(float(event["time"]), start_time, releases)
                if wait_result is None or self.stop_evt.is_set():
                    break
                start_time, seek_target = wait_result
                if seek_target is not None:
                    idx = self._event_index_at(event_times, min(seek_target, total_seconds))
                    continue
                self._release_due(releases, float(event["time"]))
                seq = self._press_event(event, releases, seq)
                idx += 1
                self.q.put(("timed_progress", idx, float(event["time"])))
                continue

            if releases:
                end_time = max(release[0] for release in releases)
                wait_result = self._wait_until_scheduler_time(end_time, start_time, releases)
                if wait_result is None:
                    break
                start_time, seek_target = wait_result
                if seek_target is not None:
                    idx = self._event_index_at(event_times, min(seek_target, total_seconds))
                    continue

            break
        self._release_all()
        self.q.put(("done", 0 if self.stop_evt.is_set() else 1))
