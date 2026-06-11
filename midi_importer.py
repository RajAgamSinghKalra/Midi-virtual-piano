from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from bisect import bisect_right
import re

import mido

from note_mapper import NoteMapper, RangeHandling
from security_limits import MAX_MIDI_FILE_BYTES, MAX_MIDI_NOTES, require_file_size
from storage_utils import unique_path
from timed_song_schema import save_timed_song


@dataclass
class MidiNote:
    note: int
    start: float
    duration: float
    channel: int | None = None
    velocity: int = 0


@dataclass
class ConversionOptions:
    transpose: int = 0
    min_note_duration: float = 0.04
    max_note_duration: float = 0.35
    hold_scale: float = 0.55
    chord_merge_threshold: float = 0.03
    max_simultaneous_keys: int = 6
    ignore_percussion: bool = True
    instrument_filter: Literal["auto", "piano", "all"] = "auto"
    range_handling: RangeHandling = "octave_shift"
    selected_track: int | None = None
    quantize_seconds: float | None = None
    trim_leading_silence: bool = True
    arrangement: Literal["auto", "balanced", "melody", "full"] = "auto"
    dedupe_threshold: float = 0.012


@dataclass
class ConversionSummary:
    total_notes: int = 0
    converted_notes: int = 0
    skipped_notes: int = 0
    unmapped_notes: int = 0
    out_of_range_notes: int = 0
    trimmed_notes: int = 0
    events: int = 0
    song_length_seconds: float = 0.0
    tempo_changes: int = 0
    deduped_notes: int = 0
    arrangement: str = "auto"
    selected_tracks: str = ""
    output_path: str = ""


def slugify(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._ -]+", "", value).strip().replace(" ", "_")
    return value or "converted_song"


def _track_messages_with_ticks(track) -> list[tuple[int, Any]]:
    tick = 0
    out = []
    for msg in track:
        tick += msg.time
        out.append((tick, msg))
    return out


def _tempo_segments(midi: mido.MidiFile) -> tuple[list[tuple[int, float, int]], int]:
    tempo_events: list[tuple[int, int]] = []
    for track in midi.tracks:
        for tick, msg in _track_messages_with_ticks(track):
            if msg.type == "set_tempo":
                tempo_events.append((tick, msg.tempo))
    tempo_events.sort(key=lambda item: item[0])

    segments: list[tuple[int, float, int]] = [(0, 0.0, 500000)]
    current_tick = 0
    current_seconds = 0.0
    current_tempo = 500000
    for tick, tempo in tempo_events:
        if tick > current_tick:
            current_seconds += mido.tick2second(tick - current_tick, midi.ticks_per_beat, current_tempo)
            current_tick = tick
        current_tempo = tempo
        if segments and segments[-1][0] == tick:
            segments[-1] = (tick, current_seconds, current_tempo)
        else:
            segments.append((tick, current_seconds, current_tempo))
    return segments, len(tempo_events)


def _tick_to_second(tick: int, segments: list[tuple[int, float, int]], ticks_per_beat: int) -> float:
    starts = [segment[0] for segment in segments]
    idx = max(0, bisect_right(starts, tick) - 1)
    start_tick, start_seconds, tempo = segments[idx]
    return start_seconds + mido.tick2second(tick - start_tick, ticks_per_beat, tempo)


@dataclass
class TrackInfo:
    index: int
    note_count: int
    channels: set[int]
    programs: set[int]
    names: list[str]


PIANO_NAME_RE = re.compile(r"\b(piano|keyboard|keys|rh|lh)\b", re.IGNORECASE)


def _track_infos(midi: mido.MidiFile) -> tuple[list[TrackInfo], dict[int, set[int]]]:
    infos: list[TrackInfo] = []
    channel_programs: dict[int, set[int]] = {}
    for track_index, track in enumerate(midi.tracks):
        note_count = 0
        channels: set[int] = set()
        programs: set[int] = set()
        names: list[str] = []
        for _tick, msg in _track_messages_with_ticks(track):
            if msg.type in ("track_name", "instrument_name"):
                name = str(getattr(msg, "name", "") or getattr(msg, "text", "")).strip()
                if name:
                    names.append(name)
            elif msg.type == "program_change":
                channel = getattr(msg, "channel", None)
                programs.add(msg.program)
                if channel is not None:
                    channel_programs.setdefault(channel, set()).add(msg.program)
            elif msg.type == "note_on" and getattr(msg, "velocity", 0) > 0:
                note_count += 1
                channel = getattr(msg, "channel", None)
                if channel is not None:
                    channels.add(channel)
        infos.append(TrackInfo(track_index, note_count, channels, programs, names))
    return infos, channel_programs


def _is_piano_track(info: TrackInfo, channel_programs: dict[int, set[int]]) -> bool:
    if any(PIANO_NAME_RE.search(name) for name in info.names):
        return True
    programs = set(info.programs)
    for channel in info.channels:
        programs.update(channel_programs.get(channel, set()))
    return any(0 <= program <= 7 for program in programs)


def describe_midi_tracks(path: str | Path) -> list[dict[str, Any]]:
    midi = mido.MidiFile(path)
    infos, channel_programs = _track_infos(midi)
    out: list[dict[str, Any]] = []
    for info in infos:
        programs = set(info.programs)
        for channel in info.channels:
            programs.update(channel_programs.get(channel, set()))
        name = " / ".join(info.names) if info.names else f"Track {info.index}"
        out.append({
            "index": info.index,
            "name": name,
            "note_count": info.note_count,
            "channels": sorted(info.channels),
            "programs": sorted(programs),
            "is_piano": _is_piano_track(info, channel_programs),
        })
    return out


def _selected_track_indexes(midi: mido.MidiFile, opts: ConversionOptions) -> list[int]:
    if opts.selected_track is not None:
        if opts.selected_track < 0 or opts.selected_track >= len(midi.tracks):
            raise ValueError(f"Track {opts.selected_track} does not exist in this MIDI file.")
        return [opts.selected_track]
    infos, channel_programs = _track_infos(midi)
    note_tracks = [info for info in infos if info.note_count > 0]
    if opts.instrument_filter == "all":
        return [info.index for info in note_tracks]
    piano_tracks = [info.index for info in note_tracks if _is_piano_track(info, channel_programs)]
    return piano_tracks or [info.index for info in note_tracks]


SHIFT_KEY_BASE = {
    "!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6",
    "&": "7", "*": "8", "(": "9", ")": "0", "_": "-", "+": "=",
    "{": "[", "}": "]", ":": ";", '"': "'", "<": ",", ">": ".", "?": "/",
}


def _physical_key(key: str) -> str:
    if key in SHIFT_KEY_BASE:
        return SHIFT_KEY_BASE[key]
    if len(key) == 1 and key.isupper():
        return key.lower()
    return key


def parse_midi_notes(path: str | Path, options: ConversionOptions | None = None) -> tuple[list[MidiNote], int, float, list[int]]:
    opts = options or ConversionOptions()
    midi_path = require_file_size(path, MAX_MIDI_FILE_BYTES, "MIDI file")
    midi = mido.MidiFile(midi_path)
    segments, tempo_changes = _tempo_segments(midi)
    active: dict[tuple[int, int | None, int], list[tuple[float, int]]] = {}
    notes: list[MidiNote] = []
    track_indexes = _selected_track_indexes(midi, opts)

    for track_index in track_indexes:
        for abs_tick, msg in _track_messages_with_ticks(midi.tracks[track_index]):
            if msg.type == "set_tempo":
                continue
            if not msg.type.startswith("note_"):
                continue
            channel = getattr(msg, "channel", None)
            if opts.ignore_percussion and channel == 9:
                continue
            abs_seconds = _tick_to_second(abs_tick, segments, midi.ticks_per_beat)
            key = (track_index, channel, msg.note)
            if msg.type == "note_on" and getattr(msg, "velocity", 0) > 0:
                active.setdefault(key, []).append((abs_seconds, msg.velocity))
            elif msg.type in ("note_off", "note_on") and key in active and active[key]:
                start, velocity = active[key].pop(0)
                duration = max(opts.min_note_duration, abs_seconds - start)
                notes.append(MidiNote(msg.note, start, duration, channel=channel, velocity=velocity))
                if len(notes) > MAX_MIDI_NOTES:
                    raise ValueError(f"MIDI file contains too many notes. Limit: {MAX_MIDI_NOTES:,}.")

    song_length = max((n.start + n.duration for n in notes), default=0.0)
    return sorted(notes, key=lambda n: (n.start, n.note)), tempo_changes, song_length, track_indexes


def _dedupe_notes(notes: list[MidiNote], threshold: float) -> tuple[list[MidiNote], int]:
    if threshold <= 0:
        return notes, 0
    out: list[MidiNote] = []
    skipped = 0
    for note in sorted(notes, key=lambda n: (n.start, n.note, -n.duration, -n.velocity)):
        duplicate_index = None
        for idx in range(len(out) - 1, -1, -1):
            existing = out[idx]
            if note.start - existing.start > threshold:
                break
            if existing.note == note.note and abs(existing.start - note.start) <= threshold:
                duplicate_index = idx
                break
        if duplicate_index is None:
            out.append(note)
            continue
        skipped += 1
        existing = out[duplicate_index]
        if note.velocity > existing.velocity or note.duration > existing.duration:
            out[duplicate_index] = note
    return sorted(out, key=lambda n: (n.start, n.note)), skipped


def _cap_duration(duration: float, opts: ConversionOptions) -> float:
    scaled = max(opts.min_note_duration, duration * max(0.05, opts.hold_scale))
    return min(scaled, max(opts.min_note_duration, opts.max_note_duration))


def _select_arranged_group(group: list[MidiNote], opts: ConversionOptions) -> tuple[list[MidiNote], int]:
    if opts.arrangement == "full" or len(group) <= opts.max_simultaneous_keys:
        return group[:opts.max_simultaneous_keys], max(0, len(group) - opts.max_simultaneous_keys)
    if opts.arrangement == "melody":
        keep = sorted(group, key=lambda n: (n.note, n.velocity, n.duration), reverse=True)[:opts.max_simultaneous_keys]
        return sorted(keep, key=lambda n: n.note), len(group) - len(keep)

    max_keys = max(1, opts.max_simultaneous_keys)
    sorted_group = sorted(group, key=lambda n: n.note)
    keep: list[MidiNote] = []
    if max_keys >= 2 and sorted_group:
        keep.append(sorted_group[0])
    melody_slots = max_keys - len(keep)
    keep.extend(sorted(sorted_group, key=lambda n: (n.note, n.velocity, n.duration), reverse=True)[:melody_slots])
    unique: dict[tuple[int, float], MidiNote] = {}
    for note in keep:
        unique[(note.note, note.start)] = note
    selected = sorted(unique.values(), key=lambda n: n.note)
    return selected, len(group) - len(selected)


def _effective_arrangement(notes: list[MidiNote], source_length: float, requested: str) -> str:
    if requested != "auto":
        return requested
    density = len(notes) / max(1.0, source_length)
    return "melody" if density >= 12.0 or len(notes) >= 3000 else "balanced"


def _select_window(notes: list[MidiNote], max_notes: int, mode: str) -> list[MidiNote]:
    if len(notes) <= max_notes or mode == "full":
        return notes[:max_notes]
    ordered = sorted(notes, key=lambda n: n.note)
    if mode == "melody":
        return sorted(ordered[-max(1, min(3, max_notes)):], key=lambda n: n.start)
    keep: list[MidiNote] = []
    if max_notes >= 2:
        keep.append(ordered[0])
    keep.extend(sorted(ordered, key=lambda n: (n.note, n.velocity, n.duration), reverse=True)[: max_notes - len(keep)])
    seen = {(n.note, n.start): n for n in keep}
    return sorted(seen.values(), key=lambda n: n.start)


def _apply_global_arrangement(
    notes: list[MidiNote],
    opts: ConversionOptions,
    source_length: float,
) -> tuple[list[MidiNote], int, str]:
    mode = _effective_arrangement(notes, source_length, opts.arrangement)
    if mode == "full":
        return notes, 0, mode
    window = 0.11 if mode == "melody" else 0.04
    max_window_notes = max(1, min(opts.max_simultaneous_keys, 2 if mode == "melody" else opts.max_simultaneous_keys))
    arranged: list[MidiNote] = []
    dropped = 0
    bucket: list[MidiNote] = []
    bucket_start: float | None = None
    for note in notes:
        if bucket_start is None or note.start - bucket_start <= window:
            bucket.append(note)
            if bucket_start is None:
                bucket_start = note.start
            continue
        selected = _select_window(bucket, max_window_notes, mode)
        arranged.extend(selected)
        dropped += len(bucket) - len(selected)
        bucket = [note]
        bucket_start = note.start
    if bucket:
        selected = _select_window(bucket, max_window_notes, mode)
        arranged.extend(selected)
        dropped += len(bucket) - len(selected)
    return sorted(arranged, key=lambda n: (n.start, n.note)), dropped, mode


def convert_midi_to_timed_song(
    midi_path: str | Path,
    mapping_path: str | Path,
    output_dir: str | Path,
    options: ConversionOptions | None = None,
    title: str | None = None,
    source: str = "local_midi",
) -> tuple[Path, ConversionSummary, dict[str, Any]]:
    opts = options or ConversionOptions()
    mapper = NoteMapper.from_file(mapping_path)
    notes, tempo_changes, source_length, selected_tracks = parse_midi_notes(midi_path, opts)
    summary = ConversionSummary(
        total_notes=len(notes),
        tempo_changes=tempo_changes,
        arrangement=opts.arrangement,
        selected_tracks=",".join(str(track) for track in selected_tracks),
    )
    notes, summary.deduped_notes = _dedupe_notes(notes, opts.dedupe_threshold)
    notes, arranged_out, effective_arrangement = _apply_global_arrangement(notes, opts, source_length)
    opts = replace(opts, arrangement=effective_arrangement)
    summary.trimmed_notes += arranged_out
    summary.arrangement = effective_arrangement

    if opts.quantize_seconds and opts.quantize_seconds > 0:
        q = opts.quantize_seconds
        for n in notes:
            n.start = round(n.start / q) * q
            n.duration = max(opts.min_note_duration, round(n.duration / q) * q)

    groups: list[list[MidiNote]] = []
    for note in notes:
        if not groups or note.start - groups[-1][0].start > opts.chord_merge_threshold:
            groups.append([note])
        else:
            groups[-1].append(note)

    events: list[dict[str, Any]] = []
    for group in groups:
        group = sorted(group, key=lambda n: n.note)
        group, trimmed = _select_arranged_group(group, opts)
        summary.trimmed_notes += trimmed
        by_key: dict[str, tuple[str, int, float, int]] = {}
        for item in group:
            result = mapper.map_note(item.note, transpose=opts.transpose, range_handling=opts.range_handling)
            if result.key is None:
                summary.skipped_notes += 1
                if result.reason == "out_of_range":
                    summary.out_of_range_notes += 1
                else:
                    summary.unmapped_notes += 1
                continue
            duration = _cap_duration(item.duration, opts)
            physical = _physical_key(result.key)
            previous = by_key.get(physical)
            if previous is None or item.velocity > previous[3] or item.note > previous[1] or duration > previous[2]:
                by_key[physical] = (result.key, item.note, duration, item.velocity)
        keys = [v[0] for v in by_key.values()]
        midi_notes = [v[1] for v in by_key.values()]
        durations = [v[2] for v in by_key.values()]
        if not keys:
            continue
        summary.converted_notes += len(keys)
        events.append({
            "time": round(group[0].start, 6),
            "keys": keys,
            "duration": round(max(durations) if durations else opts.min_note_duration, 6),
            "durations": [round(d, 6) for d in durations],
            "midi_notes": midi_notes,
        })

    if opts.trim_leading_silence and events:
        first_time = float(events[0]["time"])
        if first_time > 0:
            for event in events:
                event["time"] = round(max(0.0, float(event["time"]) - first_time), 6)

    summary.events = len(events)
    summary.song_length_seconds = round(max((e["time"] + e.get("duration", 0) for e in events), default=source_length), 3)
    song_title = title or Path(midi_path).stem
    output_path = unique_path(Path(output_dir) / f"{slugify(song_title)}.json")
    summary.output_path = str(output_path)
    data = {
        "schema_version": 1,
        "title": song_title,
        "source": source,
        "created_by": "VP-Autoplayer MIDI Converter",
        "mapping_name": mapper.name,
        "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_file": str(Path(midi_path)),
        "conversion_options": asdict(opts),
        "conversion_summary": asdict(summary),
        "events": events,
    }
    save_timed_song(data, output_path)
    return output_path, summary, data


def summary_as_dict(summary: ConversionSummary) -> dict[str, Any]:
    return asdict(summary)
