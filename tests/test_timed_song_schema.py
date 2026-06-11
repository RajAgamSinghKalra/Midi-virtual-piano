from __future__ import annotations

import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

from timed_song_schema import TimedSongValidationError, load_timed_song, validate_timed_song


class TimedSongSchemaTests(unittest.TestCase):
    def test_valid_schema(self):
        validate_timed_song({
            "schema_version": 1,
            "title": "Song",
            "events": [{"time": 0.0, "keys": ["a"], "duration": 0.1, "midi_notes": [60]}],
        })

    def test_rejects_unsorted_events(self):
        with self.assertRaises(TimedSongValidationError):
            validate_timed_song({
                "schema_version": 1,
                "events": [
                    {"time": 1.0, "keys": ["a"], "duration": 0.1},
                    {"time": 0.5, "keys": ["s"], "duration": 0.1},
                ],
            })

    def test_rejects_too_many_events(self):
        with patch("timed_song_schema.MAX_TIMED_EVENTS", 1):
            with self.assertRaisesRegex(TimedSongValidationError, "too many events"):
                validate_timed_song({
                    "schema_version": 1,
                    "events": [
                        {"time": 0.0, "keys": ["a"], "duration": 0.1},
                        {"time": 0.1, "keys": ["s"], "duration": 0.1},
                    ],
                })

    def test_rejects_too_many_keys_per_event(self):
        with patch("timed_song_schema.MAX_KEYS_PER_EVENT", 1):
            with self.assertRaisesRegex(TimedSongValidationError, "too many simultaneous keys"):
                validate_timed_song({
                    "schema_version": 1,
                    "events": [{"time": 0.0, "keys": ["a", "s"], "duration": 0.1}],
                })

    def test_rejects_oversized_json_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "song.json"
            path.write_text('{"schema_version":1,"events":[]}', encoding="utf-8")
            with patch("timed_song_schema.MAX_JSON_FILE_BYTES", 4):
                with self.assertRaisesRegex(ValueError, "too large"):
                    load_timed_song(path)


if __name__ == "__main__":
    unittest.main()
