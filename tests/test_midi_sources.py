from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from midi_sources.base import MidiSourceProvider
from midi_sources.hamienet import HamieNetProvider


class _Response:
    content = b"MThd\x00\x00\x00\x06\x00\x00\x00\x01\x00`MTrk\x00\x00\x00\x04\x00\xff/\x00"

    def raise_for_status(self) -> None:
        pass

    def iter_content(self, chunk_size=65536):
        yield self.content


class _Provider(MidiSourceProvider):
    def search(self, query: str):
        return []

    def _get(self, url: str, *, stream: bool = False):
        return _Response()


class MidiSourceDownloadTests(unittest.TestCase):
    def test_download_url_does_not_overwrite_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Song.mid").write_bytes(b"old")

            path = _Provider()._download_url("https://example.com/song.mid", "Song", root)

            self.assertEqual(path.name, "Song (1).mid")
            self.assertEqual((root / "Song.mid").read_bytes(), b"old")
            self.assertTrue(path.read_bytes().startswith(b"MThd"))

    def test_download_url_rejects_non_https_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "https"):
                _Provider()._download_url("http://example.com/song.mid", "Song", tmp)

    def test_download_url_rejects_provider_host_mismatch(self):
        class Provider(_Provider):
            base_url = "https://good.example"

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "does not match"):
                Provider()._download_url("https://bad.example/song.mid", "Song", tmp)

    def test_download_url_rejects_invalid_midi_header(self):
        class BadResponse(_Response):
            content = b"not midi"

        class Provider(_Provider):
            def _get(self, url, *, stream=False):
                return BadResponse()

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "MIDI"):
                Provider()._download_url("https://example.com/song.mid", "Song", tmp)
            self.assertEqual(list(Path(tmp).glob("*")), [])

    def test_download_url_rejects_unparseable_midi_content(self):
        class BadResponse(_Response):
            content = b"MThd"

        class Provider(_Provider):
            def _get(self, url, *, stream=False):
                return BadResponse()

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(Exception):
                Provider()._download_url("https://example.com/song.mid", "Song", tmp)
            self.assertEqual(list(Path(tmp).glob("*")), [])

    def test_hamienet_result_stats_are_parsed(self):
        stats = HamieNetProvider()._stats_from_result_block(
            "Rush E Added: 03-Jun-2024 From: Guest Snoops: 1,234 times Length: 2:15 no rating"
        )

        self.assertEqual(stats["added"], "03-Jun-2024")
        self.assertEqual(stats["uploader"], "Guest")
        self.assertEqual(stats["snoops"], 1234)
        self.assertEqual(stats["length"], "2:15")
        self.assertEqual(stats["length_seconds"], 135)
        self.assertEqual(stats["rating"], "no rating")


if __name__ == "__main__":
    unittest.main()
