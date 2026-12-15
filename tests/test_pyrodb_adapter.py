"""PyroDB adapter tests (phase 1).

Runs against a live PyroDB-Go server; skips cleanly when none is reachable.

    # start one first, e.g.
    #   set PYRODB_DIR=%TEMP%\\pyrodb_test
    #   pyrodb-server.exe
    set PYRODB_TEST_URL=http://127.0.0.1:8087
    python tests/test_pyrodb_adapter.py

Each test uses its own throwaway database and deletes it at the end.
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import uuid
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dsl_lib.adapters import (PyroDBAdapter, PyroDBError,
                              PyroDBUnsupportedSQL)

BASE_URL = os.environ.get("PYRODB_TEST_URL", "http://127.0.0.1:8087")
API_KEY = (os.environ.get("PYRODB_TEST_API_KEY")
           or os.environ.get("PYRODB_API_KEY", ""))


def _load_backup_transfer():
    """Load dsl_lib/backup_transfer.py without importing the dsl_lib package."""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "dsl_lib", "backup_transfer.py")
    spec = importlib.util.spec_from_file_location("bt_under_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["bt_under_test"] = module
    spec.loader.exec_module(module)
    return module


def _require_server():
    """Skip (pytest) or exit cleanly (script) when PyroDB is not running."""
    import urllib.request
    url = BASE_URL.rstrip("/") + "/health"
    req = urllib.request.Request(url)
    if API_KEY:
        req.add_header("X-API-Key", API_KEY)
    try:
        with urllib.request.urlopen(req, timeout=3) as resp:
            if resp.status != 200:
                raise RuntimeError(f"health returned {resp.status}")
    except Exception as exc:  # noqa: BLE001 - a missing server is a skip
        try:
            import pytest
            pytest.skip(f"PyroDB not reachable at {BASE_URL}: {exc}")
        except ImportError:
            print(f"SKIP: PyroDB not reachable at {BASE_URL}: {exc}")
            sys.exit(0)


def setup_module(module):  # pytest hook; the script's main() calls it too
    _require_server()


def _new_adapter():
    db = "p1_" + uuid.uuid4().hex[:10]
    adapter = PyroDBAdapter(BASE_URL, db, api_key=API_KEY)
    adapter.connect()
    return adapter


def _drop(adapter):
    try:
        adapter._request("DELETE", adapter._db_path())
    finally:
        adapter.disconnect()


def test_doc_table_crud():
    a = _new_adapter()
    try:
        assert a.execute('CREATE TABLE IF NOT EXISTS "customer" (data TEXT)')[0] == 0
        _, id1 = a.execute('INSERT INTO "customer" (data) VALUES (?)',
                           (json.dumps({"name": "Alice", "city": "bangkok"})))
        _, id2 = a.execute('INSERT INTO "customer" (data) VALUES (?)',
                           (json.dumps({"name": "สมชาย", "city": "phuket"})))
        assert id2 > id1

        rows = a.query('SELECT rowid, data FROM "customer"')
        assert len(rows) == 2 and rows[0]["rowid"] == id1
        assert json.loads(rows[1]["data"])["name"] == "สมชาย"

        one = a.query('SELECT rowid, data FROM "customer" WHERE rowid=?', (id1,))
        assert len(one) == 1 and json.loads(one[0]["data"])["city"] == "bangkok"

        # UPDATE replaces the document (must not keep 'city').
        a.execute('UPDATE "customer" SET data = ? WHERE rowid = ?',
                  (json.dumps({"name": "Alice", "age": 31}), id1))
        doc = json.loads(a.query('SELECT rowid, data FROM "customer" WHERE rowid=?',
                                 (id1,))[0]["data"])
        assert doc == {"name": "Alice", "age": 31}

        assert a.query('SELECT MAX(rowid) AS mx FROM "customer"')[0]["mx"] == id2

        # projections
        assert [r["rowid"] for r in a.query('SELECT rowid AS rowid FROM "customer"')] == [id1, id2]
        assert {r["data"] for r in a.query('SELECT data FROM "customer"')} == {
            json.dumps({"name": "Alice", "age": 31}),
            json.dumps({"name": "สมชาย", "city": "phuket"}),
        }

        # limit parameter
        assert len(a.query('SELECT data FROM "customer" LIMIT ?', (1,))) == 1

        # IN delete
        a.execute('DELETE FROM "customer" WHERE rowid IN (?,?)', (id1, id2))
        assert a.query('SELECT rowid, data FROM "customer"') == []

        # delete all
        a.execute('INSERT INTO "customer" (data) VALUES (?)', (json.dumps({"n": 1}),))
        a.execute('INSERT INTO "customer" (data) VALUES (?)', (json.dumps({"n": 2}),))
        deleted, _ = a.execute('DELETE FROM "customer"')
        assert deleted == 2
        assert a.query('SELECT rowid, data FROM "customer"') == []
    finally:
        _drop(a)


def test_column_table():
    a = _new_adapter()
    try:
        a.execute("CREATE TABLE IF NOT EXISTS thai_name ("
                  "original VARCHAR(500) PRIMARY KEY, thai_text VARCHAR(2000), "
                  "field VARCHAR(100), updated_at VARCHAR(32))")
        assert a.query("SELECT original FROM thai_name WHERE 1=0") == []

        a.execute('DELETE FROM thai_name WHERE original = ?', ("Water Pump",))
        a.execute('INSERT INTO thai_name (original, thai_text, field, updated_at) '
                  'VALUES (?, ?, ?, ?)',
                  ("Water Pump", "ปั๊มน้ำ", "item_name", "2026-11-29"))
        rows = a.query("SELECT original, thai_text FROM thai_name")
        assert rows == [{"original": "Water Pump", "thai_text": "ปั๊มน้ำ"}]
        rid = a.query('SELECT rowid AS rowid FROM thai_name')[0]["rowid"]
        assert isinstance(rid, int) and rid > 0
        mixed = a.query('SELECT rowid, original FROM thai_name')[0]
        assert mixed["rowid"] == rid and mixed["original"] == "Water Pump"

        a.execute('UPDATE thai_name SET thai_text = ?, field = ?, updated_at = ? '
                  'WHERE original = ?',
                  ("ปั๊มน้ำใหม่", "item_name", "2026-11-30", "Water Pump"))
        rows = a.query("SELECT * FROM thai_name")
        assert len(rows) == 1 and rows[0]["thai_text"] == "ปั๊มน้ำใหม่"
        assert rows[0]["updated_at"] == "2026-11-30"

        a.execute('DELETE FROM thai_name WHERE original = ?', ("Water Pump",))
        assert a.query("SELECT original, thai_text FROM thai_name") == []
    finally:
        _drop(a)


def test_table_name_aliasing():
    a = _new_adapter()
    try:
        name = "การส่งซื้อ"
        a.execute(f'CREATE TABLE IF NOT EXISTS "{name}" (data TEXT)')
        _, rid = a.execute(f'INSERT INTO "{name}" (data) VALUES (?)',
                           (json.dumps({"doc_no": "PO-1"}),))
        assert name in a.get_table_names()
        assert a.query(f'SELECT rowid, data FROM "{name}"')[0]["rowid"] == rid
        assert a.discover_fields(name) == ["doc_no"]
        a.execute(f'DROP TABLE IF EXISTS "{name}"')
        assert name not in a.get_table_names()
    finally:
        _drop(a)


def test_paging_and_max_rowid():
    a = _new_adapter()
    try:
        a.execute('CREATE TABLE IF NOT EXISTS "bulk" (data TEXT)')
        last = 0
        for i in range(1005):
            _, last = a.execute('INSERT INTO "bulk" (data) VALUES (?)',
                                (json.dumps({"i": i}),))
        rows = a.query('SELECT rowid, data FROM "bulk"')
        assert len(rows) == 1005
        assert a.query('SELECT MAX(rowid) AS mx FROM "bulk"')[0]["mx"] == last
    finally:
        _drop(a)


def test_json_extract_filter():
    a = _new_adapter()
    try:
        a.execute('CREATE TABLE IF NOT EXISTS "_reports" (data TEXT)')
        a.execute('INSERT INTO "_reports" (data) VALUES (?)',
                  (json.dumps({"name": "Stock Report"}),))
        found = a.query("SELECT rowid FROM \"_reports\" "
                        "WHERE json_extract(data, '$.name') = ?",
                        ("Stock Report",))
        assert len(found) == 1
        a.execute("DELETE FROM \"_reports\" "
                  "WHERE json_extract(data, '$.name') = ?", ("Stock Report",))
        assert a.query('SELECT rowid FROM "_reports"') == []
    finally:
        _drop(a)


def test_unsupported_shapes_fail_loudly():
    a = _new_adapter()
    try:
        a.execute('CREATE TABLE IF NOT EXISTS "t" (data TEXT)')
        a.execute("CREATE TABLE IF NOT EXISTS thai_name (original VARCHAR(500), "
                  "thai_text VARCHAR(2000))")
        try:
            a.query('SELECT rowid, data FROM thai_name')
            raise AssertionError("column table must not answer a data query")
        except PyroDBError:
            pass
        # Explicit rowids are supported now (backup restore); a rowid on a
        # column table is still a shape error.
        assert a.execute('INSERT INTO "t" (rowid, data) VALUES (?, ?)',
                         (7, json.dumps({"x": 1})))[1] == 7
        assert a.query('SELECT rowid, data FROM "t"')[0]["rowid"] == 7
        try:
            a.execute('INSERT INTO thai_name (rowid, original) VALUES (?, ?)',
                      (1, "x"))
            raise AssertionError("rowid on a column table must be rejected")
        except (PyroDBUnsupportedSQL, PyroDBError):
            pass
        try:
            a.query('SELECT rowid, data FROM "t" JOIN "t" AS b')
            raise AssertionError("JOIN must be rejected")
        except (PyroDBUnsupportedSQL, PyroDBError):
            pass
        # Transactions are part of the adapter contract now.
        assert hasattr(a, "begin") and hasattr(a, "commit") and hasattr(a, "rollback")
    finally:
        _drop(a)


def test_transactions_commit_and_rollback():
    a = _new_adapter()
    try:
        a.execute('CREATE TABLE IF NOT EXISTS "ta" (data TEXT)')
        a.execute('CREATE TABLE IF NOT EXISTS "tb" (data TEXT)')

        # Rollback discards writes to every table in the session.
        a.begin()
        assert a._in_txn and a._tx_id
        _, id_a = a.execute('INSERT INTO "ta" (data) VALUES (?)',
                            (json.dumps({"v": 1}),))
        a.execute('INSERT INTO "tb" (data) VALUES (?)', (json.dumps({"v": 2}),))
        # Read-your-writes inside the session.
        assert len(a.query('SELECT rowid, data FROM "ta"')) == 1
        assert a.query('SELECT MAX(rowid) AS mx FROM "ta"')[0]["mx"] == id_a
        a.rollback()
        assert not a._in_txn and not a._tx_id
        assert a.query('SELECT rowid, data FROM "ta"') == []
        assert a.query('SELECT rowid, data FROM "tb"') == []
        # The MAX(rowid) cache must not keep an id from the rolled-back insert.
        assert a.query('SELECT MAX(rowid) AS mx FROM "ta"')[0]["mx"] == 0

        # Commit persists across tables.
        a.begin()
        _, id1 = a.execute('INSERT INTO "ta" (data) VALUES (?)',
                           (json.dumps({"v": 3}),))
        a.execute('INSERT INTO "tb" (data) VALUES (?)', (json.dumps({"v": 4}),))
        a.commit()
        assert len(a.query('SELECT rowid, data FROM "ta"')) == 1
        assert len(a.query('SELECT rowid, data FROM "tb"')) == 1

        # UPDATE + DELETE roll back together.
        a.begin()
        a.execute('UPDATE "ta" SET data = ? WHERE rowid = ?',
                  (json.dumps({"v": 99}), id1))
        a.execute('DELETE FROM "tb" WHERE rowid = ?', (1,))
        assert json.loads(a.query('SELECT rowid, data FROM "ta"')[0]["data"]) == {"v": 99}
        assert a.query('SELECT rowid, data FROM "tb"') == []
        a.rollback()
        assert json.loads(a.query('SELECT rowid, data FROM "ta"')[0]["data"]) == {"v": 3}
        assert len(a.query('SELECT rowid, data FROM "tb"')) == 1

        # Nested begin is ignored; the outer commit owns the session.
        a.begin()
        a.begin()
        a.execute('INSERT INTO "ta" (data) VALUES (?)', (json.dumps({"v": 5}),))
        a.commit()
        assert len(a.query('SELECT rowid, data FROM "ta"')) == 2
    finally:
        _drop(a)


def test_transaction_error_rolls_back():
    a = _new_adapter()
    try:
        a.execute('CREATE TABLE IF NOT EXISTS "ta" (data TEXT)')
        a.begin()
        a.execute('INSERT INTO "ta" (data) VALUES (?)', (json.dumps({"v": 1}),))
        try:
            a.query('SELECT rowid, data FROM "nope"')
            raise AssertionError("unknown table should fail")
        except PyroDBError:
            pass
        a.rollback()
        assert a.query('SELECT rowid, data FROM "ta"') == []
    finally:
        _drop(a)


def test_disconnect_rolls_back_open_transaction():
    a = _new_adapter()
    db = a.db_name
    try:
        a.execute('CREATE TABLE IF NOT EXISTS "ta" (data TEXT)')
        a.begin()
        a.execute('INSERT INTO "ta" (data) VALUES (?)', (json.dumps({"v": 1}),))
        a.disconnect()   # must roll the open session back

        b = PyroDBAdapter(BASE_URL, db)
        b.connect()
        try:
            assert b.query('SELECT rowid, data FROM "ta"') == []
        finally:
            b.disconnect()
    finally:
        _drop(a)


def test_runner_form_save_is_transactional():
    # Exercise the real ScriptRunner save/update helpers through the adapter,
    # which is what F10 does (header + details in one transaction).
    from dsl_lib.runner import ScriptRunner

    a = _new_adapter()
    try:
        a.execute('CREATE TABLE IF NOT EXISTS "item" (data TEXT)')
        runner = object.__new__(ScriptRunner)
        runner.app = {"forms": {"item_form": [{"id": "name", "type": "TEXT"}]}}
        runner.db = a
        runner._log = lambda *args, **kwargs: None

        rid = runner._save_form_data("item_form", {"name": "seed"})
        assert rid and len(a.query('SELECT rowid, data FROM "item"')) == 1

        a.begin()
        rid2 = runner._save_form_data("item_form", {"name": "inside"})
        assert rid2
        assert runner._update_form_data("item_form", {"name": "changed"}, rid)
        assert len(a.query('SELECT rowid, data FROM "item"')) == 2
        a.rollback()
        rows = a.query('SELECT rowid, data FROM "item"')
        assert len(rows) == 1
        assert json.loads(rows[0]["data"]) == {"name": "seed"}

        a.begin()
        runner._save_form_data("item_form", {"name": "committed"})
        a.commit()
        assert len(a.query('SELECT rowid, data FROM "item"')) == 2
    finally:
        _drop(a)


def test_backup_transfer_helpers():
    bt = _load_backup_transfer()
    a = _new_adapter()
    try:
        a.execute('CREATE TABLE IF NOT EXISTS "po" (data TEXT)')
        a.execute('INSERT INTO "po" (data) VALUES (?)',
                  (json.dumps({"po_number": "PO-1",
                               "lines": [{"sku": "A", "qty": 2}]}),))
        a.execute("CREATE TABLE IF NOT EXISTS thai_name ("
                  "original VARCHAR(500) PRIMARY KEY, thai_text VARCHAR(2000), "
                  "field VARCHAR(100), updated_at VARCHAR(32))")
        a.execute('INSERT INTO thai_name (original, thai_text, field, updated_at) '
                  'VALUES (?, ?, ?, ?)',
                  ("Water Pump", "ปั๊มน้ำ", "item_name", "2026-11-29"))

        rows, cols, mode = bt._read_table(a, "po")
        assert mode == "doc" and cols == ["rowid", "data"] and len(rows) == 1

        rows2, cols2, mode2 = bt._read_table(a, "thai_name")
        assert mode2 == "columns" and "data" not in cols2 and rows2
        assert rows2[0]["original"] == "Water Pump"

        # Column import (upsert by first column) works.
        done, skipped, _ = bt._import_column_table(
            a, "thai_name",
            ["original", "thai_text", "field", "updated_at"], rows2)
        assert done == 1 and skipped == 0

        # Explicit-rowid doc import is supported: restoring into an EMPTY
        # table must land on the original rowid (that is what keeps
        # _parent_rowid links valid).
        a.execute('CREATE TABLE IF NOT EXISTS "po_restore" (data TEXT)')
        done, skipped, warns = bt._import_doc_table(
            a, "po_restore", ["rowid", "data"], rows)
        assert done == 1 and skipped == 0 and not warns, (done, skipped, warns)
        restored = a.query('SELECT rowid, data FROM "po_restore"')
        assert restored[0]["rowid"] == rows[0]["rowid"], restored
        assert json.loads(restored[0]["data"])["po_number"] == "PO-1"
    finally:
        _drop(a)


def test_metadata_survives_reconnect():
    a = _new_adapter()
    db = a.db_name
    try:
        a.execute('CREATE TABLE IF NOT EXISTS "การส่งซื้อ" (data TEXT)')
        a.execute('INSERT INTO "การส่งซื้อ" (data) VALUES (?)',
                  (json.dumps({"n": 1}),))
        a.disconnect()

        b = PyroDBAdapter(BASE_URL, db)
        b.connect()
        try:
            assert "การส่งซื้อ" in b.get_table_names()
            assert b.query('SELECT rowid, data FROM "การส่งซื้อ"')
        finally:
            b.disconnect()
    finally:
        _drop(a)


def test_batch_helpers_and_introspection():
    a = _new_adapter()
    try:
        a.execute_many([
            ('CREATE TABLE IF NOT EXISTS "m1" (data TEXT)', ()),
            ('CREATE TABLE IF NOT EXISTS "m2" (data TEXT)', ()),
        ])
        names = a.get_table_names()
        assert {"m1", "m2"} <= set(names)
        assert "_pyro_tables" not in names
        assert a.discover_fields("m1") == []
        results = a.query_many([
            ('SELECT rowid, data FROM "m1"', ()),
            ('SELECT rowid, data FROM "m2"', ()),
        ])
        assert results == [[], []]
    finally:
        _drop(a)


def test_explicit_rowid_data_table_is_doc_mode():
    # business_settings is declared as ("rowid" INTEGER PRIMARY KEY, "data" TEXT)
    a = _new_adapter()
    try:
        a.execute('CREATE TABLE IF NOT EXISTS "business_settings" '
                  '("rowid" INTEGER PRIMARY KEY, "data" TEXT)')
        _, rid = a.execute('INSERT INTO "business_settings" (data) VALUES (?)',
                           (json.dumps({"company": "ACME"}),))
        rows = a.query('SELECT rowid, data FROM "business_settings"')
        assert len(rows) == 1 and rows[0]["rowid"] == rid
        assert json.loads(rows[0]["data"]) == {"company": "ACME"}
        assert a.query('SELECT * FROM "business_settings"')[0]["rowid"] == rid
    finally:
        _drop(a)


def test_config_errors_surface_on_connect():
    # Constructors must not crash the runner; connect() reports the problem.
    a = PyroDBAdapter(BASE_URL, "bad name")
    try:
        a.connect()
        raise AssertionError("invalid database name must fail on connect")
    except ValueError:
        pass
    b = PyroDBAdapter("not a url", "valid_db")
    try:
        b.connect()
        raise AssertionError("invalid URL must fail on connect")
    except ValueError:
        pass


def test_switch_company_pyrodb_helpers():
    from urllib.parse import urlparse
    from dsl_lib.runner import ScriptRunner

    # Database-name sanitising used by the Add/Edit Company dialog.
    assert ScriptRunner._pyrodb_db_name("shop") == "shop"
    assert ScriptRunner._pyrodb_db_name("Pyro Shop") == "pyro_shop"
    assert ScriptRunner._pyrodb_db_name("การส่งซื้อ") == "app"
    assert ScriptRunner._pyrodb_db_name("9bad") == "db_9bad"
    assert ScriptRunner._pyrodb_db_name("") == "app"

    # HTTP URLs must be probe-able from the Switch Company list.
    parsed = urlparse(BASE_URL)
    assert ScriptRunner._probe_server(BASE_URL) is True

    # F10 profile mapping for the Add/Edit Company dialog.
    profile = ScriptRunner._pyrodb_company_from_fields(
        "Pyro Shop", "", "", "")
    assert profile == {"company": "Pyro Shop", "adapter": "pyrodb",
                       "db_url": "http://localhost:8087",
                       "db_name": "pyro_shop"}
    # API key is carried into the profile when the dialog supplies one.
    keyed = ScriptRunner._pyrodb_company_from_fields(
        "Sanwa", "127.0.0.1", "27017", "SanwaFood", "good99a")
    assert keyed["api_key"] == "good99a"
    assert keyed["db_url"] == "http://127.0.0.1:27017"
    mongo = ScriptRunner._pyrodb_mongo_company_from_fields(
        "Sanwa", "127.0.0.1", "27017", "SanwaFood", "good99a")
    assert mongo["adapter"] == "pyrodb_mongo"
    assert mongo["api_key"] == "good99a"
    profile = ScriptRunner._pyrodb_company_from_fields(
        "Shop", "192.168.1.5", "9000", "shop_db")
    assert profile["db_url"] == "http://192.168.1.5:9000"
    assert profile["db_name"] == "shop_db"
    try:
        ScriptRunner._pyrodb_company_from_fields("X", "localhost", "abc", "x")
        raise AssertionError("invalid port must be rejected")
    except ValueError:
        pass

    # F9 in the dialog: create/connect a brand-new PyroDB database.
    runner = object.__new__(ScriptRunner)
    db = "p1_switch_" + uuid.uuid4().hex[:8]
    msg = runner._test_pyrodb_connection(
        parsed.hostname or "localhost", str(parsed.port or 80), db)
    assert msg.startswith("OK"), msg

    probe = PyroDBAdapter(BASE_URL, db)
    probe.connect()
    try:
        assert probe.get_table_names() == []  # only the metadata collection exists
    finally:
        probe._request("DELETE", probe._db_path())
        probe.disconnect()

    bad = runner._test_pyrodb_connection(
        "127.0.0.1", "1", "p1_bad")   # nothing listens on port 1
    assert bad.startswith("FAILED"), bad


def test_ws_url_alias_for_pyrodb():
    # dbnocode URLs are normally ws://; PyroDB is HTTP on the same host:port.
    parsed = urlparse(BASE_URL)
    ws_url = f"ws://{parsed.hostname}:{parsed.port or 80}"
    a = PyroDBAdapter(ws_url, "p1_ws_" + uuid.uuid4().hex[:8])
    a.connect()
    try:
        assert a.base_url == BASE_URL.rstrip("/")
        assert a.get_table_names() == []
    finally:
        a._request("DELETE", a._db_path())
        a.disconnect()


def test_dsl_script_multi_table_update():
    """A real DSL script updating two tables through ScriptExecutor.

    FETCH item -> UPDATE item -> FETCH card -> UPDATE card -> INSERT card,
    like the GRN/issue postings. The transaction session must make the whole
    script atomic across both collections.
    """
    from dsl_lib.compact_parser import CompactDSLParser
    from dsl_lib.script_engine import ScriptExecutor

    dsl = '''
APP "Multi Table Test" VERSION "1.0"
DATASOURCE "multi_dsl" ADAPTER "pyrodb"

FORM item TITLE "Item"
  code | 12 | req
  on_hand | 10 | num
  LIST code:12 on_hand:10
END

FORM item_card TITLE "Item Card"
  doc_no | 12
  qty | 8 | num
  LIST doc_no:12 qty:8
END

FORM issue TITLE "Issue"
  doc_no | 12 | req
  qty | 8 | num
  SCRIPT post
    FETCH it FROM item WHERE code = "A1"
    UPDATE item SET on_hand = it.on_hand - qty WHERE _rowid = it._rowid
    FETCH c FROM item_card WHERE doc_no = "OLD"
    UPDATE item_card SET qty = c.qty + qty WHERE _rowid = c._rowid
    INSERT item_card SET doc_no = doc_no, qty = qty
  ENDSCRIPT
END
'''
    app = CompactDSLParser(dsl).parse()
    instructions = app["layouts"]["add_issue"]["scripts"]["post"]

    a = _new_adapter()
    try:
        a.execute('CREATE TABLE IF NOT EXISTS "item" (data TEXT)')
        a.execute('CREATE TABLE IF NOT EXISTS "item_card" (data TEXT)')
        a.execute('INSERT INTO "item" (data) VALUES (?)',
                  (json.dumps({"code": "A1", "on_hand": 10}),))
        a.execute('INSERT INTO "item_card" (data) VALUES (?)',
                  (json.dumps({"doc_no": "OLD", "qty": 5}),))

        ctx = {"id": 1, "table": "issue_form",
               "fields": {"doc_no": "ISS-1", "qty": 3},
               "lines": [], "vars": {}, "scripts": {}}
        ScriptExecutor(a, {"post": instructions}).run(instructions, ctx)

        item = json.loads(a.query('SELECT rowid, data FROM "item"')[0]["data"])
        assert item["on_hand"] == 7, item
        cards = {json.loads(r["data"])["doc_no"]:
                 json.loads(r["data"])["qty"]
                 for r in a.query('SELECT rowid, data FROM "item_card"')}
        assert cards == {"OLD": 8, "ISS-1": 3}, cards

        # Fail the INSERT: both UPDATEs must roll back too.
        a.execute('UPDATE "item" SET data = ? WHERE rowid = ?',
                  (json.dumps({"code": "A1", "on_hand": 10}), 1))
        for rec in a.query('SELECT rowid, data FROM "item_card"'):
            if json.loads(rec["data"]).get("doc_no") == "OLD":
                a.execute('UPDATE "item_card" SET data = ? WHERE rowid = ?',
                          (json.dumps({"doc_no": "OLD", "qty": 5}), rec["rowid"]))
        broken = json.loads(json.dumps(instructions))
        broken[-1]["table"] = "missing_table"
        failed = False
        try:
            ScriptExecutor(a, {"post": broken}).run(broken, {
                "id": 1, "table": "issue_form",
                "fields": {"doc_no": "ISS-2", "qty": 4},
                "lines": [], "vars": {}, "scripts": {},
            })
        except Exception:  # noqa: BLE001 - the script must abort
            failed = True
        assert failed
        item = json.loads(a.query('SELECT rowid, data FROM "item"')[0]["data"])
        assert item["on_hand"] == 10, item       # update rolled back
        cards = {json.loads(r["data"])["doc_no"]:
                 json.loads(r["data"])["qty"]
                 for r in a.query('SELECT rowid, data FROM "item_card"')}
        assert cards == {"OLD": 5, "ISS-1": 3}, cards
    finally:
        _drop(a)


def test_explicit_rowid_insert_and_gaps():
    """INSERT (rowid, data) must land on exactly that id, holes included."""
    a = _new_adapter()
    try:
        a.execute('CREATE TABLE IF NOT EXISTS "g" (data TEXT)')
        for target in (1, 2, 5, 9):
            rid = a.execute(
                'INSERT INTO "g" (rowid, data) VALUES (?, ?)',
                (target, json.dumps({"id": target})))[1]
            assert rid == target, (target, rid)
        rows = a.query('SELECT rowid AS rowid, data FROM "g"')
        assert [r["rowid"] for r in rows] == [1, 2, 5, 9], rows
        assert [json.loads(r["data"]) for r in rows] == [
            {"id": 1}, {"id": 2}, {"id": 5}, {"id": 9}], rows
        # gap fillers were removed, and auto ids continue after the restored max
        nxt = a.execute('INSERT INTO "g" (data) VALUES (?)',
                        (json.dumps({"auto": True}),))[1]
        assert nxt == 10, nxt
        # re-restoring an existing id replaces the document instead of duplicating
        a.execute('INSERT INTO "g" (rowid, data) VALUES (?, ?)',
                  (5, json.dumps({"replaced": True})))
        rows = a.query('SELECT rowid AS rowid, data FROM "g"')
        by_id = {r["rowid"]: json.loads(r["data"]) for r in rows}
        assert by_id[5] == {"replaced": True}, by_id[5]
        assert len(rows) == 5, rows
    finally:
        _drop(a)


def test_backup_restore_preserves_rowids_and_parent_links():
    """The bug behind 'restore shows only one record'.

    Export a small doc store with a parent/child link and a rowid hole, then
    restore it into a *fresh* PyroDB database: ids and _parent_rowid must be
    identical, not renumbered.
    """
    src, dst = _new_adapter(), _new_adapter()
    folder = tempfile.mkdtemp(prefix="dbnocode_restore_")
    try:
        bt = _load_backup_transfer()
        src.execute('CREATE TABLE IF NOT EXISTS "po" (data TEXT)')
        src.execute('CREATE TABLE IF NOT EXISTS "po_line" (data TEXT)')
        po_id = src.execute('INSERT INTO "po" (data) VALUES (?)',
                            ('{"po_number": "PO-1"}',))[1]
        for qty in (5, 7, 9):
            src.execute('INSERT INTO "po_line" (data) VALUES (?)',
                        (json.dumps({"qty": qty, "_parent_rowid": po_id}),))
        src.execute('DELETE FROM "po_line" WHERE rowid = ?', (2,))  # hole

        exported = bt.export_tables(src, folder)
        assert exported.rows == 3, exported.summary()
        imported = bt.import_tables(dst, folder)
        assert imported.errors == [], imported.errors
        assert not imported.warnings, imported.warnings

        po_rows = dst.query('SELECT rowid AS rowid, data FROM "po"')
        assert [r["rowid"] for r in po_rows] == [po_id], po_rows
        line_rows = dst.query('SELECT rowid AS rowid, data FROM "po_line"')
        assert [r["rowid"] for r in line_rows] == [1, 3], line_rows
        for row in line_rows:
            doc = json.loads(row["data"])
            assert doc["_parent_rowid"] == po_id, doc
        assert sorted(json.loads(r["data"])["qty"] for r in line_rows) == [5, 9]
    finally:
        shutil.rmtree(folder, ignore_errors=True)
        _drop(src)
        _drop(dst)


def main():
    _require_server()
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"PASS  {test.__name__}")
        except Exception as exc:  # noqa: BLE001 - report and continue
            failed += 1
            print(f"FAIL  {test.__name__}: {exc}")
            import traceback
            traceback.print_exc()
    print(f"\n{len(tests) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
