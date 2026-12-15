"""Listing grid geometry: no wasted top row and no status-line overlap.

Regression for the report "grid should move up one line to stop wasting top
space and see the bottom line not blocked by the status line": the grid kept a
blank spacer row under the outer frame, and its bottom border was drawn on the
same row as the "Rows: ... Page x/y" info line.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import curses                                 # noqa: E402

curses.mousemask = lambda _m: 0
curses.color_pair = lambda _n: 0
curses.curs_set = lambda _n: 0

from tui.cxgrid import Grid, GridColumn      # noqa: E402
from tui.layout import LayoutRenderer        # noqa: E402


class FakeWin:
    def __init__(self, h=46, w=200):
        self.h, self.w = h, w

    def getmaxyx(self):
        return (self.h, self.w)

    def addstr(self, *a, **k):
        pass

    def erase(self):
        pass

    def refresh(self):
        pass

    def move(self, *a, **k):
        pass

    def getch(self):
        return 27


def _grid(win, start_y=5):
    cols = [GridColumn("part_no", "Part No", 14, ["ro"])]
    return Grid(win, cols, [{"rowid": 1, "part_no": "P0001"}],
                start_y=start_y, start_x=2, show_totals=False)


def test_listing_grid_reserves_both_status_rows():
    win = FakeWin(46, 200)
    g = _grid(win)
    g.update_dimensions()
    # header + separator (2) above, bottom border + info row + hotkey row (3)
    # below the data rows.
    assert g.visible_rows == 46 - 5 - 2 - 3, g.visible_rows
    bottom_border = g.start_y + 2 + g.visible_rows
    assert bottom_border == 46 - 3, bottom_border
    assert bottom_border < 46 - 2          # clear of the info/legend row
    print("ok  grid bottom border sits above the info and hotkey rows")


def test_embedded_grid_keeps_tight_below_reserve():
    win = FakeWin(40, 120)
    cols = [GridColumn("part_no", "Part No", 14, ["ro"])]
    g = Grid(win, cols, [{"rowid": 1, "part_no": "P1"}],
             start_y=2, start_x=1, max_height=20, show_totals=False)
    g.update_dimensions()
    # embedded grids draw no status rows: only the bottom border is reserved
    assert g.visible_rows == min(40, 2 + 20) - 2 - 2 - 1, g.visible_rows
    print("ok  embedded grid still reserves only its bottom border")


class RendererStub:
    _build_col_flags = staticmethod(LayoutRenderer._build_col_flags)


def test_listing_with_banner_starts_one_row_higher():
    r = RendererStub()
    r.stdscr = FakeWin(46, 200)
    r._banner_h = 3
    r.layout_def = {
        "title": "Item Master List",
        "fields": {"item_grid": {"y": 3, "x": 2, "height": 18}},
    }
    r.grid_defs = {
        "item_grid": {"columns": [{"id": "part_no", "width": 12}]},
    }
    r.grid_data = {"item_grid": [{"rowid": 1, "part_no": "P0001"}]}
    r.column_configs = {}
    r.sort_configs = {}
    r.cxgrids = []
    r.basic_grids = []
    r.udf_panel = None
    r.user_level = 0
    LayoutRenderer._init_grids(r)
    assert r.cxgrids, "listing grid was not created"
    grid = r.cxgrids[0]
    # placement y=3 + banner height 3 - 1 removed spacer row = 5
    assert grid.start_y == 5, grid.start_y
    assert grid.start_y - 1 == r._banner_h + 1   # grid border right under frame
    grid.update_dimensions()
    data_start = grid.start_y + 2
    assert data_start + grid.visible_rows <= r.stdscr.h - 3
    print("ok  banner grid moves up one row and stays clear of the footer rows")


def test_no_banner_keeps_original_placement():
    r = RendererStub()
    r.stdscr = FakeWin(40, 120)
    r._banner_h = 0
    r.layout_def = {"fields": {"g": {"y": 3, "x": 2, "height": 18}}}
    r.grid_defs = {"g": {"columns": [{"id": "part_no", "width": 12}]}}
    r.grid_data = {"g": [{"rowid": 1, "part_no": "P0001"}]}
    r.column_configs = {}
    r.sort_configs = {}
    r.cxgrids = []
    r.basic_grids = []
    r.udf_panel = None
    r.user_level = 0
    LayoutRenderer._init_grids(r)
    assert r.cxgrids[0].start_y == 3
    print("ok  no-banner layout keeps y=3")


if __name__ == "__main__":
    for fn in (test_listing_grid_reserves_both_status_rows,
               test_embedded_grid_keeps_tight_below_reserve,
               test_listing_with_banner_starts_one_row_higher,
               test_no_banner_keeps_original_placement):
        fn()
