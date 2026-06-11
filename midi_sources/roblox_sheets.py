from __future__ import annotations

from urllib.parse import quote_plus
import re

from bs4 import BeautifulSoup

from .base import MidiSearchResult, MidiSourceProvider


class SlugSheetProvider(MidiSourceProvider):
    base_url = ""
    search_url = ""
    sheet_prefix = "/sheets/"
    file_type = "roblox_sheet_page"
    license_confidence = "manual_check"

    def _slug(self, query: str) -> str:
        return re.sub(r"[^a-z0-9]+", "-", query.lower()).strip("-")

    def _direct_slug_result(self, query: str) -> MidiSearchResult | None:
        slug = self._slug(query)
        if not slug:
            return None
        return MidiSearchResult(
            title=f"{query.title()} Roblox Piano Sheet",
            source=self.name,
            url=self._absolute(self.base_url, f"{self.sheet_prefix}{slug}"),
            file_type=self.file_type,
            license_confidence=self.license_confidence,
            import_mode="open_in_browser",
        )

    def search(self, query: str) -> list[MidiSearchResult]:
        results: list[MidiSearchResult] = []
        direct = self._direct_slug_result(query)
        if direct:
            results.append(direct)
        if not self.search_url:
            return results
        try:
            response = self._get(self.search_url.format(query=quote_plus(query)))
            response.raise_for_status()
        except Exception:
            return results
        soup = BeautifulSoup(response.text, "html.parser")
        seen = {r.url for r in results}
        for link in soup.find_all("a", href=True):
            href = link["href"]
            if self.sheet_prefix not in href:
                continue
            title = self._clean_title(link.get_text(" "))
            if not title or not self._is_relevant(query, title, href):
                continue
            url = self._absolute(self.base_url, href)
            if url in seen:
                continue
            seen.add(url)
            results.append(MidiSearchResult(
                title=title,
                source=self.name,
                url=url,
                file_type=self.file_type,
                license_confidence=self.license_confidence,
                import_mode="open_in_browser",
            ))
            if len(results) >= 10:
                break
        return sorted(results, key=lambda r: self._rank_key(query, r), reverse=True)


class RobloxPianoSheetProvider(SlugSheetProvider):
    name = "RobloxPianoSheet"
    base_url = "https://robloxpianosheet.com"
    search_url = "https://robloxpianosheet.com/?s={query}"


class VPSheetProvider(SlugSheetProvider):
    name = "VPsheet"
    base_url = "https://vpsheet.com"
    search_url = "https://vpsheet.com/search?q={query}"
    sheet_prefix = "/sheet/"
