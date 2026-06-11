from __future__ import annotations

from pathlib import Path
from urllib.parse import quote_plus

from bs4 import BeautifulSoup

from .base import MidiSearchResult, MidiSourceProvider


class MutopiaProvider(MidiSourceProvider):
    name = "Mutopia Project"
    base_url = "https://www.mutopiaproject.org"
    license_confidence = "clean"

    def search(self, query: str) -> list[MidiSearchResult]:
        url = f"{self.base_url}/cgibin/make-table.cgi?searchingfor={quote_plus(query)}"
        response = self._get(url)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        results: list[MidiSearchResult] = []
        seen: set[str] = set()
        for link in soup.find_all("a", href=True):
            href = link["href"]
            if not href.lower().endswith((".mid", ".midi")):
                continue
            midi_url = self._absolute(self.base_url, href)
            if midi_url in seen:
                continue
            seen.add(midi_url)
            row_text = self._clean_title(link.find_parent().get_text(" ") if link.find_parent() else link.get_text(" "))
            if not self._is_relevant(query, row_text, midi_url):
                continue
            results.append(MidiSearchResult(
                title=row_text or Path(href).stem,
                source=self.name,
                url=midi_url,
                file_type="midi",
                license_confidence=self.license_confidence,
                import_mode="direct_download",
            ))
            if len(results) >= 20:
                break
        return results

    def download(self, result: MidiSearchResult, output_dir: str | Path) -> Path:
        return self._download_url(result.url, result.title, output_dir)
