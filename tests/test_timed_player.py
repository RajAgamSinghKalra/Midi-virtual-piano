from __future__ import annotations

from queue import Queue
import unittest
from unittest.mock import patch

from timed_player import PlaybackClock, TimedPlayer


class TimedPlayerSchedulerTests(unittest.TestCase):
    def test_playback_clock_changes_speed_without_position_jump(self):
        now = [10.0]
        with patch("timed_player.time.monotonic", side_effect=lambda: now[0]):
            clock = PlaybackClock(position=2.0, speed=1.0)
            now[0] = 12.0
            self.assertEqual(clock.position(), 4.0)
            self.assertEqual(clock.set_speed(2.0), 2.0)
            self.assertEqual(clock.position(), 4.0)
            now[0] = 13.0
            self.assertEqual(clock.position(), 6.0)

    def test_skip_to_next_event_seeks_to_event_after_current_position(self):
        player = TimedPlayer("unused.json", Queue(), start_at=1.2)
        player._event_times = (0.0, 1.0, 2.5, 5.0)
        target = player.skip_to_next_event()
        self.assertEqual(target, 2.5)
        self.assertEqual(player._consume_seek(), 2.5)

    def test_seek_request_is_clamped_and_consumed_once(self):
        player = TimedPlayer("unused.json", Queue())
        player.seek(-2)
        self.assertEqual(player._consume_seek(), 0.0)
        self.assertIsNone(player._consume_seek())

    def test_event_index_for_seek_uses_next_event_at_or_after_target(self):
        times = [0.0, 1.0, 1.5, 3.0]
        self.assertEqual(TimedPlayer._event_index_at(times, 1.0), 1)
        self.assertEqual(TimedPlayer._event_index_at(times, 1.1), 2)
        self.assertEqual(TimedPlayer._event_index_at(times, 99.0), 4)

    def test_overlapping_events_do_not_release_early(self):
        calls = []
        player = TimedPlayer("unused.json", Queue())
        releases = []
        with patch("timed_player.core.press", side_effect=lambda key: calls.append(("press", key))), \
             patch("timed_player.core.release", side_effect=lambda key: calls.append(("release", key))):
            seq = player._press_event({"time": 0.0, "keys": ["a"], "durations": [1.0]}, releases, 0)
            seq = player._press_event({"time": 0.1, "keys": ["s"], "durations": [0.1]}, releases, seq)
            player._release_due(releases, 0.2)
            self.assertIn(("release", "s"), calls)
            self.assertNotIn(("release", "a"), calls)
            player._release_due(releases, 1.0)
            self.assertIn(("release", "a"), calls)

    def test_repeated_key_retriggers_instead_of_staying_held(self):
        calls = []
        player = TimedPlayer("unused.json", Queue())
        releases = []
        with patch("timed_player.core.press", side_effect=lambda key: calls.append(("press", key))), \
             patch("timed_player.core.release", side_effect=lambda key: calls.append(("release", key))):
            seq = player._press_event({"time": 0.0, "keys": ["a"], "durations": [1.0]}, releases, 0)
            player._press_event({"time": 0.1, "keys": ["a"], "durations": [0.2]}, releases, seq)
        self.assertEqual(calls, [("press", "a"), ("release", "a"), ("press", "a")])

    def test_shifted_and_unshifted_same_physical_key_retrigger(self):
        calls = []
        player = TimedPlayer("unused.json", Queue())
        releases = []
        with patch("timed_player.core.press", side_effect=lambda key: calls.append(("press", key))), \
             patch("timed_player.core.release", side_effect=lambda key: calls.append(("release", key))):
            seq = player._press_event({"time": 0.0, "keys": ["1"], "durations": [1.0]}, releases, 0)
            player._press_event({"time": 0.1, "keys": ["!"], "durations": [0.2]}, releases, seq)
        self.assertEqual(calls, [("press", "1"), ("release", "1"), ("press", "!")])


if __name__ == "__main__":
    unittest.main()
