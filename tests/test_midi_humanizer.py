from __future__ import annotations

import unittest

from midi_humanizer import HumanizerProfile, build_performance_plan


SONG = {
    "schema_version": 1,
    "events": [
        {"time": 0.0, "keys": ["a", "s"], "durations": [0.2, 0.3]},
        {"time": 0.5, "keys": ["d"], "duration": 0.2},
        {"time": 1.0, "keys": ["a"], "duration": 0.4},
    ],
}


class MidiHumanizerTests(unittest.TestCase):
    def test_disabled_profile_preserves_times_keys_and_durations(self):
        plan = build_performance_plan(SONG, HumanizerProfile(enabled=False), seed=7)
        self.assertEqual([(note.time, note.key, note.duration) for note in plan.notes], [
            (0.0, "a", 0.2),
            (0.0, "s", 0.3),
            (0.5, "d", 0.2),
            (1.0, "a", 0.4),
        ])

    def test_same_seed_produces_same_performance(self):
        profile = HumanizerProfile(enabled=True, intensity=70)
        self.assertEqual(
            build_performance_plan(SONG, profile, seed=123),
            build_performance_plan(SONG, profile, seed=123),
        )
        self.assertNotEqual(
            build_performance_plan(SONG, profile, seed=123).notes,
            build_performance_plan(SONG, profile, seed=456).notes,
        )

    def test_timing_is_non_negative_ordered_and_repeated_keys_do_not_overlap(self):
        plan = build_performance_plan(SONG, HumanizerProfile(enabled=True, intensity=100), seed=99)
        self.assertTrue(all(note.time >= 0 for note in plan.notes))
        self.assertEqual(list(plan.notes), sorted(plan.notes, key=lambda note: (note.time, note.event_index)))
        a_notes = [note for note in plan.notes if note.key == "a"]
        if len(a_notes) == 2:
            self.assertLessEqual(a_notes[0].time + a_notes[0].duration, a_notes[1].time - 0.004)

    def test_wrong_note_replaces_with_a_printable_neighbour(self):
        dense_song = {
            "schema_version": 1,
            "events": [
                {"time": index * 0.1, "keys": ["a"], "duration": 0.05}
                for index in range(500)
            ],
        }
        profile = HumanizerProfile(
            enabled=True,
            intensity=100,
            timing=False,
            hold=False,
            chord_spread=False,
            phrase_drift=False,
            wrong_notes=True,
        )
        plan = build_performance_plan(dense_song, profile, seed=8)
        mistakes = [note for note in plan.notes if note.mistaken]
        self.assertTrue(mistakes)
        self.assertTrue(all(note.key in {"1", "2", "q", "w", "s", "z", "x"} for note in mistakes))
        self.assertTrue(all(note.key != note.source_key for note in mistakes))
        self.assertGreater(len(mistakes), 175)

    def test_full_intensity_is_deliberately_far_more_disruptive_than_natural_levels(self):
        song = {
            "schema_version": 1,
            "events": [
                {"time": index * 0.25, "keys": ["a", "s"], "duration": 0.2}
                for index in range(120)
            ],
        }
        low = build_performance_plan(song, HumanizerProfile(enabled=True, intensity=35), seed=91)
        high = build_performance_plan(song, HumanizerProfile(enabled=True, intensity=100), seed=91)

        low_offsets = [abs(note.time - note.source_time) for note in low.notes]
        high_offsets = [abs(note.time - note.source_time) for note in high.notes]
        self.assertLess(max(low_offsets), 0.03)
        self.assertGreater(max(high_offsets), 0.20)
        self.assertGreater(sum(note.mistaken for note in high.notes), 80)

    def test_individual_effect_toggles_leave_exact_timing_and_holds(self):
        profile = HumanizerProfile(
            enabled=True,
            intensity=100,
            timing=False,
            hold=False,
            chord_spread=False,
            phrase_drift=False,
            wrong_notes=False,
        )
        plan = build_performance_plan(SONG, profile, seed=55)
        self.assertEqual([(note.time, note.key, note.duration) for note in plan.notes], [
            (0.0, "a", 0.2),
            (0.0, "s", 0.3),
            (0.5, "d", 0.2),
            (1.0, "a", 0.4),
        ])


if __name__ == "__main__":
    unittest.main()
