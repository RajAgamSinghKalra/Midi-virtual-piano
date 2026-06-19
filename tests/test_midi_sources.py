from __future__ import annotations

import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path

from autoplayer_core import Config
from midi_sources.base import ManualDownloadRequired, MidiSourceProvider
from midi_sources.bitmidi import BitMidiProvider
from midi_sources.hamienet import HamieNetProvider
from midi_sources.mutopia import MutopiaProvider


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

    def test_download_url_turns_html_interstitial_into_manual_fallback(self):
        class HtmlResponse(_Response):
            content = b"<html><body>Use the provider download page</body></html>"
            headers = {"content-type": "text/html; charset=UTF-8"}
            url = "https://example.com/song.mid"

        class Provider(_Provider):
            def _get(self, url, *, stream=False):
                return HtmlResponse()

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ManualDownloadRequired, "web page"):
                Provider()._download_url("https://example.com/song.mid", "Song", tmp)
            self.assertEqual(list(Path(tmp).glob("*")), [])

    def test_download_url_revalidates_redirect_host(self):
        class RedirectResponse(_Response):
            headers = {"content-type": "audio/midi"}
            url = "https://bad.example/song.mid"

        class Provider(_Provider):
            base_url = "https://good.example"

            def _get(self, url, *, stream=False):
                return RedirectResponse()

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "does not match"):
                Provider()._download_url("https://good.example/song.mid", "Song", tmp)
            self.assertEqual(list(Path(tmp).glob("*")), [])

    def test_hamienet_credit_page_has_actionable_manual_fallback(self):
        class CreditResponse(_Response):
            content = b"<html>It seems you have already used up your credits. RESET YOUR CREDIT</html>"
            headers = {"content-type": "text/html; charset=UTF-8"}
            url = "https://www.hamienet.com/45191_song.mid"

        class Provider(HamieNetProvider):
            def _get(self, url, *, stream=False):
                return CreditResponse()

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ManualDownloadRequired, "credit limit") as raised:
                Provider()._download_url("https://www.hamienet.com/45191_song.mid", "Song", tmp)
            self.assertEqual(raised.exception.action_url, CreditResponse.url)
            self.assertEqual(raised.exception.action_label, "Reset HamieNET credits")
            self.assertEqual(list(Path(tmp).glob("*")), [])

    def test_hamienet_does_not_expose_untrusted_reset_url(self):
        class CreditResponse(_Response):
            headers = {"content-type": "text/html; charset=UTF-8"}
            url = "https://attacker.example/reset"

        error = HamieNetProvider()._invalid_download_error(
            CreditResponse(),
            b"<html>It seems you have already used up your credits. Reset your credit.</html>",
        )

        self.assertIsInstance(error, ManualDownloadRequired)
        self.assertIsNone(error.action_url)

    def test_provider_sessions_are_private_and_ephemeral(self):
        first = _Provider()
        second = _Provider()

        self.assertIsNot(first._session, second._session)
        self.assertIsNot(first._session.cookies, second._session.cookies)
        self.assertEqual(len(first._session.cookies), 0)
        self.assertEqual(len(second._session.cookies), 0)

    def test_config_has_no_provider_credentials_or_cookie_fields(self):
        keys = {key.casefold() for key in asdict(Config())}
        forbidden = ("cookie", "password", "credential", "token", "hamienet_account")

        self.assertFalse(any(fragment in key for key in keys for fragment in forbidden))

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

    def test_bitmidi_current_slug_results_are_detected(self):
        class Provider(BitMidiProvider):
            def _get(self, url, *, stream=False):
                class Response:
                    text = '<a href="/fur-elise-mid">Fur Elise.mid</a><a href="/search?q=fur">Next</a>'

                    def raise_for_status(self):
                        pass

                return Response()

        results = Provider().search("fur elise")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].url, "https://bitmidi.com/fur-elise-mid")
        self.assertEqual(results[0].import_mode, "direct_download")

    def test_mutopia_uses_piece_table_text_for_relevance(self):
        class Provider(MutopiaProvider):
            def _get(self, url, *, stream=False):
                class Response:
                    text = '''
                    <table class="table-bordered result-table">
                      <tr><td>Sonata by L. V. Beethoven for Piano</td></tr>
                      <tr><td>Download: <a href="https://www.mutopiaproject.org/ftp/song.mid">.mid file</a></td></tr>
                    </table>
                    '''

                    def raise_for_status(self):
                        pass

                return Response()

        results = Provider().search("beethoven")
        self.assertEqual(len(results), 1)
        self.assertIn("Beethoven", results[0].title)
        self.assertEqual(results[0].url, "https://www.mutopiaproject.org/ftp/song.mid")


if __name__ == "__main__":
    unittest.main()
