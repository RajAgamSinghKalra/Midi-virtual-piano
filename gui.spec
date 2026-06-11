# -*- mode: python ; coding: utf-8 -*-
import os
from pathlib import Path


def _strip_conda_from_path():
    cleaned = []
    for part in os.environ.get("PATH", "").split(os.pathsep):
        lowered = part.lower()
        if "anaconda" in lowered or "miniconda" in lowered or "\\conda" in lowered:
            continue
        cleaned.append(part)
    os.environ["PATH"] = os.pathsep.join(cleaned)


def _is_external_conda_binary(binary):
    target, source, _kind = binary
    source_lower = str(source).lower()
    target_name = Path(str(target)).name.lower()
    if "anaconda" in source_lower or "miniconda" in source_lower or "\\conda" in source_lower:
        return True
    return target_name in {"icuuc.dll", "icudt73.dll"}


_strip_conda_from_path()

icon_path = Path("Icon.ico")
icon = str(icon_path) if icon_path.exists() else None
datas = []
for asset in (icon_path, Path("Icon.png")):
    if asset.exists():
        datas.append((str(asset), "."))
for folder_name in ("mappings", "Sheets"):
    folder = Path(folder_name)
    if folder.exists():
        datas.append((str(folder), folder_name))
for doc in (
    "README.md",
    "SECURITY.md",
    "PRIVACY.md",
    "THIRD_PARTY_NOTICES.md",
    "requirements.txt",
    "requirements.in",
    "vp_autoplayer.example.json",
):
    path = Path(doc)
    if path.exists():
        datas.append((str(path), "."))
docs_folder = Path("docs")
if docs_folder.exists():
    datas.append((str(docs_folder), "docs"))


a = Analysis(
    ['gui.py'],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
a.binaries = [binary for binary in a.binaries if not _is_external_conda_binary(binary)]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    name='MidiVirtualPiano',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    exclude_binaries=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='Midi-virtual-piano',
)
