from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, Literal
import json
from security_limits import MAX_MAPPING_FILE_BYTES, require_file_size

RangeHandling = Literal["skip", "octave_shift"]


@dataclass
class MapResult:
    key: str | None
    mapped_note: int | None
    reason: str | None = None


class NoteMapper:
    def __init__(self, mapping: Dict[int, str], name: str = "custom"):
        self.mapping = mapping
        self.name = name
        self.min_note = min(mapping) if mapping else None
        self.max_note = max(mapping) if mapping else None

    @classmethod
    def from_file(cls, path: str | Path) -> "NoteMapper":
        p = require_file_size(path, MAX_MAPPING_FILE_BYTES, "Mapping JSON")
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and raw.get("schema_version") == 1 and "events" in raw:
            raise ValueError(
                "Selected mapping file is a converted timed song JSON. "
                "Choose a mapping JSON from the mappings folder instead."
            )
        name = raw.get("name", p.stem) if isinstance(raw, dict) else p.stem
        notes = raw.get("notes", raw) if isinstance(raw, dict) else raw
        if not isinstance(notes, dict):
            raise ValueError("Mapping file must be a JSON object of MIDI note strings to keyboard keys.")
        mapping: Dict[int, str] = {}
        for note, key in notes.items():
            if not str(key):
                continue
            try:
                mapping[int(note)] = str(key)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    "Mapping file must use MIDI note numbers as JSON keys. "
                    f"Invalid note key: {note!r}."
                ) from exc
        if not mapping:
            raise ValueError("Mapping file does not contain any usable note mappings.")
        return cls(mapping, name=name)

    def map_note(
        self,
        midi_note: int,
        transpose: int = 0,
        range_handling: RangeHandling = "skip",
    ) -> MapResult:
        note = midi_note + transpose
        if note in self.mapping:
            return MapResult(self.mapping[note], note)
        if range_handling == "octave_shift" and self.min_note is not None and self.max_note is not None:
            shifted = note
            while shifted < self.min_note:
                shifted += 12
            while shifted > self.max_note:
                shifted -= 12
            if shifted in self.mapping:
                return MapResult(self.mapping[shifted], shifted)
        reason = "out_of_range" if self.min_note is not None and (note < self.min_note or note > self.max_note) else "unmapped"
        return MapResult(None, None, reason)

    def map_notes(
        self,
        midi_notes: Iterable[int],
        transpose: int = 0,
        range_handling: RangeHandling = "skip",
    ) -> tuple[list[str], list[int], dict[str, int]]:
        keys: list[str] = []
        mapped_notes: list[int] = []
        skipped = {"unmapped": 0, "out_of_range": 0}
        for note in midi_notes:
            result = self.map_note(note, transpose=transpose, range_handling=range_handling)
            if result.key is None:
                skipped[result.reason or "unmapped"] = skipped.get(result.reason or "unmapped", 0) + 1
                continue
            keys.append(result.key)
            mapped_notes.append(result.mapped_note if result.mapped_note is not None else note)
        return keys, mapped_notes, skipped
