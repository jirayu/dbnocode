"""Listing paging: Page Up/Down scrolls a full page (like nocoder/Textual).

The old implementation moved the cursor a page ahead but scrolled the view by
one line, so Page Down felt like the cursor jumping and the screen standing
still. Paging now keeps the cursor's screen line and moves the viewport.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import curses                                 # noqa: E402

curses.mousemask = lambda _m: 0
curses.color_pair = lambda _n: 0
curses.curs_set = lambda _n: 0

from tui.cxgrid import Grid, GridColumn      # noqa: E402


class FakeWin:
    def __init__(self, h=30, w=160):
        self.h, self.w = h, w

    def getmaxyx(self):
        return (self.h, self.w)

    def addstr(self, *a, **k):
        pass

    def erase(self):
        pass

    def refresh(self):
        pass

    def move(self, *a):
        pass

    def getch(self):
        return 27


ROWS = [{"rowid": i, "part_no": f"P{i:04d}", "part_name": f"Part {i}"}
        for i in range(1, 98)]          # 97 rows


def _grid(visible=20):
    cols = [
        GridColumn("part_no", "Part No", 14, ["ro"]),
        GridColumn("part_name", "Part Name", 30, ["ro"]),
    ]
    g = Grid(FakeWin(), cols, [dict(r) for r in ROWS],
             start_y=3, start_x=2, show_totals=False)
    g.visible_rows = visible          # normally set by draw()
    g.scroll_offset = 0
    g.row = 0
    return g


def test_page_down_scrolls_a_full_page():
    g = _grid(20)
    g.page_down()
    assert g.scroll_offset == 20, g.scroll_offset
    assert g.row == 20, g.row
    g.page_down()
    assert g.scroll_offset == 40, g.scroll_offset
    assert g.row == 40, g.row
    print("ok  PgDn: viewport moves one page, cursor keeps its line")


def test_page_down_stops_on_last_page_and_moves_cursor():
    g = _grid(20)
    for _ in range(10):
        g.page_down()
    assert g.scroll_offset == 97 - 20, g.scroll_offset
    assert g.row == 96, g.row
    g.page_down()                       # extra press: cursor to last row
    assert g.scroll_offset == 77, g.scroll_offset
    assert g.row == 96, g.row
    print("ok  PgDn at the end: viewport clamps, cursor lands on the last row")


def test_page_up_scrolls_back_and_keeps_relative_line():
    g = _grid(20)
    for _ in range(5):
        g.page_down()
    g.page_up()
    assert g.scroll_offset == 57, g.scroll_offset
    assert g.row == 76, g.row            # was at relative line 19
    for _ in range(10):
        g.page_up()
    assert g.scroll_offset == 0, g.scroll_offset
    assert g.row == 0, g.row
    print("ok  PgUp: symmetric, never scrolls above the first row")


def test_home_and_end():
    g = _grid(20)
    g.go_end()
    assert g.row == 96 and g.scroll_offset == 77, (g.row, g.scroll_offset)
    g.go_home()
    assert g.row == 0 and g.scroll_offset == 0, (g.row, g.scroll_offset)
    print("ok  Home/End jump to first/last row")


def test_search_keeps_paging_sane():
    g = _grid(20)
    g.set_search("Part 1")              # matches Part 1, Part 10..19, Part 100s
    g.page_down()
    assert g.scroll_offset <= max(0, len(g._view_indices) - g.visible_rows)
    assert 0 <= g.row < len(g._view_indices)
    print("ok  paging after search stays in range")


class RecordingWin(FakeWin):
    def __init__(self, h=30, w=160):
        super().__init__(h, w)
        self.text = []

    def addstr(self, y, x, s, *a, **k):
        self.text.append(str(s))

    def clear(self):
        pass

    def nodelay(self, _flag):
        pass

    def getch(self):
        return -1

    def get_wch(self):
        return "\x1b"


def test_listing_info_line_shows_page_number():
    """_run_grid_loop paints 'Page 1/5' and 'PgUp/PgDn: Page'."""
    from tui.layout import LayoutRenderer

    win = RecordingWin()
    g = _grid(20)

    class Dummy:
        stdscr = win
        cxgrids = [g]
        grid_defs = {}
        layout_def = {"crud_tabs": [{"grid": "x"}]}

        def _draw_frame(self):
            pass

        def _draw_buttons(self):
            pass

        def _draw_hotkey_bar(self, *_a, **_k):
            pass

        def _prompt_search(self, *_a, **_k):
            return None

    LayoutRenderer._run_grid_loop(Dummy())
    joined = " ".join(win.text)
    assert "Page 1/5" in joined, joined[-300:]
    assert "PgUp/PgDn: Page" in joined, joined[-300:]
    print("ok  info line: Page 1/5 + key hint")


if __name__ == "__main__":
    print("Run with pytest: python -m pytest tests/test_grid_paging.py -q")
