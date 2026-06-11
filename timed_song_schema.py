from __future__ import annotations

from pathlib import Path
from typing import Any
import json
from storage_utils import atomic_write_json
from security_limits import MAX_JSON_FILE_BYTES, MAX_KEYS_PER_EVENT, MAX_TIMED_EVENTS, require_file_size


class TimedSongValidationError(ValueError):
    pass


def load_timed_song(path: str | Path) -> dict[str, Any]:
    p = require_file_size(path, MAX_JSON_FILE_BYTES, "Timed song JSON")
    data = json.loads(p.read_text(encoding="utf-8"))
    validate_timed_song(data)
    return data


def validate_timed_song(data: dict[str, Any]) -> None:
    if not isinstance(data, dict):
        raise TimedSongValidationError("Timed song must be a JSON object.")
    if data.get("schema_version") != 1:
        raise TimedSongValidationError("Unsupported timed song schema_version.")
    events = data.get("events")
    if not isinstance(events, list):
        raise TimedSongValidationError("Timed song must contain an events list.")
    if len(events) > MAX_TIMED_EVENTS:
        raise TimedSongValidationError(f"Timed song has too many events. Limit: {MAX_TIMED_EVENTS:,}.")
    last_time = -1.0
    for i, event in enumerate(events):
        if not isinstance(event, dict):
            raise TimedSongValidationError(f"Event {i} must be an object.")
        time_value = event.get("time")
        if not isinstance(time_value, (int, float)) or time_value < 0:
            raise TimedSongValidationError(f"Event {i} has an invalid time.")
        if time_value < last_time:
            raise TimedSongValidationError(f"Event {i} is out of order.")
        last_time = float(time_value)
        keys = event.get("keys")
        if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k for k in keys):
            raise TimedSongValidationError(f"Event {i} must contain one or more keyboard keys.")
        if len(keys) > MAX_KEYS_PER_EVENT:
            raise TimedSongValidationError(f"Event {i} has too many simultaneous keys. Limit: {MAX_KEYS_PER_EVENT}.")
        duration = event.get("duration", 0.06)
        if not isinstance(duration, (int, float)) or duration < 0:
            raise TimedSongValidationError(f"Event {i} has an invalid duration.")
        durations = event.get("durations")
        if durations is not None:
            if not isinstance(durations, list) or len(durations) != len(keys):
                raise TimedSongValidationError(f"Event {i} has invalid per-key durations.")
            if not all(isinstance(d, (int, float)) and d >= 0 for d in durations):
                raise TimedSongValidationError(f"Event {i} has invalid per-key durations.")
        midi_notes = event.get("midi_notes")
        if midi_notes is not None and (
            not isinstance(midi_notes, list) or not all(isinstance(n, int) for n in midi_notes)
        ):
            raise TimedSongValidationError(f"Event {i} has invalid midi_notes.")


def save_timed_song(data: dict[str, Any], path: str | Path) -> Path:
    validate_timed_song(data)
    p = Path(path)
    return atomic_write_json(p, data, indent=2)
