"""Run Lua inside REAPER, for everything the other tools do not cover."""
import json
import logging
import tempfile
from pathlib import Path

from mcp_types import ToolAnnotations
from reapy import reascript_api as RPR

from reaper_mcp.connection import get_project
from reaper_mcp.undo import LABEL_PREFIX, failed_label, roll_back

logger = logging.getLogger(__name__)
RUNNER = Path(__file__).with_name("run_reascript.lua")


def _lua_string(text: str) -> str:
    """A Lua literal with every byte escaped that could end or change it."""
    return '"' + "".join(chr(b) if 32 <= b < 127 and b not in b'"\\' else f"\\{b:03d}"
                         for b in text.encode()) + '"'


def _run(code: str, label: str, failure: str, timeout_seconds: int) -> dict:
    with tempfile.TemporaryDirectory(prefix="reaper-mcp-") as directory:
        script, answer = Path(directory, "run_reascript.lua"), Path(directory, "answer.json")
        script.write_text(
            f"local CODE, LABEL, FAILURE = {_lua_string(code)}, {_lua_string(label)}, "
            f"{_lua_string(failure)}\n"
            f"local ANSWER, SECONDS = {_lua_string(str(answer))}, {timeout_seconds}\n" + RUNNER.read_text(encoding="utf-8"),
            encoding="utf-8")
        action = int(RPR.AddRemoveReaScript(True, 0, str(script), True))
        if not action:
            raise RuntimeError("REAPER could not load the script")
        try:
            RPR.Main_OnCommand(action, 0)
        finally:
            RPR.AddRemoveReaScript(False, 0, str(script), True)
        if not answer.is_file():
            raise RuntimeError("The script stopped without an answer; check the project in REAPER")
        return json.loads(answer.read_text(encoding="utf-8", errors="replace"))


def register_tools(mcp):
    @mcp.tool(annotations=ToolAnnotations(
        title="Run a Lua script in REAPER", read_only_hint=False, destructive_hint=True,
        idempotent_hint=False, open_world_hint=True))
    def run_reascript(code: str, description: str, timeout_seconds: int = 20) -> dict:
        """Run Lua (ReaScript) in the open project. Only for what no other tool can do.

        The script has REAPER's full power, files included; the user should approve every call, so
        say in `description` (at most 80 characters) plainly what it changes. `return` a value or
        table to read it back; print() is captured. The project is `0` in the API. The run is one
        undo point; a script that fails or passes timeout_seconds (1–120) is undone, except for
        anything it did outside the project. Dialogs and defer/atexit are not available.
        """
        try:
            description = " ".join(description.split())
            if not code.strip() or not description:
                raise ValueError("code and description are required")
            if len(description) > 80:
                raise ValueError("description may be 80 characters at most")
            if not 1 <= timeout_seconds <= 120:
                raise ValueError("timeout_seconds must be 1 to 120")
            get_project()
            label, failure = LABEL_PREFIX + description, failed_label()
            answer = _run(code, label, failure, timeout_seconds)
            if answer["ok"]:
                return {"success": True, "result": answer.get("result"),
                        "output": answer["output"], "undo_label": label}
            roll_back(failure)
            return {"success": False, "error": answer["error"], "output": answer["output"]}
        except Exception as e:
            logger.exception("run_reascript failed")
            return {"success": False, "error": str(e)}
