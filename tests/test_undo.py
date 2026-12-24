import asyncio
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from reaper_mcp import undo
from reaper_mcp.server import mcp

# Tools that must not run as one held edit: they render, save, open, play, or make their own point.
NOT_AN_EDIT = {
    "analyze_dynamics", "analyze_frequency_spectrum", "analyze_loudness", "analyze_stereo_field",
    "analyze_transients", "check_audibility", "check_project", "create_project", "detect_clipping",
    "load_project", "normalize_project", "play_project", "render_project", "render_stems",
    "render_time_selection", "run_reascript", "save_project", "save_project_copy",
    "set_cursor_position", "start_recording", "stop_transport", "undo_last_edit",
}


@pytest.fixture
def history(monkeypatch):
    """REAPER's undo list. A block without a change makes no point, as REAPER may do."""
    state = SimpleNamespace(points=[], changed=False)

    def end(project, label, flags):
        if state.changed:
            state.points.append(label)
        state.changed = False

    monkeypatch.setattr(undo, "RPR", SimpleNamespace(
        Undo_BeginBlock2=lambda project: None, Undo_EndBlock2=end,
        Undo_CanUndo2=lambda project: state.points[-1] if state.points else "",
        Undo_DoUndo2=lambda project: bool(state.points.pop())))
    monkeypatch.setattr(undo, "get_project", lambda: None)
    monkeypatch.setattr(undo.reapy, "inside_reaper", nullcontext)
    return state


def test_every_tool_is_known_as_an_edit_a_read_or_neither():
    tools = {tool.name for tool in asyncio.run(mcp.list_tools())}
    reads = {name for name in tools if name.startswith(("get_", "list_"))}
    assert tools - reads == undo.EDIT_TOOLS | NOT_AN_EDIT
    assert not undo.EDIT_TOOLS & NOT_AN_EDIT


def test_failed_edit_is_undone_and_the_edit_before_it_is_kept(history):
    def edit(works, changes):
        history.changed = changes
        return {"success": works}
    call = undo.undoable(edit)
    call(True, True)
    assert history.points == ["MCP: edit"]
    call(False, True)
    assert history.points == ["MCP: edit"]
    call(False, False)  # fails before it changed anything: the earlier edit must survive
    assert history.points == ["MCP: edit"]


def test_only_our_own_last_change_is_undone(history):
    tools = {}

    class Registry:
        def tool(self):
            return lambda function: tools.setdefault(function.__name__, function)

    undo.register_tools(Registry())
    assert not tools["undo_last_edit"]()["success"]
    history.points = ["MCP: edit", "Move fader"]
    assert "Move fader" in tools["undo_last_edit"]()["error"]
    assert history.points == ["MCP: edit", "Move fader"]
    history.points.pop()
    assert tools["undo_last_edit"]() == {"success": True, "undone": "MCP: edit", "next_undo": None}
