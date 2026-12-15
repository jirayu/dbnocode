"""Reset All Data tests: DSL KEEP, live-table discovery, PyroDB wipe.

Run the live part with a PyroDB server:

    set PYRODB_TEST_URL=http://127.0.0.1:8087
    python -m pytest tests/test_reset_wipe.py -q
"""
import json
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dsl_lib.compact_parser import CompactDSLParser
from dsl_lib.runner import build_wipe_items, DEFAULT_MASTER_TABLES

BASE_URL = os.environ.get("PYRODB_TEST_URL", "http://127.0.0.1:8087")


class FakeDB:
    def __init__(self, tables):
        self.tables = tables

    def get_table_names(self):
        return list(self.tables)


def test_parser_keep_directive():
    dsl = '''APP "T" VERSION "1.0"
DATASOURCE "d" ADAPTER "sqlite"
RESET
  CLEAR po, po_line
  KEEP item, customer, thai_name
  UPDATE item SET on_hand = 0
END RESET
'''
    app = CompactDSLParser(dsl).parse()
    reset = app["reset"]
    assert reset["clears"] == ["po", "po_line"]
    assert reset["updates"][0]["table"] == "item"
    assert reset["keeps"] == ["item", "customer", "thai_name"]


def test_wipe_items_adds_live_transaction_tables_only():
    app = {
        "reset": {
            "clears": ["po"],
            "updates": [{"table": "item", "sets": {"on_hand": "0"}}],
            "keeps": ["item", "customer", "thai_name"],
        },
        "forms": {},
        "grids": {},
    }
    db = FakeDB([
        "po", "pos_slip", "pos_slip_line", "b2b_inbox",
        "item", "customer", "thai_name", "business_settings", "_reports",
    ])
    items = build_wipe_items(app, db)
    clears = [op["table"] for _, op in items if op["type"] == "clear"]
    assert clears == ["po", "pos_slip", "pos_slip_line"]
    assert "item" not in clears
    assert "b2b_inbox" not in clears
    assert all(not t.startswith("_") for t in clears)
    assert not any(t.startswith("thai_") for t in clears)


def test_default_master_tables_cover_app():
    assert {"item", "customer", "vendor", "warehouse",
            "business_settings", "thai_name",
            "b2b_inbox", "b2b_outbox"} <= DEFAULT_MASTER_TABLES


def _server_ok():
    import urllib.request
    try:
        with urllib.request.urlopen(BASE_URL.rstrip("/") + "/health", timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


def test_pyrodb_wipe_is_atomic_and_keeps_masters():
    if not _server_ok():
        import pytest
        pytest.skip("PyroDB not reachable at " + BASE_URL)

    from dsl_lib.adapters import PyroDBAdapter
    import requests

    dbname = "WipeTest_" + uuid.uuid4().hex[:8]
    a = PyroDBAdapter(BASE_URL, dbname)
    a.connect()
    try:
        clears = ["po", "pos_slip"]
        masters = ["item", "customer", "business_settings", "thai_name"]
        for table in clears + masters + ["b2b_inbox", "_reports"]:
            a.execute(f'CREATE TABLE IF NOT EXISTS "{table}" (data TEXT)')
        for i in range(2):
            a.execute('INSERT INTO "item" (data) VALUES (?)',
                      (json.dumps({"on_hand": 5, "on_order": 3}),))
            a.execute('INSERT INTO "customer" (data) VALUES (?)',
                      (json.dumps({"name": f"C{i}"}),))
            a.execute('INSERT INTO "business_settings" (data) VALUES (?)',
                      (json.dumps({"key": f"K{i}"}),))
            a.execute('INSERT INTO "thai_name" (data) VALUES (?)',
                      (json.dumps({"th": f"T{i}"}),))
            a.execute('INSERT INTO "po" (data) VALUES (?)',
                      (json.dumps({"po": f"P{i}"}),))
            a.execute('INSERT INTO "pos_slip" (data) VALUES (?)',
                      (json.dumps({"slip": f"S{i}"}),))
            a.execute('INSERT INTO "b2b_inbox" (data) VALUES (?)',
                      (json.dumps({"msg": f"M{i}"}),))
            a.execute('INSERT INTO "_reports" (data) VALUES (?)',
                      (json.dumps({"name": f"R{i}"}),))

        app = {"reset": {
            "clears": ["po"],
            "updates": [{"table": "item",
                         "sets": {"on_hand": "0", "on_order": "0"}}],
            "keeps": masters,
        }, "forms": {}, "grids": {}}
        items = build_wipe_items(app, a)
        tables = [op["table"] for _, op in items]
        clear_tables = [op["table"] for _, op in items if op["type"] == "clear"]
        assert "pos_slip" in tables
        assert "b2b_inbox" not in tables
        assert "item" not in clear_tables

        a.begin()
        try:
            for _label, op in items:
                if op["type"] == "clear":
                    a.execute(f'DELETE FROM "{op["table"]}"')
                else:
                    for row in a.query(f'SELECT rowid, data FROM "{op["table"]}"'):
                        doc = json.loads(row["data"])
                        doc.update({k: 0 for k in op["sets"]})
                        a.execute(f'UPDATE "{op["table"]}" SET data=? WHERE rowid=?',
                                  (json.dumps(doc), row["rowid"]))
            a.commit()
        except Exception:
            a.rollback()
            raise

        for table in clears:
            assert not a.query(f'SELECT rowid FROM "{table}"'), table
        for table in masters:
            assert len(a.query(f'SELECT rowid FROM "{table}"')) == 2, table
        assert len(a.query('SELECT rowid FROM "b2b_inbox"')) == 2
        assert len(a.query('SELECT rowid FROM "_reports"')) == 2
        assert json.loads(a.query('SELECT data FROM "item" LIMIT 1')[0]["data"]) == {
            "on_hand": 0, "on_order": 0,
        }
    finally:
        a.disconnect()
        requests.delete(f"{BASE_URL}/api/databases/{dbname}", timeout=10)
