"""Reset All Data: it must actually zero item stock fields and clear the
transaction tables, quickly, and keep partial progress instead of rolling the
whole wipe back when something fails.
"""
import json
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

from dsl_lib.adapters import FirebirdAdapter, SQLiteAdapter  # noqa: E402
import dsl_lib.runner as runner_mod          # noqa: E402
from dsl_lib import lookup_cache             # noqa: E402
from dsl_lib.runner import ScriptRunner  # noqa: E402


class Host:
    """Minimal object exposing what the wipe code uses (no curses runner)."""

    WIPE_BATCH = ScriptRunner.WIPE_BATCH
    _table_exists = ScriptRunner._table_exists
    _wipe_flush = ScriptRunner._wipe_flush
    _wipe_update_table = ScriptRunner._wipe_update_table
    _wipe_ops = ScriptRunner._wipe_ops
    _execute_wipe = ScriptRunner._execute_wipe
    _refresh_lookup_cache = ScriptRunner._refresh_lookup_cache
    _drop_lookup_cache_after_bulk_write = (
        ScriptRunner._drop_lookup_cache_after_bulk_write)

    def __init__(self, db):
        self.db = db
        self.logged = []
        self.lookup_data = {}

    def _log(self, exc, context=""):
        self.logged.append((context, str(exc)))

    def _show_popup(self, stdscr, msg):
        self.logged.append(("popup", msg))

    def _load_lookups(self):
        return {}


class FakeWin:
    def __init__(self, h, w):
        self.h, self.w = h, w
        self.painted = []

    def border(self):
        pass

    def erase(self):
        pass

    def keypad(self, flag):
        pass

    def addstr(self, y, x, text, *attrs):
        self.painted.append(text)

    def refresh(self):
        pass


class FakeScr:
    def __init__(self, h=40, w=120):
        self.h, self.w = h, w

    def getmaxyx(self):
        return self.h, self.w

    def nodelay(self, flag):
        pass

    def getch(self):
        return ord(" ")

    def touchwin(self):
        pass

    def refresh(self):
        pass


def test_execute_wipe_shows_progress_and_does_not_crash(tmp_path, monkeypatch):
    """Regression: the old code raised KeyError (row[0]) and closed the app."""
    db = make_sqlite(tmp_path)
    host = Host(db)
    painted = []

    def fake_newwin(h, w, y, x):
        win = FakeWin(h, w)
        host.win = win
        return win

    monkeypatch.setattr(runner_mod.curses, "newwin", fake_newwin)
    ops = [("PO", {"type": "clear", "table": "po"}),
           ("Zero Item", {"type": "update", "table": "item",
                          "sets": {"on_hand": "0"}})]
    host._execute_wipe(FakeScr(), ops, [True, True])
    win = host.win
    text = " | ".join(win.painted)
    assert "Zero Item" in text, text
    assert "rows" in text, text
    assert "Done." in text, text
    assert {d["on_hand"] for d in items(db)} == {0}
    db.disconnect()


def test_execute_wipe_reports_error_instead_of_dying(tmp_path, monkeypatch):
    db = make_sqlite(tmp_path)
    host = Host(db)

    def boom(selected, progress=None):
        raise RuntimeError("network gone")

    host._wipe_ops = boom
    win_holder = {}

    def fake_newwin(h, w, y, x):
        win_holder["win"] = FakeWin(h, w)
        return win_holder["win"]

    monkeypatch.setattr(runner_mod.curses, "newwin", fake_newwin)
    host._execute_wipe(FakeScr(), [("PO", {"type": "clear", "table": "po"})],
                       [True])
    text = " | ".join(win_holder["win"].painted)
    assert "FAILED" in text, text
    assert "network gone" in text, text
    db.disconnect()





def make_sqlite(tmp_path):
    db = SQLiteAdapter(os.path.join(tmp_path, "wipe.db"))
    db.connect()
    for table in ("item", "item_lot", "item_card", "po", "po_line",
                  "warehouse_storage"):
        db.execute(f'CREATE TABLE IF NOT EXISTS "{table}" (data TEXT)')
    for i in range(1, 26):
        db.execute('INSERT INTO "item" (data) VALUES (?)',
                   (json.dumps({"part_no": f"P{i:03d}", "on_hand": 100,
                                "on_order": 50, "allocated": 10,
                                "back_order": 5, "available": 40}),))
    for _ in range(4):
        db.execute('INSERT INTO "po" (data) VALUES (?)',
                   (json.dumps({"po_number": "PO-1"}),))
    return db


def items(db):
    return [json.loads(r["data"]) for r in
            db.query('SELECT data FROM "item" ORDER BY rowid')]


def test_wipe_zeroes_item_fields_and_clears_tables(tmp_path):
    db = make_sqlite(tmp_path)
    host = Host(db)
    ops = [("PO", {"type": "clear", "table": "po"}),
           ("Zero Item (on_hand)",
            {"type": "update", "table": "item",
             "sets": {"on_hand": "0", "on_order": "0", "allocated": "0",
                      "back_order": "0", "available": "0"}})]
    results, failed = Host._wipe_ops(host, ops)

    assert failed == 0, results
    assert db.query('SELECT rowid FROM "po"') == []
    docs = items(db)
    assert len(docs) == 25
    assert {d["on_hand"] for d in docs} == {0}
    assert {d["on_order"] for d in docs} == {0}
    assert {d["available"] for d in docs} == {0}
    db.disconnect()


def test_missing_table_is_skipped_not_fatal(tmp_path):
    db = make_sqlite(tmp_path)
    host = Host(db)
    ops = [("Nope", {"type": "clear", "table": "no_such_table"}),
           ("Zero Item", {"type": "update", "table": "item",
                          "sets": {"on_hand": "0"}})]
    results, failed = Host._wipe_ops(host, ops)

    assert failed == 0, results
    assert results[0][1] == "skip", results
    assert {d["on_hand"] for d in items(db)} == {0}
    db.disconnect()


def test_progress_reports_row_counts(tmp_path):
    db = make_sqlite(tmp_path)
    host = Host(db)
    seen = []
    Host._wipe_ops(
        host,
        [("Zero Item", {"type": "update", "table": "item",
                        "sets": {"on_hand": "0"}})],
        progress=lambda kind, label, payload: seen.append((kind, payload)))
    assert ("rows", (0, 25)) in seen, seen
    assert seen[-1] == ("rows", (25, 25)), seen
    db.disconnect()


def test_second_run_skips_unchanged_rows(tmp_path):
    db = make_sqlite(tmp_path)
    host = Host(db)
    ops = [("Zero Item", {"type": "update", "table": "item",
                          "sets": {"on_hand": "0"}})]
    ScriptRunner._wipe_ops(host, ops)
    seen = []
    ScriptRunner._wipe_ops(host, ops, progress=lambda k, l, p: seen.append(p))
    # every row already 0 -> no update needed, but the scan still completes
    assert seen[-1] == (25, 25)
    assert {d["on_hand"] for d in items(db)} == {0}
    db.disconnect()


def test_firebird_wipe_3000_rows_is_quick():
    path = os.path.join(tempfile.mkdtemp(), "wipe.fdb")
    try:
        db = FirebirdAdapter("localhost", 3050, path, "sysdba", "masterkey")
    except Exception as exc:                     # pragma: no cover
        pytest.skip(f"Firebird unavailable: {exc}")
    db.connect()
    try:
        db.execute('CREATE TABLE IF NOT EXISTS "item" (data TEXT)')
        db.execute('CREATE TABLE IF NOT EXISTS "po" (data TEXT)')
        db.begin()
        for i in range(1, 3001):
            db.execute('INSERT INTO "item" (data) VALUES (?)',
                       (json.dumps({"part_no": f"T{i:05d}", "on_hand": 100,
                                    "on_order": 50, "available": 40}),))
        db.commit()
        host = Host(db)
        started = time.time()
        results, failed = ScriptRunner._wipe_ops(
            host,
            [("PO", {"type": "clear", "table": "po"}),
             ("Zero Item", {"type": "update", "table": "item",
                            "sets": {"on_hand": "0", "on_order": "0",
                                     "available": "0"}})])
        elapsed = time.time() - started
        assert failed == 0, results
        row = db.query('SELECT COUNT(*) AS n FROM "item" '
                       'WHERE "data" LIKE \'%"on_hand": 0%\'' )[0]
        assert row["n"] == 3000, row
        assert elapsed < 90, f"wipe took {elapsed:.1f}s"
        print(f"firebird wipe 3000 rows: {elapsed:.1f}s")
    finally:
        db.disconnect()
        shutil.rmtree(os.path.dirname(path), ignore_errors=True)

def test_wipe_refreshes_lookup_cache(tmp_path):
    """The listing must not keep showing pre-reset on_hand from the row cache."""
    db = make_sqlite(tmp_path)
    host = Host(db)
    key = f"testwipe{tmp_path.name}"
    host._lookup_cache_key = key
    host.lookup_data = {"item": [{"part_no": "P1", "on_hand": 100}]}
    host._lookup_lazy = {"item"}
    host._lookups_dirty = False
    old_rows = [{"part_no": "P1", "on_hand": 100, "rowid": i}
                for i in range(1, 26)]
    lookup_cache.save(key, "item", 25, 25, old_rows)
    try:
        Host._wipe_ops(host, [("Zero Item", {"type": "update", "table": "item",
                                             "sets": {"on_hand": "0"}})])
        rows = lookup_cache.load(key, "item", 25, 25)
        assert rows is not None, "cache entry should be rewritten"
        assert {r["on_hand"] for r in rows} == {0}, rows[:3]
        assert "item" not in host.lookup_data
        assert host._lookups_dirty is True
    finally:
        lookup_cache.invalidate(key, "item")
        db.disconnect()


def test_wipe_clear_invalidates_cache(tmp_path):
    db = make_sqlite(tmp_path)
    host = Host(db)
    key = f"testwipe{tmp_path.name}"
    host._lookup_cache_key = key
    lookup_cache.save(key, "po", 1, 1, [{"po_number": "PO-1", "rowid": 1}])
    try:
        Host._wipe_ops(host, [("PO", {"type": "clear", "table": "po"})])
        assert lookup_cache.load(key, "po", 1, 1) is None
    finally:
        lookup_cache.invalidate(key, "po")
        db.disconnect()

def test_lookup_cache_clear_removes_only_that_company(tmp_path):
    key = f"cleartest{tmp_path.name}"
    other = key + "other"
    lookup_cache.save(key, "item", 1, 1, [{"rowid": 1}])
    lookup_cache.save(key, "po", 1, 1, [{"rowid": 1}])
    lookup_cache.save(other, "item", 1, 1, [{"rowid": 1}])
    try:
        assert lookup_cache.clear(key) == 2
        assert lookup_cache.load(key, "item", 1, 1) is None
        assert lookup_cache.load(other, "item", 1, 1) is not None
    finally:
        lookup_cache.invalidate(other, "item")


def test_bulk_write_hook_drops_cache_and_memory(tmp_path):
    host = Host(None)
    key = f"bulktest{tmp_path.name}"
    host._lookup_cache_key = key
    host.lookup_data = {"item": [{"rowid": 1}]}
    host._lookup_lazy = {"item"}
    host._lookups_dirty = False
    lookup_cache.save(key, "item", 1, 1, [{"rowid": 1}])
    try:
        host._drop_lookup_cache_after_bulk_write()
        assert lookup_cache.load(key, "item", 1, 1) is None
        assert host.lookup_data == {}
        assert host._lookup_lazy == set()
        assert host._lookups_dirty is True
    finally:
        lookup_cache.clear(key)

