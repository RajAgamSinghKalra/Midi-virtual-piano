from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from note_mapper import NoteMapper


class NoteMapperTests(unittest.TestCase):
    def _mapping(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "map.json"
        path.write_text(json.dumps({"name": "test", "notes": {"60": "a", "62": "s"}}), encoding="utf-8")
        return path

    def test_maps_midi_note_to_key(self):
        mapper = NoteMapper.from_file(self._mapping())
        self.assertEqual(mapper.map_note(60).key, "a")

    def test_unmapped_notes_are_reported(self):
        mapper = NoteMapper.from_file(self._mapping())
        result = mapper.map_note(61)
        self.assertIsNone(result.key)
        self.assertEqual(result.reason, "unmapped")

    def test_octave_shift_range_handling(self):
        mapper = NoteMapper.from_file(self._mapping())
        result = mapper.map_note(48, range_handling="octave_shift")
        self.assertEqual(result.key, "a")

    def test_rejects_timed_song_json_as_mapping(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "song.json"
        path.write_text(json.dumps({
            "schema_version": 1,
            "events": [{"time": 0.0, "keys": ["a"]}],
        }), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "converted timed song JSON"):
            NoteMapper.from_file(path)

    def test_rejects_non_numeric_mapping_keys_with_clear_error(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "bad_map.json"
        path.write_text(json.dumps({"notes": {"schema_version": "a"}}), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "Invalid note key"):
            NoteMapper.from_file(path)

    def test_rejects_oversized_mapping_file(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "big_map.json"
        path.write_text(json.dumps({"notes": {"60": "a"}}), encoding="utf-8")

        with patch("note_mapper.MAX_MAPPING_FILE_BYTES", 4):
            with self.assertRaisesRegex(ValueError, "too large"):
                NoteMapper.from_file(path)


if __name__ == "__main__":
    unittest.main()
