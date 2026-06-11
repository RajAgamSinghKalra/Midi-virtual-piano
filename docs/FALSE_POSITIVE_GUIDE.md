# Antivirus False Positive Guide

Midi Virtual Piano is a keyboard automation app. It can register a global hotkey, inspect visible window titles, and send simulated keyboard input after the user starts playback. Those capabilities are legitimate for this app, but they can trigger heuristic antivirus detections, especially for unsigned local PyInstaller builds.

## What The App Does

- Sends keyboard input only after the user starts playback.
- Requires a selected live target window before playback.
- Uses online MIDI/source providers only when the user searches or imports.
- Stores settings and saved songs locally.
- Downloads MIDI files as data and never executes downloaded files.

## What The App Does Not Do

- No telemetry, analytics, crash reporting, or hidden background service.
- No credential, browser-cookie, token, Roblox-account, or private-file collection.
- No auto-update system.
- No arbitrary command execution.
- No login, paywall, CAPTCHA, DRM, subscription, or YouTube bypass.
- No packer, obfuscation, or antivirus-evasion code.

## Verify A Release

Use official GitHub Releases, not random EXE files shared elsewhere.

1. Check the Authenticode signature:

```powershell
Get-AuthenticodeSignature .\MidiVirtualPiano.exe
```

For signed releases, the `Status` should be `Valid`. For unsigned development builds, this will not be valid; use the release tag, source, and SHA256 hash for verification.

2. Check the SHA256 hash:

```powershell
Get-FileHash .\MidiVirtualPiano.exe -Algorithm SHA256
```

Compare the result with `SHA256SUMS.txt` from the same GitHub Release.

3. Compare the release tag to the source:

```powershell
git checkout <release-tag>
```

The release should be produced from the tagged commit by GitHub Actions.

## Report A False Positive

If a release is detected as malware:

1. Do not disinfect/delete immediately if you want to submit the file for review.
2. Record the exact detection name, antivirus product/version, file path, release version, and SHA256 hash.
3. Submit the release ZIP or EXE to the antivirus vendor as a false positive.
4. Include a link to the GitHub source, `SECURITY.md`, `PRIVACY.md`, and the release hash.

For Kaspersky, use their official false-positive submission channel from the Kaspersky support site or application UI. For Microsoft Defender, use the Microsoft Security Intelligence submission portal.

Unsigned development builds are more likely to be flagged. Prefer signed releases for normal use once they are available.
