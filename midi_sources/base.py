from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin
import re
import tempfile
import os

import requests
import mido

from security_limits import (
    DOWNLOAD_CHUNK_BYTES,
    MAX_DOWNLOAD_BYTES,
    MAX_PROVIDER_RESULTS,
    PROVIDER_TIMEOUT_SECONDS,
    require_https_url,
    require_midi_header,
    require_provider_host,
)
from storage_utils import unique_path


@dataclass
class MidiSearchResult:
    title: str
    source: str
    url: str
    file_type: str = "unknown"
    license_confidence: str = "unknown"
    import_mode: str = "open_in_browser"
    stats: dict[str, str | int | float | None] = field(default_factory=dict)


class MidiSourceProvider:
    name = "Provider"
    license_confidence = "unknown"
    timeout = PROVIDER_TIMEOUT_SECONDS

    def search(self, query: str) -> list[MidiSearchResult]:
        raise NotImplementedError

    def download(self, result: MidiSearchResult, output_dir: str | Path) -> Path:
        raise NotImplementedError("This provider requires manual browser download.")

    def _get(self, url: str, *, stream: bool = False) -> requests.Response:
        return requests.get(
            url,
            timeout=self.timeout,
            headers={"User-Agent": "VP-Autoplayer/1.0 respectful MIDI search"},
            stream=stream,
        )

    @staticmethod
    def _clean_title(value: str) -> str:
        return re.sub(r"\s+", " ", value).strip() or "Untitled MIDI"

    @staticmethod
    def _safe_filename(value: str) -> str:
        value = re.sub(r"[^A-Za-z0-9._ -]+", "", value).strip().replace(" ", "_")
        return value or "downloaded"

    @staticmethod
    def _absolute(base: str, href: str) -> str:
        return urljoin(base, href)

    @staticmethod
    def _tokens(value: str) -> set[str]:
        return set(re.findall(r"[a-z0-9]+", value.lower()))

    def _relevance_score(self, query: str, title: str, url: str = "") -> int:
        query_tokens = self._tokens(query)
        haystack = self._tokens(f"{title} {url}")
        if not query_tokens:
            return 0
        return len(query_tokens & haystack)

    def _is_relevant(self, query: str, title: str, url: str = "") -> bool:
        query_tokens = self._tokens(query)
        if not query_tokens:
            return True
        score = self._relevance_score(query, title, url)
        return score >= max(1, min(2, len(query_tokens)))

    def _rank_key(self, query: str, result: MidiSearchResult) -> tuple[int, int, str]:
        query_norm = self._clean_title(query).lower()
        title_norm = self._clean_title(result.title).lower()
        exact = 1 if title_norm == query_norm or query_norm in title_norm else 0
        starts = 1 if title_norm.startswith(query_norm) else 0
        return (exact, starts, self._relevance_score(query, result.title, result.url), result.title.lower())

    def _download_url(self, url: str, title: str, output_dir: str | Path) -> Path:
        require_https_url(url)
        require_provider_host(url, getattr(self, "base_url", None))
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        response = self._get(url, stream=True)
        response.raise_for_status()
        suffix = ".midi" if url.lower().endswith(".midi") else ".mid"
        path = unique_path(out_dir / f"{self._safe_filename(title)}{suffix}")
        fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(out_dir))
        temp = Path(temp_name)
        try:
            total = 0
            first_chunk = b""
            with os.fdopen(fd, "wb") as handle:
                for chunk in response.iter_content(chunk_size=DOWNLOAD_CHUNK_BYTES):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > MAX_DOWNLOAD_BYTES:
                        raise ValueError(f"Downloaded MIDI file is too large. Limit: {MAX_DOWNLOAD_BYTES:,} bytes.")
                    if not first_chunk:
                        first_chunk = chunk[:4]
                    handle.write(chunk)
                if total == 0:
                    raise ValueError("Downloaded MIDI file was empty.")
                require_midi_header(first_chunk)
                handle.flush()
                os.fsync(handle.fileno())
            mido.MidiFile(temp)
            os.replace(temp, path)
        except Exception:
            try:
                temp.unlink(missing_ok=True)
            finally:
                raise
        return path

    def _limit_results(self, results: list[MidiSearchResult]) -> list[MidiSearchResult]:
        return results[:MAX_PROVIDER_RESULTS]
