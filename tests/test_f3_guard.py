"""F3 (New) must not wipe a form that has unsaved input.

Reported: F3 sits next to F4 (the lookup key), so while typing a PO the user
can hit F3 by accident and lose the header. F3 now refuses while the form is
dirty; F10 (save) and ESC (cancel) still work.
"""
import curses
import os
import sys

sys.path.insert(0, r"D:\dbnocode")
sys.path.insert(0, r"D:\dbnocode\tests")
os.chdir(r"D:\dbnocode")

import main as M
from dsl_lib import CompactDSLParser
from test_f4_lookup_smoke import FakeWin
import tui.layout as layout_mod
from tui.layout import LayoutRenderer

layout_mod.rectangle = lambda *a, **k: None

app = CompactDSLParser(M._load_dsl_with_includes("scripts/main.dsl")).parse()
layout = app["layouts"]["add_po"]


def renderer():
    win = FakeWin(44, 180)
    r = LayoutRenderer(win, app["forms"], app["grids"], layout, {}, {},
                       edit_context=None, db=None, app_grids=app["grids"])
    return r, win


def test_clean_form_allows_f3():
    r, win = renderer()
    assert r._has_unsaved_changes() is False
    FakeWin.keys = [curses.KEY_F3]
    assert r._run_form_loop() == "__new__"
    print("ok  clean form: F3 still starts a new record")


def test_dirty_form_blocks_f3():
    r, win = renderer()
    order_no = next(w for w in r.widgets
                    if getattr(w, "_field_id", "") == "order_no")
    order_no.set_value("19271-192")
    assert r._has_unsaved_changes() is True

    # F3 is swallowed, the loop keeps running and F10 then saves
    FakeWin.keys = [curses.KEY_F3, curses.KEY_F10]
    result = r._run_form_loop()
    assert result == "__save__", result
    assert "F3 New is disabled" in r._flash_msg, r._flash_msg
    print("ok  dirty form: F3 ignored, F10 still saves")


def test_typing_a_number_is_dirty_too():
    r, _win = renderer()
    field = next(w for w in r.widgets if getattr(w, "_field_id", "") == "order_no")
    r._initial_values["order_no"] = 1500
    field.set_value("1500.0")                 # same number, different text
    assert r._has_unsaved_changes() is False
    field.set_value("1501")
    assert r._has_unsaved_changes() is True
    print("ok  numeric formatting does not count as a change")


class NoSequenceWin(FakeWin):
    """getch() never returns a follow-up byte → ESC counts as a real press."""

    def getch(self):
        return -1


def test_dirty_form_asks_before_escaping():
    win = NoSequenceWin(44, 180)
    r = LayoutRenderer(win, app["forms"], app["grids"], layout, {}, {},
                       edit_context=None, db=None, app_grids=app["grids"])
    field = next(w for w in r.widgets if getattr(w, "_field_id", "") == "order_no")
    field.set_value("19271-192")

    asked = []
    r._confirm_action = lambda msg, title="Confirm": asked.append(msg) or False

    FakeWin.keys = [27, curses.KEY_F10]       # ESC -> "No", then F10 saves
    result = r._run_form_loop()
    assert asked, "no discard confirmation was shown"
    assert "Discard unsaved changes" in asked[0], asked
    assert result == "__save__", result
    print("ok  dirty form: ESC asks first and N keeps the input")


if __name__ == "__main__":
    test_clean_form_allows_f3()
    test_dirty_form_blocks_f3()
    test_typing_a_number_is_dirty_too()
    test_dirty_form_asks_before_escaping()
    print("ALL F3 GUARD TESTS PASSED")
