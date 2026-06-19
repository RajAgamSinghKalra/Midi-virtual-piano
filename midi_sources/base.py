from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlparse
import re
import tempfile
import os

import requests
import mido
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from security_limits import (
    DOWNLOAD_CHUNK_BYTES,
    MAX_DOWNLOAD_BYTES,
    MAX_PROVIDER_RESULTS,
    PROVIDER_TIMEOUT_SECONDS,
    SecurityLimitError,
    looks_like_midi,
    require_https_url,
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


class ManualDownloadRequired(RuntimeError):
    """The provider returned a legitimate web flow instead of downloadable MIDI data."""

    def __init__(
        self,
        message: str,
        *,
        action_url: str | None = None,
        action_label: str | None = None,
    ) -> None:
        super().__init__(message)
        self.action_url = action_url
        self.action_label = action_label


class MidiSourceProvider:
    name = "Provider"
    license_confidence = "unknown"
    timeout = PROVIDER_TIMEOUT_SECONDS

    def __init__(self) -> None:
        retries = Retry(
            total=2,
            connect=2,
            read=2,
            backoff_factor=0.35,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET"}),
            respect_retry_after_header=True,
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retries)
        self._session = requests.Session()
        self._session.mount("https://", adapter)

    def search(self, query: str) -> list[MidiSearchResult]:
        raise NotImplementedError

    def download(self, result: MidiSearchResult, output_dir: str | Path) -> Path:
        raise NotImplementedError("This provider requires manual browser download.")

    def _get(self, url: str, *, stream: bool = False) -> requests.Response:
        try:
            return self._session.get(
                url,
                timeout=self.timeout,
                headers={"User-Agent": "Midi-Virtual-Piano/1.0 respectful MIDI search"},
                stream=stream,
            )
        except requests.Timeout as exc:
            raise RuntimeError(f"{self.name} timed out after {self.timeout} seconds. Try again shortly.") from exc
        except requests.RequestException as exc:
            raise RuntimeError(f"{self.name} network request failed: {exc}") from exc

    @staticmethod
    def _clean_title(value: str) -> str:
        return re.sub(r"\s+", " ", value).strip() or "Untitled MIDI"

    @staticmethod
    def _safe_filename(value: str) -> str:
        value = re.sub(r"[^A-Za-z0-9._ -]+", "", value).strip().replace(" ", "_")
        value = re.sub(r"(?i)\.(?:mid|midi)$", "", value).strip(" ._")
        value = value[:120].rstrip(" ._") or "downloaded"
        if value.upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
            value = f"_{value}"
        return value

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

    def _invalid_download_error(self, response: requests.Response, preview: bytes) -> Exception:
        content_type = str(getattr(response, "headers", {}).get("content-type", "")).lower()
        if "html" in content_type or preview.lstrip().lower().startswith((b"<html", b"<!doctype")):
            return ManualDownloadRequired(
                f"{self.name} returned a web page instead of a MIDI file. Open the result in your browser and use the provider's normal download flow.",
                action_url=self._validated_action_url(str(getattr(response, "url", "") or "")),
                action_label="Open provider page",
            )
        return SecurityLimitError("Downloaded file does not look like a MIDI file.")

    def _validated_action_url(self, url: str) -> str | None:
        if not url:
            return None
        try:
            require_https_url(url)
            require_provider_host(url, getattr(self, "base_url", None))
        except (SecurityLimitError, ValueError):
            return None
        return url

    def _download_url(self, url: str, title: str, output_dir: str | Path) -> Path:
        require_https_url(url)
        require_provider_host(url, getattr(self, "base_url", None))
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        response = self._get(url, stream=True)
        try:
            response.raise_for_status()
            final_url = str(getattr(response, "url", "") or url)
            require_https_url(final_url)
            require_provider_host(final_url, getattr(self, "base_url", None))
            content_length = str(getattr(response, "headers", {}).get("content-length", "") or "")
            if content_length.isdigit() and int(content_length) > MAX_DOWNLOAD_BYTES:
                raise SecurityLimitError(
                    f"Downloaded MIDI file is too large. Limit: {MAX_DOWNLOAD_BYTES:,} bytes."
                )

            suffix = ".midi" if urlparse(final_url).path.lower().endswith(".midi") else ".mid"
            path = unique_path(out_dir / f"{self._safe_filename(title)}{suffix}")
            fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(out_dir))
            temp = Path(temp_name)
            try:
                total = 0
                header_checked = False
                pending = bytearray()
                with os.fdopen(fd, "wb") as handle:
                    for chunk in response.iter_content(chunk_size=DOWNLOAD_CHUNK_BYTES):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > MAX_DOWNLOAD_BYTES:
                            raise SecurityLimitError(
                                f"Downloaded MIDI file is too large. Limit: {MAX_DOWNLOAD_BYTES:,} bytes."
                            )
                        if not header_checked:
                            pending.extend(chunk)
                            if len(pending) < 4:
                                continue
                            if not looks_like_midi(bytes(pending[:4])):
                                raise self._invalid_download_error(response, bytes(pending[:16384]))
                            header_checked = True
                            handle.write(pending)
                            pending.clear()
                        else:
                            handle.write(chunk)
                    if total == 0:
                        raise SecurityLimitError("Downloaded MIDI file was empty.")
                    if not header_checked:
                        raise self._invalid_download_error(response, bytes(pending))
                    handle.flush()
                    os.fsync(handle.fileno())
                try:
                    mido.MidiFile(temp)
                except Exception as exc:
                    raise SecurityLimitError(f"Downloaded data is not a valid MIDI file: {exc}") from exc
                os.replace(temp, path)
                return path
            except Exception:
                temp.unlink(missing_ok=True)
                raise
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()

    def _limit_results(self, results: list[MidiSearchResult]) -> list[MidiSearchResult]:
        return results[:MAX_PROVIDER_RESULTS]
