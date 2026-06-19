# Midi Virtual Piano

Midi Virtual Piano is a Windows desktop tool for playing Roblox/Virtual Piano keyboard sheets. It supports the original `.txt` sheet workflow from VP Autoplayer and a newer MIDI workflow that converts MIDI files into timestamped keyboard events.

This project is a fork of [DayLime/VP-Autoplayer](https://github.com/DayLime/VP-Autoplayer). The upstream project is MIT-licensed; this fork preserves the MIT license and upstream attribution while adding the MIDI workflow, PySide6 UI, release hardening, and security/privacy documentation.

The current app uses a PySide6 / Qt interface with a left sidebar. MIDI is the default home page; the classic text-sheet player and settings are separated into their own pages so the main workflow stays simple.

The app does not send MIDI to Roblox. MIDI is only an import format. Playback still uses normal simulated keyboard presses such as `q`, `w`, `e`, `a`, `s`, and chords.

## Security And Privacy

Midi Virtual Piano has legitimate keyboard-automation capabilities, so the safety boundary is explicit:

- Keyboard input is sent only after you press Play or use the configured hotkey, and playback requires a live selected target window.
- Hotkeys use the Windows `RegisterHotKey` API instead of a low-level keyboard listener.
- The app does not collect telemetry, credentials, browser cookies, tokens, Roblox account data, or private files.
- Search/import uses normal HTTPS requests to supported providers. Manual providers open in your browser.
- Direct MIDI imports are limited by file size, provider host, HTTPS URL, and MIDI header validation.
- Downloaded files are never executed.
- Saved-song delete/rename operations are limited to the configured saved-song library.
- No login, paywall, CAPTCHA, DRM, subscription, or YouTube download bypassing is included or allowed.

See `SECURITY.md`, `PRIVACY.md`, and `docs/FALSE_POSITIVE_GUIDE.md` before publishing or installing builds from a fork.

## Sheet Mode

The original VP Autoplayer `.txt` sheet mode still works:

1. Select a folder containing `.txt` song sheets.
2. Pick a sheet from the dropdown.
3. Set BPM, subdivision, humanise, hold, target window, and hotkey.
4. Press the floating play button or the configured hotkey.

Sheet mode uses the global BPM/subdivision controls and optional per-sheet `#META` headers:

```text
#META {"bpm": 100, "subdiv": 4, "note": "Transposed -1"}
[A F G] r r u o | s d f | o f f f d x
```

## MIDI Mode

MIDI mode handles songs with variable timing and tempo changes:

```text
MIDI file
-> parse notes, durations, and tempo map
-> map MIDI notes to Roblox keyboard keys
-> save timestamped JSON
-> play JSON with normal keyboard presses
```

Use the `MIDI` page:

1. Click `Search Internet`, `Import MIDI File`, or `Open Saved Songs` to choose a song.
2. For newly imported MIDI files, pick a conversion preset: `Balanced`, `Melody`, `Full`, or `Custom`.
3. Click `Convert`.
4. Use the bottom playback bar to `Play`, pause, stop, or seek.

Converted songs are saved as timestamped JSON under your configured saved-songs folder. In packaged builds the default is:

```text
%LOCALAPPDATA%\Midi-virtual-piano\songs\converted
```

If a downloaded MIDI or converted song has the same name as an existing file, the app keeps both files by adding suffixes such as ` (1)`, ` (2)`, and so on.

Use `Save Song` in the bottom playback bar to save a renamed library copy of the current converted song. The `Library` page shows saved songs in a sortable table with favorite, title, length, event count, note count, source, saved/modified date, and filename. Star important songs so they stay easy to find when several songs have similar names.

Bundled/example songs are protected from deletion. Copy one to `My Library` before renaming or deleting it. If the app finds old app-folder songs outside your configured save folder, the Library page shows a non-popup banner with a `Copy All To Library` action.

The bottom playback bar stays visible across pages and shows the current song, source/status text, play/pause/stop controls, humanizer state, playback speed, progress, elapsed time, and `Save Song`.

## MIDI Humanizer And Playback Speed

The `Humanizer` page adds playback-only variation to converted MIDI songs. It never edits the converted JSON. The master intensity controls bounded timing, hold, chord-spread, phrase-drift, and optional adjacent-key mistakes; each effect can be disabled independently. Lower values are intentionally subtle, while the upper end rises sharply and `100%` is deliberately chaotic and barely recognizable. Humanization is off by default.

Use `Subtle`, `Natural`, or `Loose` as starting points, or use `Custom`. `Repeat the same performance` keeps one random seed so the same variation is reproduced after seeking or restarting. Without it, each Play creates a new performance.

The footer speed control ranges from `0.50x` to `2.00x` and changes speed without restarting or jumping. During active MIDI playback:

- `Up Arrow` increases speed by 5%.
- `Down Arrow` decreases speed by 5%.
- `Right Arrow` skips to the next timed event.
- Holding `F1` temporarily plays the selected alternate saved song; releasing it resumes the original song at the captured position.

These shortcuts are remappable under `Settings > Playback`. Arrow and alternate-song shortcuts are registered only while a timed MIDI song is active. Automatic skipping for long silent gaps is available on the Humanizer page and is disabled by default.

## Timestamped JSON Format

Converted songs use schema version 1:

```json
{
  "schema_version": 1,
  "title": "Song Title",
  "source": "local_midi",
  "created_by": "Midi Virtual Piano MIDI Converter",
  "mapping_name": "default_virtual_piano",
  "events": [
    {
      "time": 0.0,
      "keys": ["a", "s", "d"],
      "duration": 0.18,
      "midi_notes": [60, 64, 67]
    }
  ]
}
```

Playback uses absolute event times with `time.monotonic()`, so MIDI tempo changes and expressive timing are preserved instead of being forced into one global BPM.

The timed player schedules key presses and releases independently. This matters for MIDI files because notes can overlap, sustain across later notes, or repeat before a previous sustain would naturally end.

The converter also applies a Roblox-friendly arranger by default. Dense concert-piano MIDIs can contain thousands of notes and more simultaneous/overlapping material than a keyboard-driven Roblox piano can reproduce cleanly. The `auto` arrangement keeps normal songs balanced and switches very dense MIDIs toward the melody line.

## Mapping Files

Mappings live in `mappings/`. Select or edit mappings from `Settings > Mapping`; the MIDI home page only shows the current mapping name to avoid confusing mapping JSON files with converted song JSON files. The settings page shows the mapping name, full path, and quick actions to change, edit, or open the mapping folder. The default mapping is:

```text
mappings/default_virtual_piano.json
```

Mapping files can be either a direct object:

```json
{
  "60": "a",
  "61": "w",
  "62": "s"
}
```

Or an object with metadata:

```json
{
  "name": "my_mapping",
  "notes": {
    "60": "a",
    "61": "w",
    "62": "s"
  }
}
```

If a MIDI note is not mapped, conversion skips it and reports the skipped count instead of crashing.

## Conversion Options

The MIDI page exposes simple presets first:

- `Balanced`: default Roblox-friendly conversion.
- `Melody`: keeps dense songs focused on the recognizable lead line.
- `Full`: keeps more MIDI material for simpler files.
- `Custom`: reveals advanced per-song controls.

The `Custom` preset includes:

- `Transpose`: semitones to move MIDI notes before mapping.
- `Min Dur`: minimum key hold duration in seconds.
- `Merge`: threshold in seconds for merging near-simultaneous notes into chords.
- `Max Keys`: maximum simultaneous keys in one chord event.
- `skip` / `octave_shift`: either skip out-of-range notes or shift by octaves into the playable mapping range. `octave_shift` is the default.
- `Arrange`: `auto`, `balanced`, `melody`, or `full`. Use `melody` for very dense MIDIs and `full` only for simple files.
- `Instrument`: `auto`, `piano`, or `all`. `auto` prefers piano/electric-piano/keyboard tracks when the MIDI exposes track names or General MIDI programs.
- `Max Dur`: caps how long converted key holds last, which avoids muddy sustained overlap in Roblox.
- `Hold`: scales MIDI note lengths before the max-duration cap.
- `No drums`: ignore MIDI percussion channel 10 by default.
- `Track`: optional zero-based MIDI track index.

Raw MIDI timing is preserved by default.

Shifted notes such as `Q`, `!`, and `@` are sent with Shift only at key-down time. Shift is released immediately after the base key is pressed, so following lowercase notes are not accidentally shifted.

## MIDI Finder

Open the `Search` page to search/import from provider modules. Direct providers show an `Import` action; manual providers show an `Open` action and launch the provider page in your browser.

Implemented direct providers:

- HamieNET: public MIDI pages where direct MIDI links are exposed, marked `manual_check`.
- Mutopia Project: direct MIDI links where found, marked `clean`.
- BitMidi: direct import where a MIDI link is found, marked `unknown`.

Browser/manual providers:

- MidiShow
- RobloxPianoSheet
- VPsheet
- PlayPianoSheets
- Web MIDI Search
- Kunst der Fuge
- MidiWorld
- VGMusic
- MidiShrine
- Kenzie Smith Piano
- MuseScore
- IMSLP
- Classical Archives

Browser/manual providers open a search page. The app does not bypass logins, subscriptions, captchas, DRM, paywalls, or download restrictions.

Only download/import MIDI files you have rights to use.

## Settings And Themes

Settings are saved in stable user data for packaged builds:

```text
%LOCALAPPDATA%\Midi-virtual-piano\vp_autoplayer.json
```

When running from source, settings stay in the project folder for development. The app remembers the target window, playback and alternate-song shortcuts, auto-pause, humanizer profile, playback speed, always-on-top setting, selected theme, mapping, conversion defaults, enabled providers, Search filters/query/sort, Library filters/sort, favorite songs, configured saved-songs folder, and last window geometry.

The repository includes `vp_autoplayer.example.json` for reference. A real `vp_autoplayer.json` is local runtime state and should not be committed.

`Settings > Storage` lets you change the saved-songs folder, open the saved songs folder, open the app data folder, return to the default location, and reset the window layout. Missing `converted` and `imported` folders are created automatically.

Built-in themes include System, Dark, Light, GitHub Dark, GitHub Light, VS Code Dark, Amazon Kiro, Dracula, One Dark Pro, Monokai Pro, Nord, Catppuccin Mocha, Tokyo Night, Discord, and Solarized Dark.

## Requirements

- Windows 10 or later
- Python 3.11+ for development
- Runtime dependencies in `requirements.txt`

Development install:

```powershell
py -3.11 -m pip install -r requirements.txt
```

Run from source:

```powershell
py -3.11 gui.py
```

Build a Windows release:

```powershell
.\scripts\build_release.ps1
```

The build script runs the unit tests, strips Anaconda/Conda paths that can conflict with Qt DLLs, builds with `gui.spec`, includes runtime resources such as `mappings`, `Sheets`, icons, and docs, then writes:

```text
build\release\Midi-virtual-piano\MidiVirtualPiano.exe
build\Midi-virtual-piano-release.zip
build\SHA256SUMS.txt
```

Do not commit generated EXE/ZIP files to the source tree. Publish them through GitHub Releases from a tagged commit. Unsigned development releases must be clearly labeled and published with `SHA256SUMS.txt`; Authenticode-signed, timestamped releases are preferred once a signing certificate is available.

## Tests

Tests do not require Roblox:

```powershell
$env:QT_QPA_PLATFORM='offscreen'
$env:VP_AUTOPLAYER_DISABLE_HOTKEYS='1'
py -3.11 -m unittest discover -s tests
```

## Notes

Roblox experiences may have rules about macros, automation, or autoplayers. You are responsible for following the rules of the specific Roblox experience you use.

Midi Virtual Piano is not affiliated with Roblox, VirtualPiano.net, DayLime/VP-Autoplayer, or any MIDI provider.
