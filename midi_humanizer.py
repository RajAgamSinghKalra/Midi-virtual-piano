from __future__ import annotations

from dataclasses import dataclass
import math
import random
from typing import Any

import autoplayer_core as core


@dataclass(frozen=True)
class HumanizerProfile:
    enabled: bool = False
    intensity: int = 35
    timing: bool = True
    hold: bool = True
    chord_spread: bool = True
    phrase_drift: bool = True
    wrong_notes: bool = True

    @property
    def strength(self) -> float:
        if not self.enabled:
            return 0.0
        return max(0.0, min(1.0, float(self.intensity) / 100.0))


@dataclass(frozen=True)
class PerformanceNote:
    source_time: float
    time: float
    key: str
    source_key: str
    duration: float
    event_index: int
    mistaken: bool = False


@dataclass(frozen=True)
class PerformancePlan:
    notes: tuple[PerformanceNote, ...]
    event_times: tuple[float, ...]
    total_seconds: float
    seed: int


@dataclass(frozen=True)
class _EffectBounds:
    timing_sigma: float
    timing_limit: float
    hold_fraction: float
    chord_span: float
    drift_limit: float
    mistake_probability: float


_KEYBOARD_ROWS = (
    "1234567890-=",
    "qwertyuiop[]",
    "asdfghjkl;'",
    "zxcvbnm,./",
)


def _keyboard_neighbours(key: str) -> tuple[str, ...]:
    base = core.key_base(key).lower()
    position: tuple[int, int] | None = None
    for row_index, row in enumerate(_KEYBOARD_ROWS):
        column = row.find(base)
        if column >= 0:
            position = row_index, column
            break
    if position is None:
        return ()

    row_index, column = position
    candidates: list[str] = []
    for candidate_row_index in range(max(0, row_index - 1), min(len(_KEYBOARD_ROWS), row_index + 2)):
        row = _KEYBOARD_ROWS[candidate_row_index]
        for candidate_column in (column - 1, column, column + 1):
            if 0 <= candidate_column < len(row):
                candidate = row[candidate_column]
                if candidate != base and candidate not in candidates:
                    candidates.append(candidate)
    return tuple(candidates)


def _event_durations(event: dict[str, Any]) -> list[float]:
    keys = list(event.get("keys", []))
    durations = event.get("durations")
    if isinstance(durations, list) and len(durations) == len(keys):
        return [max(0.0, float(value)) for value in durations]
    duration = max(0.0, float(event.get("duration", 0.06)))
    return [duration] * len(keys)


def _wrong_key(key: str, rng: random.Random) -> str:
    candidates = _keyboard_neighbours(key)
    return rng.choice(candidates) if candidates else key


def _effect_bounds(strength: float) -> _EffectBounds:
    """Keep normal values musical while making the top of the slider deliberately chaotic."""
    natural = strength * strength
    chaos = strength ** 8
    return _EffectBounds(
        timing_sigma=0.018 * natural + 0.162 * chaos,
        timing_limit=0.045 * natural + 0.380 * chaos,
        hold_fraction=0.25 * natural + 0.75 * chaos,
        chord_span=0.025 * natural + 0.225 * chaos,
        drift_limit=0.060 * natural + 0.800 * chaos,
        mistake_probability=min(0.50, 0.020 * strength ** 3 + 0.480 * chaos),
    )


def build_performance_plan(
    song: dict[str, Any],
    profile: HumanizerProfile | None = None,
    seed: int = 0,
) -> PerformancePlan:
    """Build a bounded, repeatable playback-only schedule from a timed song."""
    active = profile or HumanizerProfile()
    strength = active.strength
    rng = random.Random(int(seed))
    events = list(song.get("events", []))
    event_times = tuple(float(event["time"]) for event in events)
    if not events:
        return PerformancePlan((), (), 0.0, int(seed))

    bounds = _effect_bounds(strength)
    timing_sigma = bounds.timing_sigma if active.timing else 0.0
    timing_limit = bounds.timing_limit if active.timing else 0.0
    hold_fraction = bounds.hold_fraction if active.hold else 0.0
    chord_span_limit = bounds.chord_span if active.chord_spread else 0.0
    drift_limit = bounds.drift_limit if active.phrase_drift else 0.0
    mistake_probability = bounds.mistake_probability if active.wrong_notes else 0.0
    drift_phase_a = rng.uniform(0.0, math.tau)
    drift_phase_b = rng.uniform(0.0, math.tau)

    bases: list[float] = []
    previous_base = 0.0
    for index, source_time in enumerate(event_times):
        jitter = 0.0
        if timing_sigma:
            jitter = max(-timing_limit, min(timing_limit, rng.gauss(0.0, timing_sigma)))
        drift = 0.0
        if drift_limit:
            drift = drift_limit * (
                0.65 * math.sin(math.tau * source_time / 8.0 + drift_phase_a)
                + 0.35 * math.sin(math.tau * source_time / 17.0 + drift_phase_b)
            )
        base = max(0.0, source_time + jitter + drift)
        if index:
            base = max(previous_base, base)
        bases.append(base)
        previous_base = base

    notes: list[PerformanceNote] = []
    for event_index, event in enumerate(events):
        keys = list(event.get("keys", []))
        durations = _event_durations(event)
        order = list(range(len(keys)))
        if chord_span_limit and len(order) > 1:
            rng.shuffle(order)
        max_span = chord_span_limit
        if event_index + 1 < len(bases):
            max_span = min(max_span, max(0.0, bases[event_index + 1] - bases[event_index] - 0.001))
        offsets = {original_index: 0.0 for original_index in order}
        if len(order) > 1 and max_span > 0:
            for rank, original_index in enumerate(order):
                offsets[original_index] = max_span * rank / (len(order) - 1)

        for key_index, (source_key, source_duration) in enumerate(zip(keys, durations)):
            duration_factor = 1.0
            if hold_fraction:
                duration_factor += rng.uniform(-hold_fraction, hold_fraction)
            duration = max(0.020, float(source_duration) * duration_factor)
            mistaken = bool(mistake_probability and rng.random() < mistake_probability)
            key = _wrong_key(source_key, rng) if mistaken else source_key
            mistaken = mistaken and key != source_key
            notes.append(
                PerformanceNote(
                    source_time=event_times[event_index],
                    time=bases[event_index] + offsets[key_index],
                    key=key,
                    source_key=source_key,
                    duration=duration,
                    event_index=event_index,
                    mistaken=mistaken,
                )
            )

    notes.sort(key=lambda note: (note.time, note.event_index))
    next_press_by_key: dict[str, float] = {}
    bounded_reversed: list[PerformanceNote] = []
    for note in reversed(notes):
        base = core.key_base(note.key)
        duration = note.duration
        next_press = next_press_by_key.get(base)
        if next_press is not None:
            duration = min(duration, max(0.015, next_press - note.time - 0.005))
        bounded_reversed.append(
            PerformanceNote(
                source_time=note.source_time,
                time=note.time,
                key=note.key,
                source_key=note.source_key,
                duration=max(0.015, duration),
                event_index=note.event_index,
                mistaken=note.mistaken,
            )
        )
        next_press_by_key[base] = note.time
    bounded_notes = tuple(reversed(bounded_reversed))

    total_seconds = max(
        (
            float(event["time"]) + max(_event_durations(event), default=0.0)
            for event in events
        ),
        default=0.0,
    )
    return PerformancePlan(bounded_notes, event_times, total_seconds, int(seed))


def describe_profile(profile: HumanizerProfile) -> str:
    bounds = _effect_bounds(profile.strength)
    timing = 1000.0 * bounds.timing_limit if profile.timing else 0.0
    hold = 100.0 * bounds.hold_fraction if profile.hold else 0.0
    chord = 1000.0 * bounds.chord_span if profile.chord_spread else 0.0
    drift = 1000.0 * bounds.drift_limit if profile.phrase_drift else 0.0
    mistakes = 100.0 * bounds.mistake_probability if profile.wrong_notes else 0.0
    return (
        f"Timing +/-{timing:.0f} ms | Hold +/-{hold:.0f}% | "
        f"Chord {chord:.0f} ms | Drift {drift:.0f} ms | Wrong notes {mistakes:.2f}%"
    )
