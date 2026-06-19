from __future__ import annotations

from bisect import bisect_left, bisect_right
from pathlib import Path
from queue import Queue
import heapq
import threading
import time

import win32gui

import autoplayer_core as core
from midi_humanizer import HumanizerProfile, PerformanceNote, build_performance_plan
from timed_song_schema import load_timed_song


class PlaybackClock:
    def __init__(self, position: float = 0.0, speed: float = 1.0):
        self._lock = threading.RLock()
        self._position = max(0.0, float(position))
        self._speed = max(0.05, float(speed))
        self._anchor = time.monotonic()
        self._paused = False

    def position(self) -> float:
        with self._lock:
            if self._paused:
                return self._position
            return self._position + (time.monotonic() - self._anchor) * self._speed

    def speed(self) -> float:
        with self._lock:
            return self._speed

    def set_speed(self, speed: float) -> float:
        with self._lock:
            current = self.position()
            self._position = current
            self._anchor = time.monotonic()
            self._speed = max(0.05, float(speed))
            return self._speed

    def seek(self, position: float) -> float:
        with self._lock:
            self._position = max(0.0, float(position))
            self._anchor = time.monotonic()
            return self._position

    def pause(self) -> None:
        with self._lock:
            if self._paused:
                return
            self._position = self.position()
            self._anchor = time.monotonic()
            self._paused = True

    def resume(self) -> None:
        with self._lock:
            if not self._paused:
                return
            self._anchor = time.monotonic()
            self._paused = False


class TimedPlayer(threading.Thread):
    def __init__(
        self,
        song_path: str | Path,
        queue: Queue,
        trim_leading_silence: bool = True,
        start_at: float = 0.0,
        *,
        speed: float = 1.0,
        humanizer_profile: HumanizerProfile | None = None,
        humanizer_seed: int = 0,
        auto_skip_silence: bool = False,
        auto_skip_threshold: float = 3.0,
    ):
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
        self._event_times: tuple[float, ...] = ()
        self._clock = PlaybackClock(self.start_at, speed)
        self.humanizer_profile = humanizer_profile or HumanizerProfile()
        self.humanizer_seed = int(humanizer_seed)
        self.auto_skip_silence = bool(auto_skip_silence)
        self.auto_skip_threshold = max(0.1, float(auto_skip_threshold))

    def toggle(self):
        self.resume_evt.clear() if self.resume_evt.is_set() else self.resume_evt.set()

    def stop(self):
        self.stop_evt.set()

    def seek(self, seconds: float) -> None:
        with self._seek_lock:
            self._seek_target = max(0.0, float(seconds))

    def set_speed(self, speed: float) -> float:
        return self._clock.set_speed(speed)

    def current_position(self) -> float:
        return self._clock.position()

    def speed(self) -> float:
        return self._clock.speed()

    def skip_to_next_event(self) -> float | None:
        if not self._event_times:
            return None
        current = self.current_position()
        index = bisect_right(self._event_times, current + 0.001)
        if index >= len(self._event_times):
            return None
        target = self._event_times[index]
        self.seek(target)
        return target

    def _consume_seek(self) -> float | None:
        with self._seek_lock:
            target = self._seek_target
            self._seek_target = None
        return target

    @staticmethod
    def _event_index_at(event_times: list[float] | tuple[float, ...], seconds: float) -> int:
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

    def _press_event(self, event: dict, releases: list[tuple[float, int, str]], seq: int) -> int:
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

    def _press_note(self, note: PerformanceNote, releases: list[tuple[float, int, str]], seq: int) -> int:
        try:
            self._press_key(note.key, note.time + note.duration, releases, seq)
            return seq + 1
        except Exception as exc:
            self.q.put(("error", 0, f"Keyboard press failed for {note.key!r}: {exc}"))
            return seq

    def _wait_until_scheduler_time(
        self,
        target_time: float,
        releases: list[tuple[float, int, str]],
    ) -> float | None:
        last_progress = 0.0
        released_for_pause = False
        while not self.stop_evt.is_set():
            seek_target = self._consume_seek()
            if seek_target is not None:
                self._release_all()
                releases.clear()
                self._clock.seek(seek_target)
                self.q.put(("timed_clock", seek_target))
                return seek_target

            if not self.resume_evt.is_set() or not self._focus_ok():
                if not released_for_pause:
                    self._release_all()
                    releases.clear()
                    self._clock.pause()
                    released_for_pause = True
                self._emit_status(self._playable_status())
                time.sleep(0.02)
                continue
            if released_for_pause:
                self._clock.resume()
                released_for_pause = False
                self._emit_status("Timed playback running.")

            now = time.monotonic()
            song_time = max(0.0, self._clock.position())
            self._release_due(releases, song_time)
            if now - last_progress >= 0.1:
                self.q.put(("timed_clock", song_time))
                last_progress = now
            if song_time >= target_time:
                return None
            next_release = releases[0][0] if releases else target_time
            next_time = min(target_time, next_release)
            wall_remaining = (next_time - song_time) / max(0.05, self._clock.speed())
            time.sleep(max(0.001, min(0.02, wall_remaining)))
        return None

    def run(self):
        try:
            song = load_timed_song(self.song_path)
        except Exception as exc:
            self.q.put(("error", 0, f"Timed song load failed: {exc}"))
            self.q.put(("done", 1))
            return

        events = list(song.get("events", []))
        first_time = float(events[0]["time"]) if events else 0.0
        if self.trim_leading_silence and first_time > 0:
            events = [dict(event, time=max(0.0, float(event["time"]) - first_time)) for event in events]
            song = dict(song, events=events)
            self.q.put(("status", f"Skipped {first_time:.2f}s of MIDI leading silence."))
        plan = build_performance_plan(song, self.humanizer_profile, self.humanizer_seed)
        self._event_times = plan.event_times
        self.q.put(("timed_total", len(events), plan.total_seconds))
        if not plan.notes:
            self.q.put(("error", 0, "Timed song has no playable events. Reconvert with a wider mapping or octave-shift enabled."))
            self.q.put(("done", 1))
            return
        self.q.put(("status", f"Ready: {len(events)} events, {plan.total_seconds:.2f}s."))

        start_at = min(self.start_at, plan.total_seconds)
        self._clock.seek(start_at)
        if self.start_at:
            self.q.put(("timed_clock", start_at))
        note_source_times = tuple(note.source_time for note in plan.notes)
        index = bisect_left(note_source_times, start_at)
        releases: list[tuple[float, int, str]] = []
        seq = 0
        last_event_index = -1

        while not self.stop_evt.is_set():
            if index < len(plan.notes):
                note = plan.notes[index]
                current = self.current_position()
                gap = note.source_time - current
                if self.auto_skip_silence and gap >= self.auto_skip_threshold and not releases:
                    self._clock.seek(note.source_time)
                    self.q.put(("status", f"Skipped {gap:.2f}s of silence."))
                    self.q.put(("timed_clock", note.source_time))

                seek_target = self._wait_until_scheduler_time(note.time, releases)
                if self.stop_evt.is_set():
                    break
                if seek_target is not None:
                    index = bisect_left(note_source_times, min(seek_target, plan.total_seconds))
                    last_event_index = -1
                    continue
                self._release_due(releases, note.time)
                seq = self._press_note(note, releases, seq)
                if note.event_index != last_event_index:
                    last_event_index = note.event_index
                    self.q.put(("timed_progress", note.event_index + 1, note.source_time))
                index += 1
                continue

            if releases:
                end_time = max(release[0] for release in releases)
                seek_target = self._wait_until_scheduler_time(end_time, releases)
                if seek_target is not None:
                    index = bisect_left(note_source_times, min(seek_target, plan.total_seconds))
                    last_event_index = -1
                    continue
            break

        self._release_all()
        self.q.put(("done", 0 if self.stop_evt.is_set() else 1))
