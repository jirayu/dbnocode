"""Reports serve document tables from the validated row cache.

Regression for "Stock Value report hangs on Firebird": the report engine read
every row over the network on each open (one round trip per row on fdb). The
report loader now reuses the lookup row cache (COUNT/MAX validated), populating
it once on a miss.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dsl_lib import lookup_cache                  # noqa: E402
from dsl_lib.adapters import SQLiteAdapter        # noqa: E402
from dsl_lib.report_engine import load_report_data  # noqa: E402
from dsl_lib.runner import ScriptRunner           # noqa: E402


class Host:
    _lookup_stats = ScriptRunner._lookup_stats
    _read_lookup_table = ScriptRunner._read_lookup_table
    _parse_lookup_rows = ScriptRunner._parse_lookup_rows
    _reload_one_lookup = ScriptRunner._reload_one_lookup
    _report_rows = ScriptRunner._report_rows
    _lookup_docs_from_cache = staticmethod(
        ScriptRunner._lookup_docs_from_cache)

    def __init__(self, db, key):
        self.db = db
        self._lookup_cache_key = key
        self._lookup_failed = set()
        self.logged = []
        self.full_reads = 0

    def _log(self, exc, context=""):
        self.logged.append((context, str(exc)))

    def _effective_cache_key(self):
        return self._lookup_cache_key


def make_db(path):
    db = SQLiteAdapter(path)
    db.connect()
    db.execute('CREATE TABLE IF NOT EXISTS "item" (data TEXT)')
    for i in range(1, 6):
        doc = {"part_no": f"P{i:03d}", "part_name": f"Part {i}",
               "category": "Raw", "uom": "EA", "on_hand": 10,
               "unit_cost": 2, "udf": {"extra": "x"}}
        db.execute('INSERT INTO "item" (data) VALUES (?)', (json.dumps(doc),))
    return db


def test_report_rows_match_load_report_data(tmp_path):
    db = make_db(os.path.join(tmp_path, "r.db"))
    key = f"report{tmp_path.name}"
    host = Host(db, key)
    try:
        rows = host._report_rows("item", "docs")
        expected = load_report_data(db, "item", mode="docs")
        assert len(rows) == len(expected) == 5
        for a, b in zip(rows, expected):
            assert a["part_no"] == b["part_no"]
            assert a["_rowid"] == b["_rowid"]
            assert a["extra"] == b["extra"]       # udf flattened
    finally:
        lookup_cache.invalidate(key, "item")
        db.disconnect()


def test_second_report_open_uses_cache_without_full_read(tmp_path):
    db = make_db(os.path.join(tmp_path, "r.db"))
    key = f"report2{tmp_path.name}"
    host = Host(db, key)
    try:
        host._report_rows("item", "docs")          # miss: reads + caches
        assert lookup_cache.load(key, "item", 5, 5) is not None

        # Break full-table reads: the cached path must not need them
        original = db.query

        def guarded(sql, params=()):
            if 'SELECT rowid, data FROM "item"' in sql:
                raise AssertionError("full item read on a cached report")
            return original(sql, params)

        db.query = guarded
        rows = host._report_rows("item", "docs")
        assert len(rows) == 5 and rows[0]["part_no"] == "P001"
    finally:
        lookup_cache.invalidate(key, "item")
        db.disconnect()


def test_lines_mode_still_reads_live_data(tmp_path):
    db = make_db(os.path.join(tmp_path, "r.db"))
    key = f"report3{tmp_path.name}"
    host = Host(db, key)
    try:
        rows = host._report_rows("item", "lines")
        assert len(rows) == 5
    finally:
        lookup_cache.invalidate(key, "item")
        db.disconnect()
