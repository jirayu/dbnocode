"""Run the core transaction flows on EVERY reachable backend.

Firebird was the only backend the transaction suite exercised before; a fix
that used Firebird-only SQL (or PyroDB-unsupported SQL) could break the other
engines silently. Each backend gets a scratch database, the real scripts from
``main.dsl`` and the same assertions.
"""
import json
import os
import shutil
import sys
import time
import urllib.request
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest  # noqa: E402

from dsl_lib.adapters import (           # noqa: E402
    FirebirdAdapter, PostgreSQLAdapter, PyroDBAdapter, PyroDBMongoAdapter,
    RemoteSQLAdapter,
)
from test_transactions import (          # noqa: E402
    Env, grn_fields, grn_lines, scripts_for,
)
from dsl_lib.script_engine import ScriptError  # noqa: E402


def _drop_pyrodb(name, base="http://127.0.0.1:8087"):
    req = urllib.request.Request(
        f"{base}/api/databases/{name}", method="DELETE",
        headers={"X-API-Key": os.environ.get("PYRODB_API_KEY", "good99a")})
    try:
        urllib.request.urlopen(req, timeout=10).read()
    except Exception:
        pass


def _rm_retry(path, tries=10):
    for _ in range(tries):
        try:
            if os.path.exists(path):
                os.remove(path)
            return
        except OSError:
            time.sleep(0.3)


def firebird_env():
    path = os.path.join(os.environ.get("TEMP", "."),
                        f"dsh_tx_fb_{uuid.uuid4().hex[:8]}.fdb")
    _rm_retry(path)
    db = FirebirdAdapter("localhost", 3050, path, "sysdba", "masterkey")
    return Env(db, cleanup=lambda: _rm_retry(path))


def pyrodb_env():
    name = f"dsh_tx_http_{uuid.uuid4().hex[:8]}"
    db = PyroDBAdapter("http://127.0.0.1:8087", name,
                       api_key=os.environ.get("PYRODB_API_KEY", "good99a"))
    return Env(db, cleanup=lambda: _drop_pyrodb(name))


def pyrodb_mongo_env():
    name = f"dsh_tx_mongo_{uuid.uuid4().hex[:8]}"
    db = PyroDBMongoAdapter("mongodb://127.0.0.1:27017", name,
                            api_key=os.environ.get("PYRODB_API_KEY", "good99a"))
    return Env(db, cleanup=lambda: _drop_pyrodb(name))


def remote_env():
    """RemoteSQL over the Hrana WebSocket (``python server.py --cli start``)."""
    url = os.environ.get("DSH_WS_URL", "ws://127.0.0.1:8099")
    db = RemoteSQLAdapter(url)

    def wipe():
        again = RemoteSQLAdapter(url)
        again.connect()
        try:
            from test_transactions import all_tables
            for table in all_tables():
                try:
                    again.execute(f'DELETE FROM "{table}"')
                except Exception:
                    pass
        finally:
            again.disconnect()

    return Env(db, cleanup=wipe)


def postgres_env():
    """Scratch database on the local PostgreSQL server (never the real db)."""
    import psycopg2
    host = os.environ.get("DSH_PG_HOST", "localhost")
    port = int(os.environ.get("DSH_PG_PORT", "5432"))
    user = os.environ.get("DSH_PG_USER", "postgres")
    pwd = os.environ.get("DSH_PG_PASSWORD", "good99a")
    name = f"dsh_tx_pg_{uuid.uuid4().hex[:8]}"
    admin = psycopg2.connect(host=host, port=port, dbname="postgres",
                             user=user, password=pwd)
    admin.autocommit = True
    admin.cursor().execute(f'CREATE DATABASE "{name}"')
    admin.close()

    def drop():
        a = psycopg2.connect(host=host, port=port, dbname="postgres",
                             user=user, password=pwd)
        a.autocommit = True
        try:
            a.cursor().execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        finally:
            a.close()

    db = PostgreSQLAdapter(host, port, name, user, pwd)
    return Env(db, cleanup=drop)


BACKENDS = {
    "sqlite": lambda: Env(),
    "firebird": firebird_env,
    "pyrodb": pyrodb_env,
    "pyrodb_mongo": pyrodb_mongo_env,
    "postgres": postgres_env,
    "remote": remote_env,
}


def _build(name):
    try:
        return BACKENDS[name]()
    except Exception as exc:                      # pragma: no cover
        pytest.skip(f"{name} unavailable: {exc}")


@pytest.fixture(params=list(BACKENDS))
def backend(request):
    env = _build(request.param)
    yield env
    env.close()


# ───────────────────────── flows (same assertions as SQLite) ─────────────────────────

def test_po_post_and_void(backend):
    env = backend
    lines = [{"part_no": "P1", "order_qty": 100, "uom": "EA",
              "pack_uom": "", "pack_qty": 0}]
    po_rid = env.add("po", {"po_number": "PO-1", "po_date": "2026-12-13",
                            "status": "Draft"})
    env.add("po_line", {"part_no": "P1", "order_qty": 100, "received_qty": 0,
                        "unit_cost": 10.0, "_parent_rowid": po_rid})
    env.run("add_po", "post", {"po_number": "PO-1", "po_date": "2026-12-13",
                               "status": "Draft"}, lines, id_=po_rid)
    assert env.item()["on_order"] == 100.0, env.item()
    env.run("add_po", "void", {"po_number": "PO-1", "po_date": "2026-12-13",
                               "status": "Posted"}, lines, id_=po_rid)
    assert env.item()["on_order"] == 0.0, env.item()


def test_grn_pack_cost_and_void(backend):
    env = backend
    doc = dict(env.item())
    doc.pop("_rowid", None)
    doc.update({"uom": "EA", "pack_uom": "BOX", "pack_qty": 10.0})
    env.db.execute('UPDATE "item" SET data=? WHERE rowid=?',
                   (json.dumps(doc), env.item_rid))
    env.run("add_grn", "post", grn_fields(), [
        {"part_no": "P1", "received_qty": 2, "uom": "BOX",
         "pack_uom": "BOX", "pack_qty": 10.0, "unit_cost": 5.0, "lot_no": ""}])
    item = env.item()
    assert item["on_hand"] == 1020.0, item
    lot = env.docs("item_lot")[0]
    assert lot["on_hand"] == 20.0 and lot["unit_cost"] == 0.5, lot

    env.run("add_grn", "void", grn_fields(status="Posted"), [
        {"part_no": "P1", "received_qty": 2, "uom": "BOX",
         "pack_uom": "BOX", "pack_qty": 10.0, "unit_cost": 5.0, "lot_no": ""}])
    assert env.item()["on_hand"] == 1000.0, env.item()
    assert env.docs("item_lot") == [], env.docs("item_lot")


def test_issue_moves_location_stock(backend):
    env = backend
    env.stock_lot(1000)
    env.run("add_issue", "post",
            {"issue_no": "IS-1", "issue_date": "2026-12-13",
             "warehouse": "MAIN", "status": "Draft"},
            [{"part_no": "P1", "issue_qty": 40, "uom": "EA",
              "pack_uom": "", "pack_qty": 0, "unit_cost": 10.0}])
    assert env.item()["on_hand"] == 960.0, env.item()
    storage = env.docs("warehouse_storage")[0]
    assert storage["balance"] == 960.0, storage


def test_transfer_moves_location_stock(backend):
    env = backend
    env.stock_lot(200)
    env.run("add_transfer", "post",
            {"transfer_no": "TR-1", "transfer_date": "2026-12-13",
             "from_wh": "MAIN", "to_wh": "SUB", "status": "Draft"},
            [{"part_no": "P1", "transfer_qty": 80, "uom": "EA",
              "pack_uom": "", "pack_qty": 0}])
    by_wh = {d["warehouse"]: d for d in env.docs("warehouse_storage")}
    assert by_wh["MAIN"]["balance"] == 120.0, by_wh
    assert by_wh["SUB"]["balance"] == 80.0, by_wh


def test_over_issue_fails(backend):
    env = backend
    env.stock_lot(10)
    with pytest.raises(ScriptError):
        env.run("add_issue", "post",
                {"issue_no": "IS-2", "issue_date": "2026-12-13",
                 "warehouse": "MAIN", "status": "Draft"},
                [{"part_no": "P1", "issue_qty": 5000, "uom": "EA",
                  "pack_uom": "", "pack_qty": 0}])
    assert env.item()["on_hand"] == 1000.0, env.item()


def test_delivery_picking_post_and_void(backend):
    env = backend
    env.run("add_grn", "post", grn_fields(), grn_lines(300))
    env.run("add_grn", "generate_pa", grn_fields(status="Posted"),
            grn_lines(300))
    env.run("add_so", "post",
            {"so_number": "SO-7", "so_date": "2026-12-13",
             "status": "Confirmed"},
            [{"part_no": "P1", "order_qty": 40, "uom": "EA",
              "pack_uom": "", "pack_qty": 0}])
    do_lines = [{"part_no": "P1", "ship_qty": 40, "uom": "EA",
                 "pack_uom": "", "pack_qty": 0}]
    msg, _ = env.run("add_delivery", "generate_pk",
                     {"do_number": "DO-1", "do_date": "2026-12-13",
                      "warehouse": "MAIN", "cust_code": "C1",
                      "cust_name": "Customer One", "so_number": "SO-7",
                      "status": "Draft"}, do_lines)
    assert "Picking List" in msg, msg
    pk = env.docs("picking_list")[0]
    pk_lines = env.docs("pk_line")
    msg, _ = env.run("add_picking_list", "confirm_pick",
                     {"pk_no": pk["pk_no"], "warehouse": "MAIN",
                      "status": "Draft"},
                     [{"part_no": "P1",
                       "pick_qty": pk_lines[0]["pick_qty"],
                       "pick_base_qty": pk_lines[0]["pick_base_qty"],
                       "storage_rowid": pk_lines[0]["storage_rowid"],
                       "uom": "EA", "pack_uom": "", "pack_qty": 0}])
    assert "storage rows updated" in msg, msg
    env.run("add_delivery", "post",
            {"do_number": "DO-1", "do_date": "2026-12-13",
             "warehouse": "MAIN", "so_number": "SO-7", "status": "Draft"},
            do_lines)
    assert env.item()["on_hand"] == 1260.0, env.item()
    storage = env.docs("warehouse_storage")[0]
    assert storage["on_hand"] == 260.0 and storage["picked"] == 0.0, storage
