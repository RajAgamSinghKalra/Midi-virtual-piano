# Privacy

Midi Virtual Piano is designed to run locally.

## Local Data

The app stores settings such as theme, hotkey, selected mapping, target-window title/handle, provider filters, conversion defaults, favorites, and library folder in a local JSON config file. Packaged builds use:

```text
%LOCALAPPDATA%\Midi-virtual-piano\vp_autoplayer.json
```

Saved converted songs and imported MIDI files are stored in the configured saved-song folder. The default packaged location is:

```text
%LOCALAPPDATA%\Midi-virtual-piano\songs
```

## Network Requests

The app makes network requests only when the user uses Search or Import/Open actions in the MIDI search workflow. Provider requests are normal HTTPS page or MIDI file requests. Manual providers open the selected provider page in the default browser.

## No Telemetry

The app does not send telemetry, analytics, crash reports, credentials, Roblox account information, browser cookies, or private local files to the developer.

## Keyboard Automation

The app can send simulated keyboard input after the user starts playback. It requires a selected live target window before playback.
