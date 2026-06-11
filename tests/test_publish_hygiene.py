from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class PublishHygieneTests(unittest.TestCase):
    def test_runtime_config_is_example_only(self):
        self.assertFalse((ROOT / "vp_autoplayer.json").exists())
        self.assertTrue((ROOT / "vp_autoplayer.example.json").exists())

    def test_gitignore_excludes_local_and_build_artifacts(self):
        text = (ROOT / ".gitignore").read_text(encoding="utf-8")
        for pattern in ("build/", "dist/", "__pycache__/", "vp_autoplayer.json", "*.pfx", "*.exe", "*.zip", "songs/imported/"):
            self.assertIn(pattern, text)

    def test_pyinstaller_spec_does_not_bundle_local_song_library(self):
        text = (ROOT / "gui.spec").read_text(encoding="utf-8")
        self.assertNotIn('"songs"', text)
        self.assertIn('"mappings"', text)

    def test_pyinstaller_spec_uses_public_fork_name(self):
        text = (ROOT / "gui.spec").read_text(encoding="utf-8")
        self.assertIn("name='MidiVirtualPiano'", text)
        self.assertIn("name='Midi-virtual-piano'", text)


if __name__ == "__main__":
    unittest.main()
