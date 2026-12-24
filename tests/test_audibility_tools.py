import numpy as np
import pytest

from reaper_mcp.audibility_tools import RATE, Span, TrackPlan, _levels, _peak_db, _verdict

LOUD, QUIET = np.full(1000, .5), np.zeros(1000)


def plan(**changes):
    base = {"index": 0, "name": "Bass", "muted": False, "has_instrument": True,
            "external_midi": False, "reaches_master": True, "spans": [Span(0, 1., 2.)],
            "notes_to": [], "sound_to": []}
    return TrackPlan(**{**base, **changes})


@pytest.mark.parametrize("changes, own, other, status", [
    ({}, LOUD, QUIET, "audible"),
    ({}, QUIET, LOUD, "silent"),
    ({"muted": True}, QUIET, QUIET, "muted"),
    ({"has_instrument": False, "notes_to": [1]}, QUIET, LOUD, "audible_through"),
    ({"has_instrument": False, "notes_to": [1]}, QUIET, QUIET, "silent"),
    ({"has_instrument": False, "external_midi": True}, QUIET, QUIET, "external_midi"),
    ({"reaches_master": False, "sound_to": [1]}, LOUD, LOUD, "audible"),
    ({"reaches_master": False, "sound_to": [1]}, LOUD, QUIET, "lost_after_track"),
    ({"reaches_master": False}, LOUD, QUIET, "lost_after_track"),
])
def test_status_of_a_track(changes, own, other, status):
    assert _verdict(plan(**changes), {1: own, 2: other}, 0., -60)["status"] == status


def test_one_silent_item_is_named():
    levels = np.concatenate([np.full(200, .5), np.zeros(800)])
    result = _verdict(plan(spans=[Span(0, 0., 1.), Span(1, 5., 6.)]), {1: levels}, 0., -60)
    assert result["status"] == "partly_silent"
    assert result["silent_items"] == [{"item_index": 1, "start": 5., "end": 6.}]


def test_levels_find_a_single_sample_in_a_long_file(tmp_path):
    import soundfile as sf
    audio = np.zeros((RATE * 12 + 7, 2))
    audio[RATE * 11, 1] = .5
    sf.write(tmp_path / "1.flac", audio, RATE, subtype="PCM_24")
    levels = _levels(tmp_path / "1.flac")
    assert _peak_db(levels, 0, 10.9) == -150
    assert _peak_db(levels, 11, 11.1) == -6.0
