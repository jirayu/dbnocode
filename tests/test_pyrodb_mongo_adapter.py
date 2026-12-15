"""PyroDB MongoDB wire protocol adapter tests.

Runs against a live PyroDB-Go server with MongoDB wire protocol enabled;
skips cleanly when none is reachable.

    # start PyroDB-Go first (it listens on :27017 for MongoDB protocol)
    set PYRODB_TEST_MONGO_URL=mongodb://127.0.0.1:27017
    python tests/test_pyrodb_mongo_adapter.py

Each test uses its own throwaway database and deletes it at the end.
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dsl_lib.adapters import PyroDBError, PyroDBUnsupportedSQL

try:
    import pymongo
    _HAS_PYMONGO = True
except ImportError:
    _HAS_PYMONGO = False

MONGO_URL = os.environ.get("PYRODB_TEST_MONGO_URL", "mongodb://127.0.0.1:27017")
MONGO_API_KEY = (os.environ.get("PYRODB_TEST_MONGO_API_KEY")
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
    """Skip (pytest) or exit cleanly (script) when PyroDB MongoDB is not running."""
    if not _HAS_PYMONGO:
        try:
            import pytest
            pytest.skip("pymongo not installed")
        except ImportError:
            print("SKIP: pymongo not installed")
            sys.exit(0)
    try:
        client = pymongo.MongoClient(MONGO_URL,
                                     serverSelectionTimeoutMS=3000,
                                     connectTimeoutMS=3000)
        client.admin.command("ping")
        # ping is unauthenticated on PyroDB; probe a data-level command so a
        # key-protected server skips cleanly instead of failing every test.
        probe = "probe_" + uuid.uuid4().hex[:8]
        try:
            client[probe].create_collection("t")
        finally:
            try:
                client.drop_database(probe)
            except Exception:
                pass
        client.close()
    except Exception as exc:
        try:
            import pytest
            pytest.skip(f"PyroDB MongoDB not reachable at {MONGO_URL}: {exc}")
        except ImportError:
            print(f"SKIP: PyroDB MongoDB not reachable at {MONGO_URL}: {exc}")
            sys.exit(0)


def setup_module(module):  # pytest hook; the script's main() calls it too
    _require_server()


def _new_adapter():
    from dsl_lib.adapters import PyroDBMongoAdapter
    db = "pm_" + uuid.uuid4().hex[:10]
    adapter = PyroDBMongoAdapter(MONGO_URL, db, api_key=MONGO_API_KEY)
    adapter.connect()
    return adapter


def _drop(adapter):
    """Drop the entire database via PyMongo, then disconnect."""
    try:
        if adapter._mongo_client:
            adapter._mongo_client.drop_database(adapter.db_name)
    finally:
        adapter.disconnect()


# ---- Tests ------------------------------------------------------------------


def test_doc_table_crud():
    a = _new_adapter()
    try:
        assert a.execute('CREATE TABLE IF NOT EXISTS "customer" (data TEXT)')[0] == 0
        _, id1 = a.execute('INSERT INTO "customer" (data) VALUES (?)',
                           (json.dumps({"name": "Alice", "city": "bangkok"}),))
        _, id2 = a.execute('INSERT INTO "customer" (data) VALUES (?)',
                           (json.dumps({"name": "สมชาย", "city": "phuket"}),))
        assert id2 > id1

        rows = a.query('SELECT rowid, data FROM "customer"')
        assert len(rows) == 2 and rows[0]["rowid"] == id1
        assert json.loads(rows[1]["data"])["name"] == "สมชาย"

        one = a.query('SELECT rowid, data FROM "customer" WHERE rowid=?', (id1,))
        assert len(one) == 1 and json.loads(one[0]["data"])["city"] == "bangkok"

        # UPDATE replaces the document.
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
        # Transactions are part of the adapter contract.
        assert hasattr(a, "begin") and hasattr(a, "commit") and hasattr(a, "rollback")
    finally:
        _drop(a)


def test_transactions_noop():
    """MongoDB wire protocol adapter has no-op transactions.

    Unlike the HTTP adapter, begin/commit/rollback don't actually wrap
    operations in a session. But the interface must still work without error.
    """
    a = _new_adapter()
    try:
        a.execute('CREATE TABLE IF NOT EXISTS "ta" (data TEXT)')

        a.begin()
        assert a._in_txn
        _, id_a = a.execute('INSERT INTO "ta" (data) VALUES (?)',
                            (json.dumps({"v": 1}),))
        # Read-your-writes works (ops are auto-committed individually).
        assert len(a.query('SELECT rowid, data FROM "ta"')) == 1
        a.commit()
        assert not a._in_txn

        # Data persists after commit.
        assert len(a.query('SELECT rowid, data FROM "ta"')) == 1

        # Rollback clears _in_txn flag but cannot undo writes
        # (wire protocol has no server-side transactions).
        a.begin()
        a.execute('INSERT INTO "ta" (data) VALUES (?)', (json.dumps({"v": 2}),))
        a.rollback()
        assert not a._in_txn
        # Both records persist (rollback is a no-op for data).
        assert len(a.query('SELECT rowid, data FROM "ta"')) == 2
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

        from dsl_lib.adapters import PyroDBMongoAdapter
        b = PyroDBMongoAdapter(MONGO_URL, db)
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
    from dsl_lib.adapters import PyroDBMongoAdapter
    a = PyroDBMongoAdapter(MONGO_URL, "bad name")
    try:
        a.connect()
        raise AssertionError("invalid database name must fail on connect")
    except ValueError:
        pass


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
        # Auto ids continue after the restored max.
        nxt = a.execute('INSERT INTO "g" (data) VALUES (?)',
                        (json.dumps({"auto": True}),))[1]
        assert nxt == 10, nxt
        # Re-restoring an existing id replaces the document.
        a.execute('INSERT INTO "g" (rowid, data) VALUES (?, ?)',
                  (5, json.dumps({"replaced": True})))
        rows = a.query('SELECT rowid AS rowid, data FROM "g"')
        by_id = {r["rowid"]: json.loads(r["data"]) for r in rows}
        assert by_id[5] == {"replaced": True}, by_id[5]
        assert len(rows) == 5, rows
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

        # Explicit-rowid doc import preserves rowids.
        a.execute('CREATE TABLE IF NOT EXISTS "po_restore" (data TEXT)')
        done, skipped, warns = bt._import_doc_table(
            a, "po_restore", ["rowid", "data"], rows)
        assert done == 1 and skipped == 0 and not warns, (done, skipped, warns)
        restored = a.query('SELECT rowid, data FROM "po_restore"')
        assert restored[0]["rowid"] == rows[0]["rowid"], restored
        assert json.loads(restored[0]["data"])["po_number"] == "PO-1"
    finally:
        _drop(a)


def test_backup_restore_preserves_rowids_and_parent_links():
    """Export a doc store with parent/child links and a rowid hole,
    then restore into a fresh database: ids and _parent_rowid must match."""
    src, dst = _new_adapter(), _new_adapter()
    folder = tempfile.mkdtemp(prefix="dbnocode_mongo_restore_")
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


def test_reset_data():
    """Deleting all rows from every table (the 'Reset Data' action)."""
    a = _new_adapter()
    try:
        a.execute('CREATE TABLE IF NOT EXISTS "items" (data TEXT)')
        a.execute('CREATE TABLE IF NOT EXISTS "orders" (data TEXT)')
        for i in range(5):
            a.execute('INSERT INTO "items" (data) VALUES (?)',
                      (json.dumps({"i": i}),))
        for i in range(3):
            a.execute('INSERT INTO "orders" (data) VALUES (?)',
                      (json.dumps({"o": i}),))

        # Reset: delete all rows from each table.
        for tbl in a.get_table_names():
            a.execute(f'DELETE FROM "{tbl}"')

        assert a.query('SELECT rowid, data FROM "items"') == []
        assert a.query('SELECT rowid, data FROM "orders"') == []

        # Tables still exist after reset.
        names = a.get_table_names()
        assert "items" in names and "orders" in names

        # Can still insert after reset.
        _, rid = a.execute('INSERT INTO "items" (data) VALUES (?)',
                           (json.dumps({"fresh": True}),))
        assert rid >= 1
        rows = a.query('SELECT rowid, data FROM "items"')
        assert len(rows) == 1
    finally:
        _drop(a)


def test_url_normalization():
    """HTTP URLs are converted to mongodb:// URLs."""
    from dsl_lib.adapters import PyroDBMongoAdapter
    a = PyroDBMongoAdapter("http://127.0.0.1:27017", "test_norm")
    assert a._mongo_url == "mongodb://127.0.0.1:27017"
    b = PyroDBMongoAdapter("https://127.0.0.1:27017", "test_norm")
    assert b._mongo_url == "mongodb://127.0.0.1:27017"
    c = PyroDBMongoAdapter("mongodb://127.0.0.1:27017", "test_norm")
    assert c._mongo_url == "mongodb://127.0.0.1:27017"


def test_switch_company_pyrodb_mongo_helpers():
    from dsl_lib.runner import ScriptRunner

    # F10 profile mapping for the Add/Edit Company dialog.
    profile = ScriptRunner._pyrodb_mongo_company_from_fields(
        "Mongo Shop", "", "", "")
    assert profile == {"company": "Mongo Shop", "adapter": "pyrodb_mongo",
                       "db_url": "mongodb://localhost:27017",
                       "db_name": "mongo_shop"}
    profile = ScriptRunner._pyrodb_mongo_company_from_fields(
        "Shop", "192.168.1.5", "27017", "shop_db")
    assert profile["db_url"] == "mongodb://192.168.1.5:27017"
    assert profile["db_name"] == "shop_db"
    try:
        ScriptRunner._pyrodb_mongo_company_from_fields("X", "localhost", "abc", "x")
        raise AssertionError("invalid port must be rejected")
    except ValueError:
        pass

    # F9 test connection.
    runner = object.__new__(ScriptRunner)
    db = "pm_switch_" + uuid.uuid4().hex[:8]
    msg = runner._test_pyrodb_mongo_connection("127.0.0.1", "27017", db)
    assert msg.startswith("OK"), msg

    bad = runner._test_pyrodb_mongo_connection("127.0.0.1", "1", "pm_bad")
    assert bad.startswith("FAILED"), bad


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
