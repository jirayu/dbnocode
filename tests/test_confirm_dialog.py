"""Confirmation dialog layout: multi-line messages must stay inside the box."""
import curses
import os
import sys

sys.path.insert(0, r"D:\dbnocode")
sys.path.insert(0, r"D:\dbnocode\tests")
os.chdir(r"D:\dbnocode")

from test_f4_lookup_smoke import FakeWin      # noqa: E402
import tui.layout as layout_mod               # noqa: E402
from tui.layout import LayoutRenderer         # noqa: E402

created = []
drawn = []          # survives the dialog's final erase()


class DialogWin(FakeWin):
    def __init__(self, h=40, w=180):
        super().__init__(h, w)
        self.h, self.w = h, w
        created.append(self)

    def border(self):
        pass

    def erase(self):
        pass          # keep what was drawn so the test can inspect it

    def addstr(self, y, x, text, *_attr):
        drawn.append((self, int(y), int(x), str(text)))


curses.newwin = lambda h, w, y, x: DialogWin(h, w)


class Host:
    _confirm_action = LayoutRenderer._confirm_action

    def __init__(self, keys):
        FakeWin.keys = list(keys)
        self.stdscr = FakeWin(40, 180)
        self.stdscr.touchwin = lambda: None
        self.stdscr.refresh = lambda: None


def run(message, keys):
    created.clear()
    drawn.clear()
    host = Host(keys)
    ok = host._confirm_action(message, title="Confirm Cancel")
    return ok, (created[-1] if created else None)


def test_multiline_message_is_one_row_per_line():
    ok, win = run("Discard unsaved changes?\nF10 saves, Y discards, N/ESC stays.", [ord('n')])
    assert ok is False
    rows = {}
    for (_w, y, x, text) in drawn:
        rows.setdefault(y, []).append((x, text))
    assert 2 in rows and 3 in rows, rows          # two message rows, not one
    assert rows[2][0][1].startswith("Discard unsaved changes?"), rows[2]
    assert rows[3][0][1].startswith("F10 saves, Y discards"), rows[3]
    # every message row is padded to the same inner width -> straight bar
    widths = {len(text) for y in (2, 3) for (x, text) in rows[y]}
    assert len(widths) == 1, widths
    assert rows[2][0][0] == 2 and rows[3][0][0] == 2, rows
    print("ok  two message lines drawn on rows 2 and 3, same width, x=2")


def test_hint_row_is_inside_the_box():
    ok, win = run("Delete selected row?", [ord('y')])
    assert ok is True
    h, box_w = win.h, win.w
    hint_rows = [y for (_w, y, x, text) in drawn if "N / ESC" in str(text)]
    assert hint_rows == [h - 2], hint_rows
    for (_w, y, x, text) in drawn:
        assert x + len(str(text)) <= box_w, (y, x, text, box_w)
    print("ok  hint sits on the row above the bottom border, inside the box")


def test_other_keys_are_ignored_until_n_or_y():
    ok, _win = run("Delete?", [ord('x'), curses.KEY_F5, ord('N')])
    assert ok is False
    ok2, _win2 = run("Delete?", [curses.KEY_F3, ord('Y')])
    assert ok2 is True
    print("ok  stray keys ignored; Y accepts, N declines")


def test_narrow_terminal_truncates_instead_of_overflowing():
    created.clear()
    drawn.clear()
    host = Host([ord('n')])
    host.stdscr = FakeWin(12, 40)

    class Narrow(FakeWin):
        def getmaxyx(self):
            return (12, 40)

    host.stdscr.getmaxyx = lambda: (12, 40)
    ok = host._confirm_action("A very long message that cannot possibly fit\n"
                              "second line also long", title="Confirm Cancel")
    win = created[-1]
    assert ok is False
    for (_w, y, x, text) in drawn:
        assert x + len(str(text)) <= win.w, (y, x, text, win.w)
    print("ok  40-column terminal: text truncated to the box")


if __name__ == "__main__":
    test_multiline_message_is_one_row_per_line()
    test_hint_row_is_inside_the_box()
    test_other_keys_are_ignored_until_n_or_y()
    test_narrow_terminal_truncates_instead_of_overflowing()
    print("ALL CONFIRM DIALOG TESTS PASSED")
