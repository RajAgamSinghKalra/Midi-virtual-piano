from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


def unique_path(path: str | Path) -> Path:
    candidate = Path(path)
    if not candidate.exists():
        return candidate
    parent = candidate.parent
    stem = candidate.stem
    suffix = candidate.suffix
    index = 1
    while True:
        next_path = parent / f"{stem} ({index}){suffix}"
        if not next_path.exists():
            return next_path
        index += 1


def atomic_write_text(path: str | Path, text: str, encoding: str = "utf-8") -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding) as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    except Exception:
        try:
            temp.unlink(missing_ok=True)
        finally:
            raise
    return target


def atomic_write_json(path: str | Path, data: Any, *, indent: int = 2) -> Path:
    text = json.dumps(data, indent=indent)
    return atomic_write_text(path, text, encoding="utf-8")


def is_relative_to(path: str | Path, root: str | Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def require_inside(path: str | Path, root: str | Path, action: str = "operate on") -> Path:
    resolved = Path(path).resolve()
    root_resolved = Path(root).resolve()
    if not is_relative_to(resolved, root_resolved):
        raise PermissionError(f"Refusing to {action} a file outside the configured library folder: {resolved}")
    return resolved
