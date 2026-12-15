"""Lookup loading: big tables are lazy + disk-cached, small ones eager.

A 3,000-row item table over a WAN Firebird costs ~1 minute because fdb
fetches one row per round trip; loading it at every company switch made the
TUI look frozen. Small tables still load eagerly, big ones are served from the
per-company cache (validated by count/max rowid) or loaded on first use.
"""
import json
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

from dsl_lib import lookup_cache                      # noqa: E402
from dsl_lib.runner import ScriptRunner               # noqa: E402

KEY = "TestCo|firebird|1.2.3.4|3050|c:\\db\\t.fdb||||"


class FakeDB:
    def __init__(self, tables):
        self.tables = tables          # {table: [docs]}
        self.reads = []

    def query(self, sql, params=()):
        if "COUNT(*)" in sql.upper():
            for table, docs in self.tables.items():
                if f'"{table}"' in sql:
                    mx = max([d.get("rowid", 0) for d in docs] or [0])
                    return [{"n": len(docs), "mx": mx}]
        for table, docs in self.tables.items():
            if f'SELECT rowid, data FROM "{table}"' in sql:
                self.reads.append(table)
                return [{"rowid": d.get("rowid"),
                         "data": json.dumps(d)} for d in docs]
        raise AssertionError(sql)

    def query_many(self, queries):
        return [self.query(sql) for sql, _p in queries]


def make_runner(tables, monkeypatch, cache_dir):
    monkeypatch.setattr(lookup_cache, "_cache_dir",
                        lambda: pathlib.Path(cache_dir))
    runner = ScriptRunner.__new__(ScriptRunner)
    runner.app = {"forms": {"item_form": [{"id": "part_no", "lookup": "item"}],
                            "po_form": [{"id": "vendor", "lookup": "vendor"}]},
                  "grids": {}}
    runner.db = FakeDB(tables)
    runner.lookup_data = {}
    runner._lookup_cache_key = KEY
    runner._lookup_failed = set()
    runner._lookup_lazy = set()
    runner._lookup_reload_at = 0.0
    runner._log = lambda *_a, **_k: None
    return runner


def item_docs(n):
    return [{"rowid": i, "part_no": f"TST-{i:05d}", "part_name": f"Item {i}"}
            for i in range(1, n + 1)]


@pytest.fixture
def cache_dir():
    path = tempfile.mkdtemp()
    yield path


def test_small_table_loads_eagerly_big_one_is_lazy(monkeypatch, cache_dir):
    tables = {"item": item_docs(900), "vendor": [{"rowid": 1, "code": "V1"}]}
    r = make_runner(tables, monkeypatch, cache_dir)
    lookups = r._load_lookups()
    assert len(lookups["vendor"]) == 1, lookups["vendor"]
    assert lookups["item"] == [], lookups["item"]
    assert "item" in r._lookup_lazy
    assert "item" not in r.db.reads, r.db.reads
    print("ok  connect: small tables eager, item deferred (no 900-row read)")


def test_big_table_loads_on_demand_then_from_cache(monkeypatch, cache_dir):
    tables = {"item": item_docs(900)}
    r = make_runner(tables, monkeypatch, cache_dir)
    rows = r._reload_lookups("item")
    assert len(rows["item"]) == 900, len(rows["item"])
    assert r.db.reads == ["item"], r.db.reads

    r2 = make_runner(tables, monkeypatch, cache_dir)
    rows2 = r2._reload_lookups("item")
    assert len(rows2["item"]) == 900, len(rows2["item"])
    assert r2.db.reads == [], r2.db.reads     # served from disk cache
    print("ok  item: read once, second session served from cache")


def test_cache_invalidates_when_rows_change(monkeypatch, cache_dir):
    tables = {"item": item_docs(900)}
    r = make_runner(tables, monkeypatch, cache_dir)
    r._reload_lookups("item")
    tables["item"].append({"rowid": 901, "part_no": "TST-00901",
                           "part_name": "new"})
    r2 = make_runner(tables, monkeypatch, cache_dir)
    rows = r2._reload_lookups("item")
    assert len(rows["item"]) == 901, len(rows["item"])
    assert r2.db.reads == ["item"], r2.db.reads
    print("ok  a new row (count/max change) invalidates the cache")


def test_app_save_updates_cache_and_memory(monkeypatch, cache_dir):
    tables = {"item": item_docs(900)}
    r = make_runner(tables, monkeypatch, cache_dir)
    r._reload_lookups("item")
    doc = {"part_no": "TST-00901", "part_name": "added"}
    tables["item"].append({"rowid": 901, **doc})
    r._cache_lookup_row("item", 901, doc)
    cached = lookup_cache.load(KEY, "item", 901, 901)
    assert cached is not None and len(cached) == 901, cached
    assert len(r.lookup_data["item"]) == 901, len(r.lookup_data["item"])
    # and the next session reads the updated cache without touching the DB
    r2 = make_runner(tables, monkeypatch, cache_dir)
    rows = r2._reload_lookups("item")
    assert len(rows["item"]) == 901 and not r2.db.reads, (len(rows["item"]), r2.db.reads)
    print("ok  save patches cache + memory (no full reload, no DB read)")


def test_force_reload_ignores_cache(monkeypatch, cache_dir):
    tables = {"item": item_docs(900)}
    r = make_runner(tables, monkeypatch, cache_dir)
    r._reload_lookups("item")
    r2 = make_runner(tables, monkeypatch, cache_dir)
    rows = r2._reload_lookups("item", force=True)
    assert len(rows["item"]) == 900
    assert r2.db.reads == ["item"], r2.db.reads
    print("ok  force=True bypasses the cache")


def test_listing_grid_uses_the_row_cache(monkeypatch, cache_dir):
    """Opening Item Master must not re-read 3,000 rows from the DB."""
    import tempfile

    from dsl_lib.adapters import SQLiteAdapter

    path = os.path.join(tempfile.mkdtemp(), "grid.db")
    db = SQLiteAdapter(path)
    db.execute('CREATE TABLE IF NOT EXISTS "item" (data TEXT)')
    for i in range(1, 51):
        db.execute('INSERT INTO "item" (data) VALUES (?)',
                   (json.dumps({"part_no": f"TST-{i:05d}", "on_hand": i}),))

    monkeypatch.setattr(lookup_cache, "_cache_dir", lambda: pathlib.Path(cache_dir))
    runner = ScriptRunner.__new__(ScriptRunner)
    runner.app = {"forms": {}, "grids": {"item_grid": {"parent": "item_form"}}}
    runner.db = db
    runner.lookup_data = {}
    runner._lookup_failed = set()
    runner._lookup_lazy = set()
    runner._log = lambda *_a, **_k: None
    runner._lookup_cache_key = KEY
    runner.db_connect_error = None
    runner.is_fallback = False

    first = runner._load_grid_data("item_grid")
    assert len(first) == 50, len(first)
    reads = []
    original_query = db.query

    def counting_query(sql, params=()):
        if sql.startswith("SELECT rowid, data"):
            reads.append(sql)
        return original_query(sql, params)

    db.query = counting_query
    second = runner._load_grid_data("item_grid")
    assert len(second) == 50, len(second)
    assert reads == [], reads        # served from the cache
    only = runner._load_grid_data("item_grid", view_filter="on_hand > 25")
    assert len(only) == 25, len(only)
    assert reads == [], reads
    print("ok  listing grid: cached rows + view filter, no DB re-read")


if __name__ == "__main__":
    print("Run with pytest: python -m pytest tests/test_lookup_cache.py -q")
