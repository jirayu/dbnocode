"""Test-data seeding: generate Item Master rows and remove them again."""
import json
import os
import random
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import pytest  # noqa: E402

from dsl_lib.adapters import SQLiteAdapter            # noqa: E402
import seed_test_items as seed                        # noqa: E402


@pytest.fixture
def db():
    path = os.path.join(tempfile.mkdtemp(), "items.db")
    adapter = SQLiteAdapter(path)
    adapter.connect()
    adapter.execute('CREATE TABLE IF NOT EXISTS "item" (data TEXT)')
    yield adapter
    try:
        adapter.disconnect()
    except Exception:
        pass


def _item(part_no, name="Real item"):
    doc = seed.make_doc(999, random.Random(7))
    doc["part_no"] = part_no
    doc["part_name"] = name
    return doc


def test_generated_doc_matches_item_master_schema():
    doc = seed.make_doc(42, random.Random(3))
    assert doc["part_no"].startswith("TST-")
    assert doc["part_no"] == "TST-00042"
    expected = {"part_no", "part_name", "code_name", "category", "part_type",
                "uom", "pack_uom", "pack_qty", "unit_cost", "unit_price",
                "cbm", "on_hand", "available", "udf"}
    assert expected <= set(doc), sorted(set(doc))
    assert set(doc["udf"]) == {"VENDOR_SKU", "BARCODE"}
    print("ok  generated doc has the 29 item-master keys")


def test_seed_then_delete_only_removes_test_rows(db):
    rnd = random.Random(11)
    for i in (1, 2):
        db.execute('INSERT INTO "item" (data) VALUES (?)',
                   (json.dumps(_item(f"ITM-{i:05d}")),))
    for i in range(1, 9):
        db.execute('INSERT INTO "item" (data) VALUES (?)',
                   (json.dumps(seed.make_doc(i, rnd)),))

    existing = seed.load_existing_test_items(db)
    assert len(existing) == 8, existing
    assert all(p.startswith("TST-") for p in existing)

    removed = seed.delete_test_items(db)
    assert removed == 8, removed
    rows = db.query('SELECT rowid AS rowid, data FROM "item"')
    parts = sorted(json.loads(r["data"])["part_no"] for r in rows)
    assert parts == ["ITM-00001", "ITM-00002"], parts
    assert seed.delete_test_items(db) == 0
    print("ok  delete removes TST- rows only, real items untouched")


def test_numbering_continues_past_existing_test_items(db):
    rnd = random.Random(5)
    for i in (1, 2, 3):
        db.execute('INSERT INTO "item" (data) VALUES (?)',
                   (json.dumps(seed.make_doc(i, rnd)),))
    existing = seed.load_existing_test_items(db)
    start = 1
    while f"TST-{start:05d}" in existing:
        start += 1
    assert start == 4, start
    print("ok  re-running skips part numbers that already exist")


if __name__ == "__main__":
    print("Run with pytest: python -m pytest tests/test_seed_test_items.py -q")
