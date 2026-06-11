from __future__ import annotations

from urllib.parse import quote_plus
import re

from .base import MidiSearchResult, MidiSourceProvider


class BrowserOnlyProvider(MidiSourceProvider):
    search_url_template = ""
    file_type = "page"
    import_mode = "open_in_browser"

    def search(self, query: str) -> list[MidiSearchResult]:
        if not self.search_url_template:
            return []
        url = self.search_url_template.format(query=quote_plus(query))
        return [MidiSearchResult(
            title=f"Search {self.name} for {query}",
            source=self.name,
            url=url,
            file_type=self.file_type,
            license_confidence=self.license_confidence,
            import_mode=self.import_mode,
        )]


class KunstDerFugeProvider(BrowserOnlyProvider):
    name = "Kunst der Fuge"
    search_url_template = "https://www.kunstderfuge.com/search.php?search={query}"
    license_confidence = "manual_check"


class MidiWorldProvider(BrowserOnlyProvider):
    name = "MidiWorld"
    search_url_template = "https://www.midiworld.com/search/?q={query}"
    license_confidence = "unknown"


class VGMusicProvider(BrowserOnlyProvider):
    name = "VGMusic"
    search_url_template = "https://www.vgmusic.com/search.php?q={query}"
    license_confidence = "manual_check"


class MidiShrineProvider(BrowserOnlyProvider):
    name = "MidiShrine"
    search_url_template = "https://midishrine.com/?s={query}"
    license_confidence = "unknown"


class PlayPianoSheetsProvider(BrowserOnlyProvider):
    name = "PlayPianoSheets"
    search_url_template = "https://playpianosheets.com/search?q={query}"
    license_confidence = "manual_check"

    def search(self, query: str) -> list[MidiSearchResult]:
        slug = re.sub(r"[^a-z0-9]+", "-", query.lower()).strip("-")
        results = []
        if slug:
            results.append(MidiSearchResult(
                title=f"Open PlayPianoSheets sheet: {query}",
                source=self.name,
                url=f"https://playpianosheets.com/sheets/{slug}",
                file_type="roblox_sheet_page",
                license_confidence=self.license_confidence,
                import_mode="open_in_browser",
            ))
        results.extend(super().search(query))
        return results


class WebMidiSearchProvider(BrowserOnlyProvider):
    name = "Web MIDI Search"
    search_url_template = "https://www.google.com/search?q={query}+midi+OR+roblox+piano+sheet"
    license_confidence = "manual_check"


class KenzieSmithPianoProvider(BrowserOnlyProvider):
    name = "Kenzie Smith Piano"
    search_url_template = "https://www.kenziesmithpiano.com/search?q={query}"
    license_confidence = "manual_check"


class MuseScoreProvider(BrowserOnlyProvider):
    name = "MuseScore"
    search_url_template = "https://musescore.com/sheetmusic?text={query}"
    license_confidence = "manual_check"


class IMSLPProvider(BrowserOnlyProvider):
    name = "IMSLP"
    search_url_template = "https://imslp.org/index.php?search={query}&title=Special:Search&go=Go"
    license_confidence = "manual_check"


class ClassicalArchivesProvider(BrowserOnlyProvider):
    name = "Classical Archives"
    search_url_template = "https://www.classicalarchives.com/search?q={query}"
    license_confidence = "manual_check"
