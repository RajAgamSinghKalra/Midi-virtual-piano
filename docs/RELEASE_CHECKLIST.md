# Release Checklist

Use this checklist before publishing a GitHub Release.

1. Start from a clean checkout of the tagged commit.
2. Confirm no local runtime config or build output is committed:
   - `git status --short`
   - `git ls-files vp_autoplayer.json build dist`
3. Run tests:
   - `QT_QPA_PLATFORM=offscreen`
   - `VP_AUTOPLAYER_DISABLE_HOTKEYS=1`
   - `py -3.11 -m unittest discover -s tests`
4. Run security checks:
   - `py -3.11 -m pip install pip-audit bandit detect-secrets`
   - `py -3.11 -m pip_audit -r requirements.txt`
   - `py -3.11 -m bandit -r . -x tests,build`
   - `detect-secrets scan --all-files`
5. Build release:
   - `.\scripts\build_release.ps1`
   - unsigned development releases are allowed only when release notes clearly say they are unsigned and may trigger antivirus heuristics
   - signed public releases should set `VP_AUTOPLAYER_REQUIRE_SIGNING=1`
   - signed public releases must provide `VP_AUTOPLAYER_SIGN_PFX_BASE64` and `VP_AUTOPLAYER_SIGN_PFX_PASSWORD`
6. Verify artifacts:
   - `build\release\Midi-virtual-piano\MidiVirtualPiano.exe`
   - `build\Midi-virtual-piano-release.zip`
   - `build\SHA256SUMS.txt`
   - `Get-AuthenticodeSignature build\release\Midi-virtual-piano\MidiVirtualPiano.exe`
   - `Get-FileHash build\release\Midi-virtual-piano\MidiVirtualPiano.exe -Algorithm SHA256`
7. Smoke test the EXE in a clean Windows profile or temporary app-data folder:
   - launch without crashing
   - no startup network requests before Search is used
   - no keyboard input before Play is pressed
   - playback refuses blank/stale target windows
   - saved songs stay inside the configured library
8. Release notes for an unsigned development build must include the exact phrase `Unsigned development build`, the SHA256 hash, links to `SECURITY.md` and `docs/FALSE_POSITIVE_GUIDE.md`, a rights-to-use-MIDI note, and the Roblox/macro responsibility warning.
9. If antivirus flags a release artifact, submit the EXE/ZIP and SHA256 hash to the vendor as a false positive. Do not add obfuscation, packers, or antivirus-evasion logic.
10. Optional: scan only the public release artifact with a multi-engine scanner such as VirusTotal and record the result link in release notes. Do not upload private development builds.
11. Upload only release artifacts to GitHub Releases, not to normal source commits.
