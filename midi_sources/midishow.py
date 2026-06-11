from __future__ import annotations

from urllib.parse import quote_plus
import re

from bs4 import BeautifulSoup

from .base import MidiSearchResult, MidiSourceProvider


class MidiShowProvider(MidiSourceProvider):
    name = "MidiShow"
    base_url = "https://www.midishow.com"
    license_confidence = "manual_check"

    def _title_from_link(self, text: str) -> str:
        title = re.split(r"\s+Uploaded at\s+|\s+GM1\s+|\s+\d[\d,]*\s+downloads\s+", text, maxsplit=1)[0]
        return self._clean_title(title)

    def search(self, query: str) -> list[MidiSearchResult]:
        response = self._get(f"{self.base_url}/en/search/result?q={quote_plus(query)}")
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        results: list[MidiSearchResult] = []
        seen: set[str] = set()
        for link in soup.find_all("a", href=True):
            href = link["href"]
            if "/midi/" not in href or "midi-download" not in href:
                continue
            url = self._absolute(self.base_url, href)
            if url in seen:
                continue
            title = self._title_from_link(link.get_text(" "))
            if not self._is_relevant(query, title, href):
                continue
            seen.add(url)
            results.append(MidiSearchResult(
                title=title,
                source=self.name,
                url=url,
                file_type="midi_page",
                license_confidence=self.license_confidence,
                import_mode="open_in_browser",
            ))
            if len(results) >= 20:
                break
        return sorted(results, key=lambda r: self._rank_key(query, r), reverse=True)
