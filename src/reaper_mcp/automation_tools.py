"""Automation of any parameter of any effect on a track."""
import logging
from typing import Literal

import reapy
from pydantic import BaseModel, ConfigDict, Field
from reapy import reascript_api as RPR

from reaper_mcp.connection import get_project

logger = logging.getLogger(__name__)

# REAPER's own order of envelope shapes; bezier needs a tension and is left out.
SHAPES = ("linear", "square", "slow_start_end", "fast_start", "fast_end")
Shape = Literal["linear", "square", "slow_start_end", "fast_start", "fast_end"]
EDGE = 0.001  # seconds between a point that holds the old curve and the new curve


class AutomationPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    position: float = Field(ge=0, allow_inf_nan=False)
    value: float = Field(ge=0, le=1, allow_inf_nan=False)
    shape: Shape = "linear"


def _is_null(pointer: str) -> bool:
    return int(pointer.rsplit("x", 1)[-1], 16) == 0


def _parameter(track_index: int, fx_index: int, param_index: int) -> tuple[str, str]:
    """The track's id and the parameter's name, after checking that all three exist."""
    if min(track_index, fx_index, param_index) < 0:
        raise ValueError("Indices must be nonnegative")
    track = get_project().tracks[track_index]
    if fx_index >= RPR.TrackFX_GetCount(track.id):
        raise ValueError(f"Track {track_index} has no effect {fx_index}")
    if param_index >= RPR.TrackFX_GetNumParams(track.id, fx_index):
        raise ValueError(f"Effect {fx_index} has no parameter {param_index}")
    return track.id, RPR.TrackFX_GetParamName(track.id, fx_index, param_index, "", 256)[4]


def _native_values(track: str, fx: int, param: int, values: list[float]) -> list[float]:
    """Envelope points are in the parameter's own unit (Hz or dB in a JSFX), which is not always a
    straight line from the normalized value, so the plugin itself converts them."""
    before = RPR.TrackFX_GetParamNormalized(track, fx, param)
    try:
        native = []
        for value in values:
            if not RPR.TrackFX_SetParamNormalized(track, fx, param, value):
                raise RuntimeError("REAPER rejected the parameter value")
            native.append(float(RPR.TrackFX_GetParam(track, fx, param, 0, 0)[0]))
        return native
    finally:
        RPR.TrackFX_SetParamNormalized(track, fx, param, before)


def _formatted(track: str, fx: int, param: int, native: float) -> str:
    return RPR.TrackFX_FormatParamValue(track, fx, param, native, "", 256)[5]


def _value_at(envelope: str, position: float) -> float:
    return float(RPR.Envelope_Evaluate(envelope, position, 48000, 1, 0, 0, 0, 0)[5])


def _insert(envelope: str, position: float, value: float, shape: int) -> None:
    if not RPR.InsertEnvelopePoint(envelope, position, value, shape, 0, False, True)[0]:
        raise RuntimeError("REAPER rejected an automation point")


def register_tools(mcp):
    @mcp.tool()
    def set_fx_automation(
        track_index: int, fx_index: int, param_index: int, points: list[AutomationPoint]
    ) -> dict:
        """Draw automation for one effect parameter, such as a filter sweep.

        points: 1–1024, in ascending position (project seconds); value is normalized 0–1 like in
        set_fx_parameters; shape (linear, square, slow_start_end, fast_start, fast_end) runs to the
        next point. Existing points between the first and last position are replaced. The curve
        before it stays; after it the last value holds, or later automation continues unchanged.
        Returns what each point means in the plugin ("2.3 kHz"): check that the sweep is large enough.
        """
        try:
            points = [AutomationPoint.model_validate(point) for point in points]
            if not 1 <= len(points) <= 1024:
                raise ValueError("Provide 1 to 1024 points")
            positions = [point.position for point in points]
            if any(b <= a for a, b in zip(positions, positions[1:])):
                raise ValueError("Positions must ascend")
            first, last = positions[0], positions[-1]
            with reapy.inside_reaper():
                track, name = _parameter(track_index, fx_index, param_index)
                native = _native_values(track, fx_index, param_index, [p.value for p in points])
                envelope = RPR.GetFXEnvelope(track, fx_index, param_index, True)
                if _is_null(envelope):
                    raise RuntimeError("REAPER did not create an envelope for this parameter")
                RPR.GetSetEnvelopeInfo_String(envelope, "ACTIVE", "1", True)
                count = RPR.CountEnvelopePoints(envelope)
                final = RPR.GetEnvelopePoint(envelope, count - 1, 0, 0, 0, 0, 0)[3] if count else 0.0
                before = _value_at(envelope, max(0.0, first - EDGE))
                after = _value_at(envelope, last + EDGE) if final > last + EDGE else None
                RPR.DeleteEnvelopePointRange(envelope, max(0.0, first - EDGE), last + EDGE)
                replaced = count - RPR.CountEnvelopePoints(envelope)
                if first >= EDGE:
                    _insert(envelope, first - EDGE, before, 0)
                for point, value in zip(points, native):
                    _insert(envelope, point.position, value, SHAPES.index(point.shape))
                if after is not None:
                    _insert(envelope, last + EDGE, after, 0)
                RPR.Envelope_SortPoints(envelope)
                written = [{"position": p.position, "value": p.value,
                            "formatted_value": _formatted(track, fx_index, param_index, v)}
                           for p, v in zip(points, native)]
            return {"success": True, "parameter": name, "points": written,
                    "points_replaced": replaced}
        except Exception as e:
            logger.exception("set_fx_automation failed")
            return {"success": False, "error": str(e)}

    @mcp.tool()
    def get_fx_automation(
        track_index: int, fx_index: int, param_index: int, offset: int = 0, limit: int = 256
    ) -> dict:
        """Read the automation points of one effect parameter, in time order.

        native_value is in the parameter's own unit; formatted_value is what the plugin shows.
        """
        try:
            if offset < 0 or not 1 <= limit <= 1024:
                raise ValueError("Nonnegative offset and limit 1–1024 required")
            with reapy.inside_reaper():
                track, name = _parameter(track_index, fx_index, param_index)
                envelope = RPR.GetFXEnvelope(track, fx_index, param_index, False)
                if _is_null(envelope):
                    return {"success": True, "parameter": name, "automated": False, "points": [],
                            "total_points": 0, "next_offset": None}
                active = RPR.GetSetEnvelopeInfo_String(envelope, "ACTIVE", "", False)[3] == "1"
                total = RPR.CountEnvelopePoints(envelope)
                end = min(offset + limit, total)
                points = []
                for index in range(offset, end):
                    _, _, _, position, value, shape, _, _ = RPR.GetEnvelopePoint(
                        envelope, index, 0, 0, 0, 0, 0)
                    points.append({
                        "position": position, "native_value": value,
                        "formatted_value": _formatted(track, fx_index, param_index, value),
                        "shape": SHAPES[shape] if shape < len(SHAPES) else "bezier"})
            return {"success": True, "parameter": name, "automated": active, "points": points,
                    "total_points": total, "next_offset": end if end < total else None}
        except Exception as e:
            logger.exception("get_fx_automation failed")
            return {"success": False, "error": str(e)}
