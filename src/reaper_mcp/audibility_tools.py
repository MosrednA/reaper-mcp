"""Does every track that should sound, sound? Measured from one render, not from the project."""
import logging
import math
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import reapy
import soundfile as sf
from reapy import reascript_api as RPR

from reaper_mcp.connection import get_project
from reaper_mcp.render_tools import (
    _capture_render_settings,
    _prepare_render,
    _restore_render_settings,
    _sink_configuration,
)

logger = logging.getLogger(__name__)

RATE = 48000
FRAME = 480  # samples per level reading: 10 ms
TAIL = 1.0  # seconds after an item in which its sound may still arrive
SILENCE_DB = -150.0
MASTER = 0  # REAPER's track number for the master in a render


@dataclass(frozen=True)
class Span:
    """A stretch in which an item should be heard, in project seconds."""
    item_index: int
    start: float
    end: float


@dataclass
class TrackPlan:
    index: int
    name: str
    muted: bool
    has_instrument: bool
    external_midi: bool
    reaches_master: bool  # directly, or goes to a hardware output
    spans: list[Span]
    notes_to: list[int]  # tracks that receive this one's notes
    sound_to: list[int]  # tracks that receive this one's sound, its folder included


def _pointer(value: str | float) -> int:
    return int(value.rsplit("x", 1)[-1].rstrip(")"), 16) if isinstance(value, str) else int(value)


def _first_note(take: str, start: float, end: float) -> float | None:
    """When the first unmuted note inside the item starts; None without one."""
    for index in range(RPR.MIDI_CountEvts(take, 0, 0, 0)[2]):
        note = RPR.MIDI_GetNote(take, index, 0, 0, 0, 0, 0, 0, 0)
        if note[4]:
            continue
        time = RPR.MIDI_GetProjTimeFromPPQPos(take, note[5])
        if time >= end:
            return None
        if RPR.MIDI_GetProjTimeFromPPQPos(take, note[6]) > start:
            return max(time, start)
    return None


def _has_reainsert(track: str) -> bool:
    """ReaInsert plays the notes on a hardware synth."""
    return any("ReaInsert" in RPR.TrackFX_GetFXName(track, fx, "", 256)[3]
               for fx in range(RPR.TrackFX_GetCount(track)))


def _spans(track: str, begin: float, finish: float) -> list[Span]:
    """Where the unmuted items of a track have something to play between begin and finish."""
    spans = []
    for index in range(RPR.CountTrackMediaItems(track)):
        item = RPR.GetTrackMediaItem(track, index)
        take = RPR.GetActiveTake(item)
        if _pointer(take) == 0 or RPR.GetMediaItemInfo_Value(item, "B_MUTE"):
            continue
        position = RPR.GetMediaItemInfo_Value(item, "D_POSITION")
        start = max(position, begin)
        end = min(position + RPR.GetMediaItemInfo_Value(item, "D_LENGTH"), finish)
        if start >= end:
            continue
        if RPR.TakeIsMIDI(take):
            start = _first_note(take, start, end)
        if start is not None:
            spans.append(Span(index, start, end))
    return spans


def _plans(begin: float, finish: float) -> list[TrackPlan]:
    """Every track with what it should play there and where its sound or notes go."""
    ids = [RPR.GetTrack(0, i) for i in range(RPR.CountTracks(0))]
    numbers = {_pointer(track): i for i, track in enumerate(ids)}
    plans, folders = [], []
    for index, track in enumerate(ids):
        def info(key: str, track: str = track) -> float:
            return RPR.GetMediaTrackInfo_Value(track, key)
        parent = folders[-1] if folders else None
        main_send = bool(info("B_MAINSEND"))
        notes_to = [parent] if parent is not None and main_send else []
        sound_to = list(notes_to)
        for send in range(RPR.GetTrackNumSends(track, 0)):
            def sent(key: str, track: str = track, send: int = send) -> float:
                return RPR.GetTrackSendInfo_Value(track, 0, send, key)
            if sent("B_MUTE"):
                continue
            target = numbers[_pointer(sent("P_DESTTRACK"))]
            if sent("I_SRCCHAN") >= 0:
                sound_to.append(target)
            if int(sent("I_MIDIFLAGS")) & 31 != 31:
                notes_to.append(target)
        plans.append(TrackPlan(
            index=index,
            name=RPR.GetTrackName(track, "", 256)[2],
            muted=bool(info("B_MUTE")) or (parent is not None and plans[parent].muted),
            has_instrument=RPR.TrackFX_GetInstrument(track) >= 0,
            external_midi=info("I_MIDIHWOUT") >= 0 or _has_reainsert(track),
            reaches_master=(main_send and parent is None) or RPR.GetTrackNumSends(track, 1) > 0,
            spans=_spans(track, begin, finish),
            notes_to=notes_to,
            sound_to=sound_to,
        ))
        depth = int(info("I_FOLDERDEPTH"))
        if depth == 1:
            folders.append(index)
        elif depth < 0:
            del folders[depth:]
    return plans


def _render_stems(tracks: set[int], start: float, end: float, folder: Path) -> dict[int, Path]:
    """The master (number 0) and each track (its index + 1), all from one pass, so a sound that
    drops out only in the full mix is caught too."""
    count = RPR.CountTracks(0)
    selected = [RPR.IsTrackSelected(RPR.GetTrack(0, i)) for i in range(count)]
    settings = _capture_render_settings()
    try:
        for index in range(count):
            RPR.SetTrackSelected(RPR.GetTrack(0, index), index in tracks)
        for key, text in {"RENDER_FILE": str(folder), "RENDER_PATTERN": "$tracknumber",
                          "RENDER_FORMAT": _sink_configuration("flac", 24),
                          "RENDER_FORMAT2": ""}.items():
            RPR.GetSetProjectInfo_String(0, key, text, True)
        for key, value in {"RENDER_SETTINGS": 1, "RENDER_SRATE": RATE, "RENDER_CHANNELS": 2,
                           "RENDER_BOUNDSFLAG": 0, "RENDER_STARTPOS": start, "RENDER_ENDPOS": end,
                           "RENDER_ADDTOPROJ": 0, "RENDER_NORMALIZE": 0,
                           "RENDER_DITHER": 0}.items():
            RPR.GetSetProjectInfo(0, key, float(value), True)
        _prepare_render()
        RPR.Main_OnCommand(41824, 0)  # File: Render project, using recent settings
    finally:
        _restore_render_settings(settings)
        for index, was in enumerate(selected):
            RPR.SetTrackSelected(RPR.GetTrack(0, index), bool(was))
    files = {int(path.stem): path for path in folder.glob("*.flac")}
    missing = {MASTER, *(index + 1 for index in tracks)} - files.keys()
    if missing:
        raise RuntimeError(f"REAPER did not render track numbers {sorted(missing)}")
    return files


def _levels(path: Path) -> np.ndarray:
    """The peak of every 10 ms."""
    with sf.SoundFile(path) as sound:
        return np.concatenate([
            np.abs(block).max(axis=1).reshape(-1, FRAME).max(axis=1)
            for block in sound.blocks(FRAME * 1000, always_2d=True, fill_value=0.0)])


def _peak_db(levels: np.ndarray, start: float, end: float) -> float:
    window = levels[max(0, int(start * RATE / FRAME)):math.ceil(end * RATE / FRAME)]
    peak = float(window.max()) if window.size else 0.0
    return round(20 * math.log10(peak), 1) if peak > 0 else SILENCE_DB


def _verdict(plan: TrackPlan, levels: dict[int, np.ndarray], origin: float,
             threshold: float) -> dict:
    def peak(index: int, span: Span) -> float:
        return _peak_db(levels[index + 1], span.start - origin, span.end - origin + TAIL)

    def heard_on(index: int) -> bool:
        return any(peak(index, span) >= threshold for span in plan.spans)

    result = {"track_index": plan.index, "name": plan.name}
    if plan.muted:
        return {**result, "status": "muted"}
    peaks = [(span, peak(plan.index, span)) for span in plan.spans]
    result["peak_db"] = max(level for _, level in peaks)
    silent = [{"item_index": s.item_index, "start": round(s.start, 3), "end": round(s.end, 3)}
              for s, level in peaks if level < threshold]
    if not silent:
        arrives = plan.reaches_master or any(heard_on(i) for i in plan.sound_to)
        return {**result, "status": "audible" if arrives else "lost_after_track"}
    if len(silent) < len(peaks):
        return {**result, "status": "partly_silent", "silent_items": silent}
    if not plan.has_instrument:
        through = [i for i in plan.notes_to if heard_on(i)]
        if through:
            return {**result, "status": "audible_through", "through_tracks": through}
        if plan.external_midi:
            return {**result, "status": "external_midi"}
    return {**result, "status": "silent"}


WARNINGS = {"silent", "partly_silent", "lost_after_track"}


def register_tools(mcp):
    @mcp.tool()
    def check_audibility(
        start: float | None = None, end: float | None = None, threshold_db: float = -60.0
    ) -> dict:
        """Render once and warn about tracks or items with notes or audio that make no sound.

        Every track is measured separately, in the same pass as the full mix, wherever it has an
        unmuted item. REAPER is busy meanwhile; limit it to start/end (seconds) in a long project.
        Statuses: audible; audible_through (its notes play on another track); external_midi (goes
        to hardware, cannot be rendered); muted; and as warnings silent, partly_silent and
        lost_after_track (sounds, but its folder or bus does not, or it goes nowhere). A track counts as silent below threshold_db peak,
        measured after its fader. It does not tell whether a part is loud enough or masked.
        """
        try:
            project = get_project()
            if not math.isfinite(threshold_db) or not SILENCE_DB < threshold_db < 0:
                raise ValueError("threshold_db must be between -150 and 0")
            begin = 0.0 if start is None else start
            finish = project.length if end is None else end
            if not (math.isfinite(begin) and math.isfinite(finish)) or not 0 <= begin < finish:
                raise ValueError("The range must be nonnegative and not empty")
            with reapy.inside_reaper():
                soloed = [i for i in range(RPR.CountTracks(0))
                          if RPR.GetMediaTrackInfo_Value(RPR.GetTrack(0, i), "I_SOLO")]
                if soloed:
                    raise ValueError(f"Tracks {soloed} are soloed, which silences the others")
                plans = _plans(begin, finish)
            playing = [plan for plan in plans if plan.spans]
            if not playing:
                raise ValueError("No track has an unmuted note or audio item in this range")
            wanted = {i for plan in playing if not plan.muted
                      for i in (plan.index, *plan.notes_to, *plan.sound_to)}
            with tempfile.TemporaryDirectory(prefix="reaper-mcp-") as folder:
                files = _render_stems(wanted, begin, finish + TAIL, Path(folder))
                levels = {number: _levels(path) for number, path in files.items()}
            tracks = [_verdict(plan, levels, begin, threshold_db) for plan in playing]
            master = _peak_db(levels[MASTER], 0, finish - begin + TAIL)
            warnings = [t["track_index"] for t in tracks if t["status"] in WARNINGS]
            return {"success": True, "all_audible": not warnings and master >= threshold_db,
                    "warning_tracks": warnings, "master_peak_db": master, "tracks": tracks,
                    "start": begin, "end": finish}
        except Exception as e:
            logger.exception("check_audibility failed")
            return {"success": False, "error": str(e)}
