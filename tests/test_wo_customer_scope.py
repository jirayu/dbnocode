"""Web Order entry must be scoped to the selected customer's stock.

Covers the reported bug ("web order listing showing all and not filtered by
customer") plus the pystock-style quantities:

* rows come from warehouse_storage for that customer only (never the whole
  catalogue / other customers' stock),
* quantities and price follow the item's ISSUE UOM (e.g. BOX of 3,000 EA),
* PACK UOM, PACK QTY and the availability converted to packs stay visible,
* picking allocation for that customer never consumes another customer's row.

Runs on a throwaway SQLite file, so no server is needed.
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dsl_lib.adapters import SQLiteAdapter          # noqa: E402
from dsl_lib.runner import ScriptRunner             # noqa: E402
from dsl_lib.script_engine import ScriptExecutor    # noqa: E402

ITEMS = [
    {"part_no": "A1", "part_name": "Part A", "category": "Raw Material",
     "uom": "EA", "issue_uom": "BOX", "pack_uom": "BOX", "pack_qty": 3000,
     "unit_price": 0.352, "pack_price": 1056},
    {"part_no": "B2", "part_name": "Part B", "category": "Raw Material",
     "uom": "EA", "issue_uom": "EA", "pack_uom": "BAG", "pack_qty": 500,
     "unit_price": 2.0, "pack_price": 1000},
    {"part_no": "C3", "part_name": "Part C (no stock)", "category": "Raw",
     "uom": "EA", "issue_uom": "EA", "pack_uom": "BOX", "pack_qty": 100,
     "unit_price": 1.0, "pack_price": 100},
]

STORAGE = [
    {"part_no": "A1", "customer": "ESTECH", "warehouse": "MAIN",
     "balance": 1500, "uom": "EA", "pack_uom": "BOX", "pack_qty": 3000,
     "lot_no": "L1"},
    {"part_no": "B2", "customer": "ESTECH", "warehouse": "MAIN",
     "balance": 750000, "uom": "EA", "pack_uom": "BAG", "pack_qty": 500,
     "lot_no": "L2"},
    {"part_no": "A1", "customer": "SEAGTH", "warehouse": "MAIN",
     "balance": 999999, "uom": "EA", "pack_uom": "BOX", "pack_qty": 3000,
     "lot_no": "L9"},
]


class _Stub:
    """Minimal host for the ScriptRunner helpers under test."""

    _log = staticmethod(lambda *args, **kwargs: None)
    _num_or_zero = staticmethod(ScriptRunner._num_or_zero)
    _customer_storage = ScriptRunner._customer_storage

    def __init__(self, db):
        self.db = db


def _make_db(path):
    db = SQLiteAdapter(path)
    db.execute('CREATE TABLE IF NOT EXISTS "item" (data TEXT)')
    db.execute('CREATE TABLE IF NOT EXISTS "warehouse_storage" (data TEXT)')
    for item in ITEMS:
        db.execute('INSERT INTO "item" (data) VALUES (?)', (json.dumps(item),))
    for st in STORAGE:
        db.execute('INSERT INTO "warehouse_storage" (data) VALUES (?)',
                   (json.dumps(st),))
    return db


def _scoped(db, customer, warehouse="MAIN"):
    return ScriptRunner._scope_entry_rows_to_customer(
        _Stub(db), [dict(i) for i in ITEMS], customer, warehouse)


def test_rows_are_scoped_to_the_customer():
    tmp = tempfile.mkdtemp(prefix="wo_scope_")
    db = _make_db(os.path.join(tmp, "t.db"))
    try:
        rows = _scoped(db, "ESTECH")
        assert [r["part_no"] for r in rows] == ["A1", "B2"], rows
        # no stock for this customer -> empty (caller shows "No inventory")
        assert _scoped(db, "NOBODY") == []
    finally:
        db.disconnect()
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def test_quantities_follow_issue_uom_and_show_packs():
    tmp = tempfile.mkdtemp(prefix="wo_scope_")
    db = _make_db(os.path.join(tmp, "t.db"))
    try:
        rows = {r["part_no"]: r for r in _scoped(db, "ESTECH")}
        a1 = rows["A1"]
        assert a1["uom"] == "BOX", a1            # issue UOM, not base EA
        assert a1["wh_balance"] == 0.5, a1        # 1,500 EA = 0.5 BOX
        assert a1["avail_pack"] == 0.5, a1
        assert a1["unit_price"] == 1056, a1       # pack price per issue UOM
        assert a1["pack_uom"] == "BOX" and a1["pack_qty"] == 3000, a1
        b2 = rows["B2"]
        assert b2["uom"] == "EA", b2              # issue UOM is the base here
        assert b2["wh_balance"] == 750000, b2
        assert b2["avail_pack"] == 1500, b2       # 750,000 EA = 1,500 BAG
        assert b2["unit_price"] == 2.0, b2
    finally:
        db.disconnect()
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def test_picking_never_takes_another_customers_stock():
    tmp = tempfile.mkdtemp(prefix="wo_scope_")
    db = _make_db(os.path.join(tmp, "t.db"))
    try:
        ex = ScriptExecutor(db)
        lines = [{"part_no": "A1", "part_name": "Part A", "order_qty": 1,
                  "uom": "BOX", "pack_uom": "BOX", "pack_qty": 3000}]
        picks = ex._picking_allocate("MAIN", lines, "ESTECH")
        assert len(picks) == 1, picks
        assert picks[0]["lot_no"] == "L1", picks      # not SEAGTH's L9
        assert picks[0]["pick_qty"] == 0.5, picks     # in ISSUE UOM (BOX)
        assert picks[0]["uom"] == "BOX", picks
        # An unknown customer gets nothing rather than someone else's stock.
        assert ex._picking_allocate("MAIN", lines, "NOBODY") == []
    finally:
        db.disconnect()
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    for fn in (test_rows_are_scoped_to_the_customer,
               test_quantities_follow_issue_uom_and_show_packs,
               test_picking_never_takes_another_customers_stock):
        fn()
        print("PASS", fn.__name__)
    print("ALL WEB-ORDER SCOPE TESTS PASSED")
