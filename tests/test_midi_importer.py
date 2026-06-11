from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import mido

from midi_importer import ConversionOptions, convert_midi_to_timed_song
from midi_importer import parse_midi_notes

RAW_HOLDS = ConversionOptions(arrangement="balanced", hold_scale=1.0, max_note_duration=10.0)


class MidiImporterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.mapping = self.root / "mapping.json"
        self.mapping.write_text(json.dumps({
            "name": "test_mapping",
            "notes": {"60": "a", "62": "s", "64": "d", "65": "f", "67": "g"}
        }), encoding="utf-8")

    def _write_midi(self, messages) -> Path:
        path = self.root / "song.mid"
        mid = mido.MidiFile(ticks_per_beat=480)
        track = mido.MidiTrack()
        mid.tracks.append(track)
        for msg in messages:
            track.append(msg)
        mid.save(path)
        return path

    def _write_multitrack_midi(self, tracks) -> Path:
        path = self.root / "song.mid"
        mid = mido.MidiFile(ticks_per_beat=480)
        for messages in tracks:
            track = mido.MidiTrack()
            mid.tracks.append(track)
            for msg in messages:
                track.append(msg)
        mid.save(path)
        return path

    def test_converts_simple_midi_to_timed_event(self):
        midi_path = self._write_midi([
            mido.MetaMessage("set_tempo", tempo=500000, time=0),
            mido.Message("note_on", note=60, velocity=64, time=0),
            mido.Message("note_off", note=60, velocity=0, time=480),
        ])
        out, summary, song = convert_midi_to_timed_song(midi_path, self.mapping, self.root, options=RAW_HOLDS)
        self.assertTrue(out.exists())
        self.assertEqual(summary.converted_notes, 1)
        self.assertEqual(song["events"][0]["keys"], ["a"])
        self.assertAlmostEqual(song["events"][0]["duration"], 0.5, places=3)

    def test_rejects_oversized_midi_file(self):
        midi_path = self._write_midi([
            mido.Message("note_on", note=60, velocity=64, time=0),
            mido.Message("note_off", note=60, velocity=0, time=120),
        ])

        with patch("midi_importer.MAX_MIDI_FILE_BYTES", 4):
            with self.assertRaisesRegex(ValueError, "too large"):
                parse_midi_notes(midi_path, RAW_HOLDS)

    def test_conversion_does_not_overwrite_same_title_output(self):
        midi_path = self._write_midi([
            mido.MetaMessage("set_tempo", tempo=500000, time=0),
            mido.Message("note_on", note=60, velocity=64, time=0),
            mido.Message("note_off", note=60, velocity=0, time=480),
        ])
        first, _summary, _song = convert_midi_to_timed_song(
            midi_path,
            self.mapping,
            self.root,
            options=RAW_HOLDS,
            title="Same Name",
        )
        second, _summary, _song = convert_midi_to_timed_song(
            midi_path,
            self.mapping,
            self.root,
            options=RAW_HOLDS,
            title="Same Name",
        )

        self.assertNotEqual(first, second)
        self.assertEqual(second.name, "Same_Name (1).json")
        self.assertTrue(first.exists())
        self.assertTrue(second.exists())

    def test_merges_near_simultaneous_notes_into_chord(self):
        midi_path = self._write_midi([
            mido.MetaMessage("set_tempo", tempo=500000, time=0),
            mido.Message("note_on", note=60, velocity=64, time=0),
            mido.Message("note_on", note=64, velocity=64, time=10),
            mido.Message("note_off", note=60, velocity=0, time=470),
            mido.Message("note_off", note=64, velocity=0, time=0),
        ])
        _out, summary, song = convert_midi_to_timed_song(
            midi_path,
            self.mapping,
            self.root,
            options=ConversionOptions(chord_merge_threshold=0.03),
        )
        self.assertEqual(summary.events, 1)
        self.assertEqual(song["events"][0]["keys"], ["a", "d"])

    def test_chord_preserves_per_key_durations(self):
        midi_path = self._write_midi([
            mido.MetaMessage("set_tempo", tempo=500000, time=0),
            mido.Message("note_on", note=60, velocity=64, time=0),
            mido.Message("note_on", note=64, velocity=64, time=0),
            mido.Message("note_off", note=60, velocity=0, time=240),
            mido.Message("note_off", note=64, velocity=0, time=240),
        ])
        _out, _summary, song = convert_midi_to_timed_song(midi_path, self.mapping, self.root, options=RAW_HOLDS)
        self.assertEqual(song["events"][0]["keys"], ["a", "d"])
        self.assertEqual(len(song["events"][0]["durations"]), 2)
        self.assertAlmostEqual(song["events"][0]["durations"][0], 0.25, places=3)
        self.assertAlmostEqual(song["events"][0]["durations"][1], 0.5, places=3)

    def test_preserves_variable_tempo_timing(self):
        midi_path = self._write_midi([
            mido.MetaMessage("set_tempo", tempo=500000, time=0),
            mido.Message("note_on", note=60, velocity=64, time=0),
            mido.Message("note_off", note=60, velocity=0, time=480),
            mido.MetaMessage("set_tempo", tempo=1000000, time=0),
            mido.Message("note_on", note=62, velocity=64, time=480),
            mido.Message("note_off", note=62, velocity=0, time=480),
        ])
        _out, _summary, song = convert_midi_to_timed_song(midi_path, self.mapping, self.root, options=RAW_HOLDS)
        self.assertAlmostEqual(song["events"][0]["time"], 0.0, places=3)
        self.assertAlmostEqual(song["events"][1]["time"], 1.5, places=3)
        self.assertAlmostEqual(song["events"][1]["duration"], 1.0, places=3)

    def test_selected_track_uses_global_tempo_map(self):
        midi_path = self._write_multitrack_midi([
            [
                mido.MetaMessage("set_tempo", tempo=1000000, time=0),
            ],
            [
                mido.Message("note_on", note=60, velocity=64, time=480),
                mido.Message("note_off", note=60, velocity=0, time=480),
            ],
        ])
        _out, _summary, song = convert_midi_to_timed_song(
            midi_path,
            self.mapping,
            self.root,
            options=ConversionOptions(selected_track=1, trim_leading_silence=False, hold_scale=1.0, max_note_duration=10.0),
        )
        self.assertAlmostEqual(song["events"][0]["time"], 1.0, places=3)
        self.assertAlmostEqual(song["events"][0]["duration"], 1.0, places=3)

    def test_trims_leading_silence_by_default(self):
        midi_path = self._write_midi([
            mido.MetaMessage("set_tempo", tempo=500000, time=0),
            mido.Message("note_on", note=60, velocity=64, time=960),
            mido.Message("note_off", note=60, velocity=0, time=480),
        ])
        _out, _summary, song = convert_midi_to_timed_song(midi_path, self.mapping, self.root)
        self.assertAlmostEqual(song["events"][0]["time"], 0.0, places=3)

    def test_auto_arrangement_switches_dense_midi_to_melody(self):
        messages = [mido.MetaMessage("set_tempo", tempo=500000, time=0)]
        for _ in range(20):
            messages.extend([
                mido.Message("note_on", note=60, velocity=64, time=1),
                mido.Message("note_on", note=62, velocity=64, time=0),
                mido.Message("note_on", note=64, velocity=64, time=0),
                mido.Message("note_on", note=65, velocity=64, time=0),
                mido.Message("note_on", note=67, velocity=64, time=0),
                mido.Message("note_off", note=60, velocity=0, time=1),
                mido.Message("note_off", note=62, velocity=0, time=0),
                mido.Message("note_off", note=64, velocity=0, time=0),
                mido.Message("note_off", note=65, velocity=0, time=0),
                mido.Message("note_off", note=67, velocity=0, time=0),
            ])
        midi_path = self._write_midi(messages)
        _out, summary, _song = convert_midi_to_timed_song(midi_path, self.mapping, self.root)
        self.assertEqual(summary.arrangement, "melody")
        self.assertGreater(summary.trimmed_notes, 0)

    def test_balanced_arrangement_keeps_melody_over_low_notes(self):
        midi_path = self._write_midi([
            mido.MetaMessage("set_tempo", tempo=500000, time=0),
            mido.Message("note_on", note=60, velocity=64, time=0),
            mido.Message("note_on", note=62, velocity=64, time=0),
            mido.Message("note_on", note=64, velocity=64, time=0),
            mido.Message("note_off", note=60, velocity=0, time=480),
            mido.Message("note_off", note=62, velocity=0, time=0),
            mido.Message("note_off", note=64, velocity=0, time=0),
        ])
        _out, _summary, song = convert_midi_to_timed_song(
            midi_path,
            self.mapping,
            self.root,
            options=ConversionOptions(arrangement="balanced", max_simultaneous_keys=2),
        )
        self.assertEqual(song["events"][0]["midi_notes"], [60, 64])

    def test_same_physical_key_collision_is_collapsed(self):
        mapping = self.root / "physical.json"
        mapping.write_text(json.dumps({"notes": {"60": "1", "61": "!"}}), encoding="utf-8")
        midi_path = self._write_midi([
            mido.MetaMessage("set_tempo", tempo=500000, time=0),
            mido.Message("note_on", note=60, velocity=64, time=0),
            mido.Message("note_on", note=61, velocity=64, time=0),
            mido.Message("note_off", note=60, velocity=0, time=480),
            mido.Message("note_off", note=61, velocity=0, time=0),
        ])
        _out, _summary, song = convert_midi_to_timed_song(
            midi_path,
            mapping,
            self.root,
            options=ConversionOptions(arrangement="full"),
        )
        self.assertEqual(len(song["events"][0]["keys"]), 1)
        self.assertEqual(song["events"][0]["keys"][0], "!")

    def test_auto_instrument_filter_prefers_piano_tracks(self):
        midi_path = self._write_multitrack_midi([
            [
                mido.MetaMessage("track_name", name="Piano", time=0),
                mido.Message("program_change", program=0, channel=0, time=0),
                mido.Message("note_on", note=60, velocity=64, time=0),
                mido.Message("note_off", note=60, velocity=0, time=480),
            ],
            [
                mido.MetaMessage("track_name", name="Flute", time=0),
                mido.Message("program_change", program=73, channel=1, time=0),
                mido.Message("note_on", note=67, velocity=64, channel=1, time=0),
                mido.Message("note_off", note=67, velocity=0, channel=1, time=480),
            ],
        ])
        _out, summary, song = convert_midi_to_timed_song(midi_path, self.mapping, self.root)
        self.assertEqual(summary.selected_tracks, "0")
        self.assertEqual(song["events"][0]["midi_notes"], [60])


if __name__ == "__main__":
    unittest.main()
