"""A posted PO updates item.on_order AND refreshes the cached rows.

The post script writes through ScriptExecutor, not through the form save, so
the listing/lookup cache used to keep the pre-post on_order and Item Master
looked like nothing happened. The executor now reports doc writes through
``write_hook`` -> ``ScriptRunner._cache_lookup_row``.
"""
import json
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

from dsl_lib import lookup_cache                    # noqa: E402
from dsl_lib.adapters import SQLiteAdapter          # noqa: E402
from dsl_lib.runner import ScriptRunner             # noqa: E402
from dsl_lib.script_engine import (ScriptExecutor,  # noqa: E402
                                   ScriptParser)

POST = [
    'FOREACH line IN lines',
    '  FETCH item FROM item WHERE part_no = line.part_no',
    '  SET _po_qty = line.order_qty',
    '  UPDATE item SET on_order = item.on_order + _po_qty WHERE _rowid = item._rowid',
    'END',
]


@pytest.fixture
def env(monkeypatch):
    tmp = tempfile.mkdtemp()

    def _cache_dir():
        path = pathlib.Path(tmp) / "cache"
        path.mkdir(parents=True, exist_ok=True)
        return path

    monkeypatch.setattr(lookup_cache, "_cache_dir", _cache_dir)
    db = SQLiteAdapter(os.path.join(tmp, "po.db"))
    db.execute('CREATE TABLE IF NOT EXISTS "item" (data TEXT)')
    for part, on_order in (("ITM-00001", 0), ("ITM-00002", 5)):
        db.execute('INSERT INTO "item" (data) VALUES (?)',
                   (json.dumps({"part_no": part, "on_order": on_order}),))
    runner = ScriptRunner.__new__(ScriptRunner)
    runner.db = db
    runner.lookup_data = {}
    runner._lookup_failed = set()
    runner._lookup_lazy = set()
    runner._log = lambda *_a, **_k: None
    runner._lookup_cache_key = "TESTCO"
    yield runner, db, tmp
    db.disconnect()


def _on_order(db, part):
    rows = db.query('SELECT data FROM "item"')
    for row in rows:
        doc = json.loads(row["data"])
        if doc.get("part_no") == part:
            return doc["on_order"]
    raise AssertionError(part)


def test_post_updates_item_and_cache(env):
    runner, db, _tmp = env
    # prime the cache the way a company switch/listing would
    runner._reload_one_lookup("item")
    assert lookup_cache.load("TESTCO", "item", 2, 2) is not None

    lines = [{"part_no": "ITM-00001", "order_qty": 200},
             {"part_no": "ITM-00002", "order_qty": 50}]
    executor = ScriptExecutor(db, {}, write_hook=runner._cache_lookup_row)
    executor.run(ScriptParser(POST).parse(),
                 {"vars": {"lines": lines}, "params": {}})

    assert _on_order(db, "ITM-00001") == 200, _on_order(db, "ITM-00001")
    assert _on_order(db, "ITM-00002") == 55, _on_order(db, "ITM-00002")

    cached = lookup_cache.load("TESTCO", "item", 2, 2)
    by_part = {d["part_no"]: d for d in cached}
    assert by_part["ITM-00001"]["on_order"] == 200, by_part
    assert by_part["ITM-00002"]["on_order"] == 55, by_part
    print("ok  post updates item.on_order and the cached rows")


def test_post_void_reverses_and_cache_follows(env):
    runner, db, _tmp = env
    runner._reload_one_lookup("item")
    void = [line.replace("+ _po_qty", "- _po_qty").replace(
        "on_order = item.on_order - _po_qty",
        "on_order = item.on_order - _po_qty") for line in POST]
    lines = [{"part_no": "ITM-00001", "order_qty": 30}]
    executor = ScriptExecutor(db, {}, write_hook=runner._cache_lookup_row)
    executor.run(ScriptParser(POST).parse(),
                 {"vars": {"lines": lines}, "params": {}})
    executor.run(ScriptParser(void).parse(),
                 {"vars": {"lines": lines}, "params": {}})
    assert _on_order(db, "ITM-00001") == 0, _on_order(db, "ITM-00001")
    cached = lookup_cache.load("TESTCO", "item", 2, 2)
    by_part = {d["part_no"]: d for d in cached}
    assert by_part["ITM-00001"]["on_order"] == 0, by_part
    print("ok  void reverses on_order and the cache follows")


if __name__ == "__main__":
    print("Run with pytest: python -m pytest tests/test_post_updates_cache.py -q")
