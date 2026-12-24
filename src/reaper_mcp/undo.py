"""How a tool call reaches REAPER: edits as one undo point that leaves nothing behind when it
fails, reads as one fast batch.

REAPER closes an undo block at the end of the tick it was opened in, and every distant call is a
tick of its own. The whole edit therefore runs inside one held batch.
"""
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
from itertools import count
from typing import ParamSpec

import reapy
from reapy import errors
from reapy import reascript_api as RPR

from reaper_mcp.connection import get_project

P = ParamSpec("P")
LABEL_PREFIX = "MCP: "
_failures = count(1)

# Tools whose complete work is one edit of the project. Tools that render, save, open or play cannot
# run in a held batch; normalize_project and run_reascript make their own undo point.
EDIT_TOOLS = frozenset({
    "add_fx", "add_master_fx", "add_midi_note", "add_midi_notes", "add_pan_automation",
    "add_volume_automation", "adjust_pitch", "adjust_playback_rate", "apply_limiter",
    "apply_mastering_chain", "bypass_fx", "create_bus", "create_chord_progression",
    "create_drum_pattern", "create_midi_item", "create_midi_part", "create_send", "create_track",
    "delete_midi_notes", "delete_track", "edit_audio_item", "edit_midi_notes", "import_audio_file",
    "load_fx_preset", "remove_fx", "remove_send", "rename_track", "set_fx_automation",
    "set_fx_parameter", "set_fx_parameters", "set_master_fx_parameter", "set_master_volume",
    "set_send_volume", "set_tempo", "set_time_signature", "set_track_color", "set_track_mute",
    "set_track_pan", "set_track_solo", "set_track_volume",
})


def last_undo_label() -> str | None:
    """The change REAPER would undo now, or None when there is none."""
    try:
        return RPR.Undo_CanUndo2(0) or None
    except errors.DistError:  # REAPER's Python wrapper raises on the empty answer
        return None


def failed_label() -> str:
    """A name no other undo point has. REAPER may make no point when nothing changed, so with a
    repeated name rolling back a failed call could undo the successful call before it."""
    return f"{LABEL_PREFIX}failed call {next(_failures)}"


def roll_back(label: str) -> None:
    """Undo the change with this unique label, if that call left one."""
    if last_undo_label() == label and not RPR.Undo_DoUndo2(0):
        raise RuntimeError(f"The failed call could not be undone; undo '{label}' in REAPER")


@contextmanager
def undo_block(label: str) -> Iterator[None]:
    """Make everything inside one undo point. Do not render or open projects in here."""
    with reapy.inside_reaper():
        RPR.Undo_BeginBlock2(0)
        try:
            yield
        finally:
            RPR.Undo_EndBlock2(0, label, -1)


def undoable(function: Callable[P, dict]) -> Callable[P, dict]:
    """One undo point for a tool call; a call that reports failure is undone at once."""
    label = LABEL_PREFIX + function.__name__

    @wraps(function)
    def call(*args: P.args, **kwargs: P.kwargs) -> dict:
        try:
            get_project()  # a held batch needs a live connection
        except RuntimeError as error:
            return {"success": False, "error": str(error)}
        result = {"success": False}
        failure = failed_label()
        with reapy.inside_reaper():
            RPR.Undo_BeginBlock2(0)
            try:
                result = function(*args, **kwargs)
            finally:
                RPR.Undo_EndBlock2(0, label if result["success"] else failure, -1)
        if not result["success"]:
            roll_back(failure)
        return result
    return call


def batched(function: Callable[P, dict]) -> Callable[P, dict]:
    """Read in one held batch: separately, every value costs a tick of REAPER (about 30 ms)."""
    @wraps(function)
    def call(*args: P.args, **kwargs: P.kwargs) -> dict:
        try:
            get_project()
        except RuntimeError as error:
            return {"success": False, "error": str(error)}
        with reapy.inside_reaper():
            return function(*args, **kwargs)
    return call


def register_tools(mcp):
    @mcp.tool()
    def undo_last_edit() -> dict:
        """Undo the last change in REAPER, only when it was made by this server.

        Every editing tool call is one undo point named "MCP: <tool>". When the user changed
        something afterwards, nothing is undone and the name of that change is returned.
        """
        try:
            get_project()
            label = last_undo_label()
            if label is None:
                raise RuntimeError("There is nothing to undo")
            if not label.startswith(LABEL_PREFIX):
                raise RuntimeError(f"The last change was not made by this server: {label}")
            if not RPR.Undo_DoUndo2(0):
                raise RuntimeError("REAPER did not undo the change")
            return {"success": True, "undone": label, "next_undo": last_undo_label()}
        except Exception as e:
            return {"success": False, "error": str(e)}
