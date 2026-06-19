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
        response.encoding = "utf-8"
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
            result_table = link.find_parent("table", class_="result-table")
            piece_text = self._clean_title(result_table.get_text(" ") if result_table else link.parent.get_text(" "))
            title = piece_text.split("Download:", 1)[0].strip() or Path(href).stem
            if not self._is_relevant(query, title, midi_url):
                continue
            results.append(MidiSearchResult(
                title=title,
                source=self.name,
                url=midi_url,
                file_type="midi",
                license_confidence=self.license_confidence,
                import_mode="direct_download",
            ))
            if len(results) >= 20:
                break
        return sorted(results, key=lambda result: self._rank_key(query, result), reverse=True)

    def download(self, result: MidiSearchResult, output_dir: str | Path) -> Path:
        return self._download_url(result.url, result.title, output_dir)
