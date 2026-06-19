from __future__ import annotations

from .base import ManualDownloadRequired, MidiSearchResult, MidiSourceProvider
from .bitmidi import BitMidiProvider
from .hamienet import HamieNetProvider
from .midishow import MidiShowProvider
from .mutopia import MutopiaProvider
from .roblox_sheets import RobloxPianoSheetProvider, VPSheetProvider
from .browser_only import (
    ClassicalArchivesProvider,
    IMSLPProvider,
    KenzieSmithPianoProvider,
    KunstDerFugeProvider,
    MidiShrineProvider,
    MidiWorldProvider,
    MuseScoreProvider,
    PlayPianoSheetsProvider,
    WebMidiSearchProvider,
    VGMusicProvider,
)


def default_providers() -> list[MidiSourceProvider]:
    return [
        HamieNetProvider(),
        MidiShowProvider(),
        RobloxPianoSheetProvider(),
        VPSheetProvider(),
        MutopiaProvider(),
        BitMidiProvider(),
        KunstDerFugeProvider(),
        MidiWorldProvider(),
        VGMusicProvider(),
        MidiShrineProvider(),
        PlayPianoSheetsProvider(),
        WebMidiSearchProvider(),
        KenzieSmithPianoProvider(),
        MuseScoreProvider(),
        IMSLPProvider(),
        ClassicalArchivesProvider(),
    ]
