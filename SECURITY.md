# Security Policy

Midi Virtual Piano is a local Windows desktop app that can send simulated keyboard input after the user starts playback. It does not include telemetry, remote control, auto-update code, credential collection, or background services.

## Antivirus False Positives

Midi Virtual Piano has legitimate automation features: it can inspect window titles, register a global hotkey, and send keyboard input to the selected target window after the user starts playback. Unsigned Python/PyInstaller builds that automate keyboard input may be flagged by heuristic antivirus engines even when the source is benign.

Binary releases should be built from a clean GitHub Actions checkout, published with SHA256 hashes, and attached to GitHub Releases only. Unsigned development builds must be clearly labeled because they may be treated more suspiciously by antivirus software. Authenticode-signed, timestamped releases are preferred once a signing certificate is available.

This project must not add obfuscation, packers, hidden startup behavior, persistence, telemetry, remote command execution, or antivirus-evasion logic. False-positive reports should be handled through transparent vendor submission with the release artifact and hash.

## What The App Is Allowed To Do

- Read local `.txt`, `.mid`, `.midi`, mapping JSON, and timed-song JSON files selected by the user or stored in the configured library.
- Search supported MIDI/source websites with normal HTTPS requests when the user clicks Search.
- Download direct MIDI files only from HTTPS provider URLs that match the provider host.
- Send keyboard presses only when the user starts playback and a live target window is selected.
- Register the configured global hotkey through the Windows `RegisterHotKey` API when hotkeys are enabled.
- Store settings and saved songs locally under the configured app data/library folders.

## What The App Must Not Do

- Execute downloaded files or arbitrary commands.
- Collect Roblox credentials, browser cookies, tokens, passwords, or private files.
- Send telemetry or hidden analytics.
- Bypass logins, paywalls, captchas, DRM, subscriptions, or download restrictions.
- Delete files outside the configured saved-song library.

## Reporting Vulnerabilities

If you find a security issue, please open a GitHub security advisory if available, or open an issue with a minimal description that does not include private files, credentials, or copyrighted material. Include:

- App version or commit hash.
- Windows version.
- Steps to reproduce using a small test file when possible.
- Expected behavior and actual behavior.

Please do not post credentials, browser data, Roblox account information, or private MIDI/sheet files in public issues.
