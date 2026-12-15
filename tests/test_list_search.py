"""Listing grids: LISTVIEW toggle + local free-text search.

Covers the Warehouse Storage request: an option to show every row or only
rows that still have a balance, and a local search that filters the already
loaded rows (no database round-trip).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import curses                                 # noqa: E402

# Headless: Grid.__init__ touches these curses entry points.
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


ROWS = [
    {"rowid": 1, "part_no": "201227", "part_name": "Mini Screw 2.5mm",
     "customer": "ESTECH", "balance": 1500, "picked": 0},
    {"rowid": 2, "part_no": "212677", "part_name": "Flat surface screw",
     "customer": "SEAGTH", "balance": 750000, "picked": 0},
    {"rowid": 3, "part_no": "212753", "part_name": "Fasting O-ring",
     "customer": "ESTECH", "balance": 0, "picked": 750000},
    {"rowid": 4, "part_no": "209813", "part_name": "Thin Metal Fastener",
     "customer": "SEAGTH", "balance": 195000, "picked": 0},
]


def _grid():
    cols = [
        GridColumn("part_no", "Part No", 14, ["ro"]),
        GridColumn("part_name", "Part Name", 30, ["ro"]),
        GridColumn("customer", "Customer", 10, ["ro"]),
        GridColumn("balance", "Balance", 10, ["num", "ro"]),
        GridColumn("picked", "Picked", 10, ["num", "ro"]),
    ]
    return Grid(FakeWin(), cols, [dict(r) for r in ROWS],
                start_y=3, start_x=2, show_totals=False)


def _visible(grid):
    return [grid._view_row(i)["part_no"] for i in range(len(grid._view_indices))]


def test_search_matches_any_column():
    g = _grid()
    g.set_search("ring")
    assert _visible(g) == ["212753"], _visible(g)
    g.set_search("estech")                       # customer column, case-insensitive
    assert _visible(g) == ["201227", "212753"], _visible(g)
    g.set_search("750000")                       # numeric column
    assert _visible(g) == ["212677", "212753"], _visible(g)
    print("ok  search matches any column (text, customer, number)")


def test_search_clear_restores_every_row():
    g = _grid()
    g.set_search("estech")
    assert len(g._view_indices) == 2
    g.set_search("")
    assert _visible(g) == ["201227", "212677", "212753", "209813"], _visible(g)
    print("ok  clearing the search restores all rows")


def test_search_combines_with_column_filter():
    g = _grid()
    g.columns[2].filter_text = "ESTECH"          # per-column F7 filter
    g._rebuild_view()
    assert _visible(g) == ["201227", "212753"], _visible(g)
    g.set_search("screw")                        # + free-text search
    assert _visible(g) == ["201227"], _visible(g)
    g.set_search("")
    assert _visible(g) == ["201227", "212753"], _visible(g)
    print("ok  search composes with the column filter")


def test_balance_view_filter_exists_for_warehouse_storage():
    import main as M
    from dsl_lib import CompactDSLParser
    app = CompactDSLParser(M._load_dsl_with_includes("scripts/main.dsl")).parse()
    views = app["grids"]["warehouse_storage_grid"].get("list_views", [])
    labels = [v["label"] for v in views]
    assert labels == ["View All", "View pending Balance"], labels
    assert views[0]["filter"] in ("*", ""), views[0]
    assert views[1]["filter"].strip() == "balance > 0", views[1]
    print("ok  warehouse storage LISTVIEWs:", labels)


def test_view_filter_keeps_only_rows_with_balance():
    """The "View pending Balance" filter really drops fully picked rows."""
    import json
    import tempfile

    from dsl_lib.adapters import SQLiteAdapter
    from dsl_lib.runner import ScriptRunner

    class Host:
        _load_grid_data = ScriptRunner._load_grid_data
        _cached_master_docs = ScriptRunner._cached_master_docs
        _view_filter_ok = staticmethod(ScriptRunner._view_filter_ok)
        _reload_one_lookup = ScriptRunner._reload_one_lookup
        _lookup_stats = ScriptRunner._lookup_stats
        _read_lookup_table = ScriptRunner._read_lookup_table
        _parse_lookup_rows = ScriptRunner._parse_lookup_rows
        _effective_cache_key = ScriptRunner._effective_cache_key
        _log = staticmethod(lambda *a, **k: None)
        _lookup_cache_key = ''
        _lookup_failed = set()
        lookup_data = {}
        app = {"grids": {"warehouse_storage_grid": {
            "parent": "warehouse_storage_form"}}}
        db_connect_error = None
        is_fallback = False

    tmp = tempfile.mkdtemp()
    db = SQLiteAdapter(os.path.join(tmp, "wh.db"))
    db.execute('CREATE TABLE IF NOT EXISTS "warehouse_storage" (data TEXT)')
    for part, balance in (("201227", 1500), ("212677", 750000), ("212753", 0)):
        db.execute('INSERT INTO "warehouse_storage" (data) VALUES (?)',
                   (json.dumps({"part_no": part, "balance": balance}),))
    host = Host()
    host.db = db

    all_rows = host._load_grid_data("warehouse_storage_grid")
    only = host._load_grid_data("warehouse_storage_grid", view_filter="balance > 0")
    db.disconnect()
    assert len(all_rows) == 3, all_rows
    assert [r["part_no"] for r in only] == ["201227", "212677"], only
    print("ok  'balance > 0' keeps 2 of 3 rows")


if __name__ == "__main__":
    for fn in (test_search_matches_any_column,
               test_search_clear_restores_every_row,
               test_search_combines_with_column_filter,
               test_balance_view_filter_exists_for_warehouse_storage,
               test_view_filter_keeps_only_rows_with_balance):
        fn()
    print("ALL LIST SEARCH TESTS PASSED")
