"""Picking confirmation must update warehouse_storage (Picked / Balance).

The Warehouse Storage list showed Picked blank forever: confirm either matched
no storage row (and the old code silently counted 0) or wrote balance without
refreshing available. These tests pin the behaviour.
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dsl_lib.adapters import SQLiteAdapter          # noqa: E402
from dsl_lib.script_engine import ScriptError, ScriptExecutor  # noqa: E402


def _db_with(storage_rows):
    tmp = tempfile.mkdtemp(prefix="pick_confirm_")
    db = SQLiteAdapter(os.path.join(tmp, "t.db"))
    db.execute('CREATE TABLE IF NOT EXISTS "warehouse_storage" (data TEXT)')
    db.execute('CREATE TABLE IF NOT EXISTS "wh_locations" (data TEXT)')
    db.execute('CREATE TABLE IF NOT EXISTS "item" (data TEXT)')
    db.execute('INSERT INTO "item" (data) VALUES (?)',
               (json.dumps({"part_no": "A", "cbm": 0.1}),))
    for row in storage_rows:
        db.execute('INSERT INTO "warehouse_storage" (data) VALUES (?)',
                   (json.dumps(row),))
    return tmp, db


def _row(db, idx=0):
    return json.loads(db.query('SELECT data FROM "warehouse_storage"')[0]["data"])


STOCK = {"part_no": "A", "part_name": "Part A", "warehouse": "MAIN",
         "location": "R3C2L1", "on_hand": 750000, "picked": 0,
         "balance": 750000, "allocated": 0, "available": 750000,
         "lot_no": "L1", "entry_date": "2026-11-01", "uom": "EA",
         "pack_uom": "BOX", "pack_qty": 3000, "customer": "ESTECH"}


def _line(rid, qty_boxes=0.5, part="A", lot="L1", loc="R3C2L1"):
    return {"part_no": part, "pick_qty": qty_boxes,
            "pick_base_qty": qty_boxes * 3000, "uom": "BOX",
            "pack_uom": "BOX", "pack_qty": 3000, "loc_id": loc,
            "lot_no": lot, "storage_rowid": rid}


def test_confirm_updates_picked_balance_available():
    tmp, db = _db_with([dict(STOCK)])
    try:
        rid = db.query('SELECT rowid AS rowid FROM "warehouse_storage"')[0]["rowid"]
        n = ScriptExecutor(db)._picking_confirm("MAIN", [_line(rid)])
        row = _row(db)
        assert n == 1, n
        assert row["picked"] == 1500, row      # 0.5 BOX of 3,000
        assert row["balance"] == 748500, row
        assert row["available"] == 748500, row
        assert row["on_hand"] == 750000, row   # unchanged until the DO posts
        # confirming a second pick accumulates
        ScriptExecutor(db)._picking_confirm("MAIN", [_line(rid, 1)])
        row = _row(db)
        assert row["picked"] == 4500, row
        assert row["balance"] == 745500, row
    finally:
        db.disconnect()
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def test_confirm_caps_at_balance():
    tmp, db = _db_with([dict(STOCK, balance=1000, available=1000)])
    try:
        rid = db.query('SELECT rowid AS rowid FROM "warehouse_storage"')[0]["rowid"]
        ScriptExecutor(db)._picking_confirm("MAIN", [_line(rid, 1)])  # wants 3000
        row = _row(db)
        assert row["picked"] == 1000, row
        assert row["balance"] == 0, row
        assert row["available"] == 749000, row
    finally:
        db.disconnect()
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def test_confirm_fails_loudly_when_no_storage_matches():
    tmp, db = _db_with([dict(STOCK)])
    try:
        # wrong lot + unknown storage id -> nothing to pick
        bad = _line(999, part="ZZZ", lot="NOPE", loc="R9")
        try:
            ScriptExecutor(db)._picking_confirm("MAIN", [bad])
            raise AssertionError("expected ScriptError")
        except ScriptError as exc:
            msg = str(exc)
            assert "No warehouse storage row" in msg, msg
            assert "ZZZ" in msg, msg
        row = _row(db)
        assert row["picked"] == 0 and row["balance"] == 750000, row
    finally:
        db.disconnect()
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def test_restored_rowid_pointing_at_wrong_part_is_ignored():
    """A stale storage_rowid (e.g. from a backup) must not pick another part."""
    tmp, db = _db_with([dict(STOCK, part_no="B", part_name="Other")])
    try:
        rid = db.query('SELECT rowid AS rowid FROM "warehouse_storage"')[0]["rowid"]
        line = _line(rid, part="A", lot="L1", loc="R3C2L1")
        try:
            ScriptExecutor(db)._picking_confirm("MAIN", [line])
            raise AssertionError("expected ScriptError")
        except ScriptError:
            pass
        row = _row(db)
        assert row["picked"] == 0, row     # part B untouched
    finally:
        db.disconnect()
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    for fn in (test_confirm_updates_picked_balance_available,
               test_confirm_caps_at_balance,
               test_confirm_fails_loudly_when_no_storage_matches,
               test_restored_rowid_pointing_at_wrong_part_is_ignored):
        fn()
        print("PASS", fn.__name__)
    print("ALL PICKING CONFIRM TESTS PASSED")
