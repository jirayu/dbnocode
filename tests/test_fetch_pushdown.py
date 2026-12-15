"""FETCH/UPDATE/DELETE push simple string WHERE clauses into SQL.

Doc tables keep JSON in one column, so a FETCH without ``_rowid`` used to read
the whole table and filter in Python: a PO post line
(``FETCH item ... WHERE part_no = ...``) re-read the 3,000-row item table over
the WAN for every line and froze the app. The value of a string equality is a
literal substring of the stored JSON, so the filter can run in the database.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dsl_lib.script_engine import ScriptExecutor, ScriptParser   # noqa: E402


class FakeDB:
    def __init__(self, docs):
        self.docs = docs          # {table: [docs]}
        self.queries = []

    def query(self, sql, params=()):
        self.queries.append((sql, params))
        table = next((t for t in self.docs if f'"{t}"' in sql), None)
        table = table or next(iter(self.docs))
        if " LIKE ?" in sql:
            needle = params[0].strip("%")
            field, _, rest = needle.partition(": ")
            key = json.loads(field)
            value = json.loads(rest)
            return [{"rowid": d.get("rowid"), "data": json.dumps(d)}
                    for d in self.docs[table] if d.get(key) == value]
        if "rowid=?" in sql:
            return [{"rowid": d.get("rowid"), "data": json.dumps(d)}
                    for d in self.docs[table] if d.get("rowid") == params[0]]
        return [{"rowid": d.get("rowid"), "data": json.dumps(d)}
                for d in self.docs[table]]

    def execute(self, sql, params=()):
        return (1, None)


ITEMS = [
    {"rowid": 1, "part_no": "ITM-00001", "part_name": "A", "on_order": 0},
    {"rowid": 2, "part_no": "ITM-00002", "part_name": "B", "on_order": 0},
    {"rowid": 3, "part_no": "ITM-00003", "part_name": "C", "on_order": 0},
]


def run(source):
    db = FakeDB({"item": [dict(d) for d in ITEMS]})
    executor = ScriptExecutor(db, {})
    ctx = {"vars": {}, "params": {}}
    executor.run(ScriptParser([source]).parse(), ctx)
    return db, ctx


def test_fetch_uses_a_like_filter_not_a_full_read():
    db, ctx = run('FETCH item FROM item WHERE part_no = "ITM-00002"')
    sqls = [sql for sql, _p in db.queries]
    assert any('"data" LIKE ?' in sql for sql in sqls), sqls
    assert all("WHERE rowid=?" in sql or '"data" LIKE ?' in sql
               for sql in sqls), sqls
    assert ctx["vars"]["item"]["part_no"] == "ITM-00002", ctx["vars"]["item"]
    print("ok  FETCH: one filtered query, right row")


def test_fetch_with_wildcards_falls_back_to_full_read():
    db, ctx = run('FETCH item FROM item WHERE part_no = "ITM-0000%"')
    sqls = [sql for sql, _p in db.queries]
    assert any('LIKE' not in sql for sql in sqls), sqls
    assert ctx["vars"]["item"].get("_rowid") is None, ctx["vars"]["item"]
    print("ok  FETCH with LIKE wildcards: exact Python match (no pushdown)")


def test_stock_find_item_uses_the_filter():
    db = FakeDB({"item": [dict(d) for d in ITEMS]})
    executor = ScriptExecutor(db, {})
    item = executor._stock_find_item("ITM-00003")
    assert item is not None and item["part_no"] == "ITM-00003", item
    assert any('"data" LIKE ?' in sql for sql, _p in db.queries), db.queries
    print("ok  STOCK RECEIVE item lookup: filtered")


def test_update_and_delete_push_the_filter():
    db = FakeDB({"item": [dict(d) for d in ITEMS]})
    executor = ScriptExecutor(db, {})
    executor.run(
        ScriptParser(['UPDATE item SET on_order = 5 WHERE part_no = "ITM-00001"']).parse(),
        {"vars": {}, "params": {}})
    assert any('"data" LIKE ?' in sql for sql, _p in db.queries), db.queries

    db2 = FakeDB({"item": [dict(d) for d in ITEMS]})
    executor2 = ScriptExecutor(db2, {})
    executor2.run(
        ScriptParser(['DELETE item WHERE part_no = "ITM-00002"']).parse(),
        {"vars": {}, "params": {}})
    assert any('"data" LIKE ?' in sql for sql, _p in db2.queries), db2.queries
    print("ok  UPDATE and DELETE: filtered scans")


if __name__ == "__main__":
    print("Run with pytest: python -m pytest tests/test_fetch_pushdown.py -q")
