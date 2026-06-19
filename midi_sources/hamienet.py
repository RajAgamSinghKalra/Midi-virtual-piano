from __future__ import annotations

from pathlib import Path
from urllib.parse import quote_plus
import re

from bs4 import BeautifulSoup

from .base import ManualDownloadRequired, MidiSearchResult, MidiSourceProvider


class HamieNetProvider(MidiSourceProvider):
    name = "HamieNET"
    base_url = "https://www.hamienet.com"
    license_confidence = "manual_check"
    known_pages = {
        "rush e": ("Rush E", "https://www.hamienet.com/midi49271_Rush-E.html"),
    }

    def _invalid_download_error(self, response, preview: bytes) -> Exception:
        text = preview.decode("utf-8", errors="ignore").casefold()
        if "used up your credits" in text or "reset your credit" in text:
            return ManualDownloadRequired(
                "HamieNET's download credit limit has been reached. Use HamieNET's credit-reset page if the site says you are eligible, then retry the import.",
                action_url=self._validated_action_url(str(getattr(response, "url", "") or "")),
                action_label="Reset HamieNET credits",
            )
        if "login" in text and "register" in text:
            return ManualDownloadRequired(
                "HamieNET requires a browser session for this download. Open the result in your browser, download it normally, then import the .mid file from the MIDI page.",
                action_url=self._validated_action_url(str(getattr(response, "url", "") or "")),
                action_label="Open HamieNET",
            )
        return super()._invalid_download_error(response, preview)

    @staticmethod
    def _length_seconds(value: str) -> int | None:
        parts = [part for part in value.split(":") if part.isdigit()]
        if len(parts) == 2:
            return int(parts[0]) * 60 + int(parts[1])
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
        return None

    def _stats_from_result_block(self, text: str) -> dict[str, str | int | None]:
        stats: dict[str, str | int | None] = {}
        added = re.search(r"\bAdded:\s+(.+?)\s+From:", text)
        uploader = re.search(r"\bFrom:\s+(.+?)\s+Snoops:", text)
        snoops = re.search(r"\bSnoops:\s+([\d,]+)\s+times", text)
        length = re.search(r"\bLength:\s+([0-9:]+)(?:\s+(.+))?$", text)
        if added:
            stats["added"] = added.group(1).strip()
        if uploader:
            stats["uploader"] = uploader.group(1).strip()
        if snoops:
            stats["snoops"] = int(snoops.group(1).replace(",", ""))
        if length:
            length_text = length.group(1).strip()
            stats["length"] = length_text
            stats["length_seconds"] = self._length_seconds(length_text)
            rating = (length.group(2) or "").strip()
            if rating:
                stats["rating"] = rating
        return stats

    def _search_once(self, query: str) -> list[MidiSearchResult]:
        response = self._get(f"{self.base_url}/index.iva?i=8&cat_id=&query={quote_plus(query)}&type=midi")
        # HamieNET sometimes returns useful search HTML with a 410 status.
        if response.status_code >= 500:
            response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        results: list[MidiSearchResult] = []
        seen: set[str] = set()
        for link in soup.find_all("a", href=True):
            href = link["href"]
            if not href.lower().startswith("/midi") or not href.lower().endswith(".html"):
                continue
            title = self._clean_title(link.get_text(" "))
            if not self._is_relevant(query, title, href):
                continue
            url = self._absolute(self.base_url, href)
            if url in seen:
                continue
            seen.add(url)
            block_text = self._clean_title(link.find_parent("div").find_parent("div").get_text(" ") if link.find_parent("div") and link.find_parent("div").find_parent("div") else link.parent.get_text(" "))
            results.append(MidiSearchResult(
                title=title,
                source=self.name,
                url=url,
                file_type="page",
                license_confidence=self.license_confidence,
                import_mode="direct_download",
                stats=self._stats_from_result_block(block_text),
            ))
            if len(results) >= 20:
                break
        return results

    def search(self, query: str) -> list[MidiSearchResult]:
        variants = [query]
        query_l = query.lower()
        anime_terms = ("chainsaw", "reze", "anime", "ost")
        if not any(term in query_l for term in anime_terms):
            variants.extend([f"{query} anime", f"{query} chainsaw man", f"{query} reze"])
        results: list[MidiSearchResult] = []
        seen: set[str] = set()
        query_norm = self._clean_title(query).lower()
        if query_norm in self.known_pages:
            title, url = self.known_pages[query_norm]
            results.append(MidiSearchResult(
                title=title,
                source=self.name,
                url=url,
                file_type="page",
                license_confidence=self.license_confidence,
                import_mode="direct_download",
                stats={},
            ))
            seen.add(url)
        for variant in variants:
            for result in self._search_once(variant):
                if result.url in seen:
                    continue
                seen.add(result.url)
                results.append(result)
            if len(results) >= 20:
                break
        return sorted(results, key=lambda r: self._rank_key(query, r), reverse=True)

    def download(self, result: MidiSearchResult, output_dir: str | Path) -> Path:
        response = self._get(result.url)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        for link in soup.find_all("a", href=True):
            href = link["href"]
            text = self._clean_title(link.get_text(" ")).lower()
            if href.lower().endswith((".mid", ".midi")) and (text == "midi" or "/midi" not in href.lower()):
                return self._download_url(self._absolute(result.url, href), result.title, output_dir)
        raise RuntimeError("No direct MIDI link was found on the HamieNET result page.")
