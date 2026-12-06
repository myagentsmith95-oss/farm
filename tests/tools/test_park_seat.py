"""Park tool: proven wires, recents fails closed without compensation."""

from farm.app import parse_touch_comp

COMP = parse_touch_comp(["s=1080,2220,-1563,0.128448,0,0.067749"])["s"]


def test_recents_wire_uses_compensation():
    from tools.park_seat import wire_recents

    assert wire_recents((494, 1080), COMP) == "TAP 199 1040"


def test_recents_without_comp_fails_closed():
    import pytest

    from tools.park_seat import wire_recents

    with pytest.raises(ValueError, match="touch-comp"):
        wire_recents((494, 1080), None)


def test_close_all_wire_is_corrected_value():
    from tools.park_seat import wire_close_all

    assert wire_close_all() == "TAP 247 813"
