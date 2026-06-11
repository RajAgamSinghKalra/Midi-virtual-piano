from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse


MAX_DOWNLOAD_BYTES = 5 * 1024 * 1024
MAX_MIDI_FILE_BYTES = 5 * 1024 * 1024
MAX_JSON_FILE_BYTES = 10 * 1024 * 1024
MAX_MAPPING_FILE_BYTES = 512 * 1024
MAX_TIMED_EVENTS = 120_000
MAX_MIDI_NOTES = 200_000
MAX_KEYS_PER_EVENT = 16
MAX_PROVIDER_RESULTS = 20
PROVIDER_TIMEOUT_SECONDS = 10
DOWNLOAD_CHUNK_BYTES = 64 * 1024
MIDI_HEADER = b"MThd"


class SecurityLimitError(ValueError):
    pass


def require_file_size(path: str | Path, max_bytes: int, label: str) -> Path:
    resolved = Path(path)
    try:
        size = resolved.stat().st_size
    except OSError as exc:
        raise SecurityLimitError(f"{label} could not be read: {exc}") from exc
    if size > max_bytes:
        raise SecurityLimitError(f"{label} is too large ({size:,} bytes). Limit: {max_bytes:,} bytes.")
    return resolved


def require_https_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        raise SecurityLimitError("Direct downloads must use a valid https:// URL.")


def require_provider_host(url: str, base_url: str | None) -> None:
    if not base_url:
        return
    parsed = urlparse(url)
    base = urlparse(base_url)
    host = parsed.hostname or ""
    base_host = base.hostname or ""
    if not host or not base_host:
        raise SecurityLimitError("Direct download URL host could not be validated.")
    if host != base_host and not host.endswith(f".{base_host}"):
        raise SecurityLimitError(f"Direct download host {host!r} does not match provider host {base_host!r}.")


def looks_like_midi(data: bytes) -> bool:
    return data.startswith(MIDI_HEADER)


def require_midi_header(data: bytes) -> None:
    if not looks_like_midi(data):
        raise SecurityLimitError("Downloaded file does not look like a MIDI file.")
