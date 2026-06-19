from __future__ import annotations

from pathlib import Path
from urllib.parse import quote_plus, urlparse

from bs4 import BeautifulSoup

from .base import MidiSearchResult, MidiSourceProvider


class BitMidiProvider(MidiSourceProvider):
    name = "BitMidi"
    base_url = "https://bitmidi.com"
    license_confidence = "unknown"

    def search(self, query: str) -> list[MidiSearchResult]:
        response = self._get(f"{self.base_url}/search?q={quote_plus(query)}")
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        results: list[MidiSearchResult] = []
        seen: set[str] = set()
        for link in soup.find_all("a", href=True):
            href = link["href"]
            text = self._clean_title(link.get_text(" "))
            if not text:
                continue
            href_path = urlparse(href).path.lower()
            text_lower = text.lower()
            is_direct = href_path.endswith((".mid", ".midi"))
            is_result_page = text_lower.endswith((".mid", ".midi")) and href_path.startswith("/")
            if is_direct or is_result_page:
                url = self._absolute(self.base_url, href)
                if url in seen:
                    continue
                seen.add(url)
                results.append(MidiSearchResult(
                    title=text,
                    source=self.name,
                    url=url,
                    file_type="midi" if is_direct else "page",
                    license_confidence=self.license_confidence,
                    import_mode="direct_download",
                ))
            if len(results) >= 20:
                break
        return sorted(results, key=lambda result: self._rank_key(query, result), reverse=True)

    def download(self, result: MidiSearchResult, output_dir: str | Path) -> Path:
        if urlparse(result.url).path.lower().endswith((".mid", ".midi")):
            return self._download_url(result.url, result.title, output_dir)
        response = self._get(result.url)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        for link in soup.find_all("a", href=True):
            href = link["href"]
            if href.lower().endswith((".mid", ".midi")):
                return self._download_url(self._absolute(result.url, href), result.title, output_dir)
        raise RuntimeError("No direct MIDI link was found on the BitMidi result page.")
