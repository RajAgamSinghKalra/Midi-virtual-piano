from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from storage_utils import atomic_write_json, atomic_write_text, require_inside, unique_path


class StorageUtilsTests(unittest.TestCase):
    def test_unique_path_adds_numeric_suffix_before_extension(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "Song.mid"
            first = Path(tmp) / "Song (1).mid"
            base.write_text("base", encoding="utf-8")
            first.write_text("first", encoding="utf-8")

            self.assertEqual(unique_path(base), Path(tmp) / "Song (2).mid")

    def test_atomic_write_text_replaces_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.txt"
            path.write_text("old", encoding="utf-8")

            atomic_write_text(path, "new")

            self.assertEqual(path.read_text(encoding="utf-8"), "new")
            self.assertEqual(list(Path(tmp).glob(".settings.txt.*.tmp")), [])

    def test_atomic_write_text_cleans_temp_file_when_replace_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.txt"

            with patch("storage_utils.os.replace", side_effect=OSError("locked")):
                with self.assertRaises(OSError):
                    atomic_write_text(path, "new")

            self.assertFalse(path.exists())
            self.assertEqual(list(Path(tmp).glob(".settings.txt.*.tmp")), [])

    def test_atomic_write_json_creates_parent_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "settings.json"

            atomic_write_json(path, {"ok": True})

            self.assertTrue(path.exists())
            self.assertIn('"ok": true', path.read_text(encoding="utf-8"))

    def test_require_inside_rejects_outside_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "library"
            outside = Path(tmp) / "outside.json"
            root.mkdir()
            outside.write_text("{}", encoding="utf-8")

            with self.assertRaises(PermissionError):
                require_inside(outside, root, "delete")


if __name__ == "__main__":
    unittest.main()
