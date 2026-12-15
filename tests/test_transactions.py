"""Transaction regression suite: every post/void/action script end to end.

Each test seeds a scratch SQLite database, runs the real DSL script from
``scripts/main.dsl`` through ``ScriptExecutor`` and asserts the state changes a
user expects (on_hand / on_order / allocated / item_card / item_lot /
warehouse_storage / po_line.received_qty), then proves the void script
reverses it.
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import main                                              # noqa: E402
from dsl_lib.adapters import SQLiteAdapter               # noqa: E402
from dsl_lib.compact_parser import CompactDSLParser      # noqa: E402
from dsl_lib.script_engine import ScriptExecutor, ScriptError  # noqa: E402

APP = None


def app():
    global APP
    if APP is None:
        text = main._load_dsl_with_includes(
            os.path.join(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__))), "scripts", "main.dsl"))
        APP = CompactDSLParser(text).parse()
    return APP


def scripts_for(layout_id):
    lay = app()["layouts"][layout_id]
    scripts = dict(lay.get("scripts") or {})
    for name, sdef in app().get("subroutines", {}).items():
        scripts.setdefault(name, sdef)
    return scripts


def all_tables():
    tables = set()
    for form_id in app()["forms"]:
        tables.add(form_id.replace("_form", ""))
    for form_id in app()["grids"]:
        tables.add(form_id.replace("_grid", ""))
    # system tables the runner always ensures (put-away locations, B2B mail)
    tables.update({"business_settings", "wh_locations", "b2b_inbox",
                   "b2b_outbox"})
    return sorted(tables)


class Env:
    def __init__(self, db=None, cleanup=None):
        self.dir = tempfile.mkdtemp()
        if db is None:
            db = SQLiteAdapter(os.path.join(self.dir, "tx.db"))
        self.db = db
        self.cleanup = cleanup
        self.db.connect()
        for table in all_tables():
            self.db.execute(f'CREATE TABLE IF NOT EXISTS "{table}" (data TEXT)')
        self.seed()

    # ── seed ──
    def add(self, table, doc):
        _, rid = self.db.execute(f'INSERT INTO "{table}" (data) VALUES (?)',
                                 (json.dumps(doc),))
        doc["_rowid"] = rid
        return rid

    def seed(self):
        self.item_rid = self.add("item", {
            "part_no": "P1", "part_name": "Part One", "uom": "EA",
            "pack_uom": "", "pack_qty": 0, "unit_cost": 10.0,
            "unit_price": 15.0, "on_hand": 1000.0, "on_order": 0.0,
            "allocated": 0.0, "back_order": 0.0, "available": 1000.0,
            "cbm": 0.1})
        self.vendor_rid = self.add("vendor", {
            "vendor_code": "V1", "vendor_name": "Vendor One"})
        self.customer_rid = self.add("customer", {
            "cust_code": "C1", "cust_name": "Customer One"})
        self.add("warehouse", {
            "whid": "MAIN", "warehouse_name": "Main", "wh_rows": 6,
            "wh_cols": 8, "wh_levels": 2, "default_cbm": 150.0})
        self.add("warehouse", {
            "whid": "SUB", "warehouse_name": "Sub", "wh_rows": 4,
            "wh_cols": 4, "wh_levels": 1, "default_cbm": 150.0})

    # ── helpers ──
    def run(self, layout_id, script, fields, lines=None, vars_=None,
            id_=None):
        scripts = scripts_for(layout_id)
        executor = ScriptExecutor(self.db, scripts)
        ctx = {"id": 1 if id_ is None else id_,
               "table": layout_id.replace("add_", ""),
               "fields": fields, "lines": lines or [],
               "vars": dict(vars_ or {}), "scripts": scripts}
        return executor.run(scripts[script], ctx), ctx

    def docs(self, table):
        out = []
        for r in self.db.query(f'SELECT rowid AS rowid, data FROM "{table}"'):
            doc = json.loads(r["data"])
            doc["_rowid"] = r["rowid"]
            out.append(doc)
        return out

    def stock_lot(self, qty=1000.0, warehouse="MAIN", cost=10.0,
                  doc_no="SEED"):
        lot = self.add("item_lot", {
            "entry_date": "2026-12-01", "doc_no": doc_no, "lot_no": "",
            "warehouse": warehouse, "on_hand": float(qty), "uom": "EA",
            "unit_cost": float(cost), "_parent_rowid": self.item_rid})
        self.add("warehouse_storage", {
            "part_no": "P1", "part_name": "Part One", "warehouse": warehouse,
            "location": "R1C1L1", "on_hand": float(qty), "picked": 0.0,
            "balance": float(qty), "allocated": 0.0,
            "available": float(qty), "lot_no": "", "grn_no": doc_no,
            "entry_date": "2026-12-01", "uom": "EA"})
        return lot

    def item(self, part="P1"):
        for doc in self.docs("item"):
            if doc.get("part_no") == part:
                return doc
        raise AssertionError(part)

    def close(self):
        try:
            self.db.disconnect()
        except Exception:
            pass
        if self.cleanup:
            try:
                self.cleanup()
            except Exception:
                pass


@pytest.fixture
def env():
    e = Env()
    yield e
    e.close()


def grn_fields(**over):
    fields = {"grn_no": "GRN-1", "grn_date": "2026-12-13",
              "po_number": "", "warehouse": "MAIN", "for_customer": "",
              "customer_name": "", "status": "Draft"}
    fields.update(over)
    return fields


def grn_lines(qty=60, **over):
    line = {"part_no": "P1", "part_name": "Part One", "received_qty": qty,
            "unit_cost": 10.0, "uom": "EA", "pack_uom": "", "pack_qty": 0,
            "lot_no": "", "order_qty": qty}
    line.update(over)
    return [line]


# ───────────────────────── purchase order ─────────────────────────

def test_po_post_and_void(env):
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
    print("ok  PO post adds on_order, void reverses")


# ───────────────────────── goods receipt ─────────────────────────

def test_grn_post_increases_stock_and_void_reverses(env):
    env.run("add_grn", "post", grn_fields(), grn_lines(60))
    item = env.item()
    assert item["on_hand"] == 1060.0, item
    lots = env.docs("item_lot")
    assert len(lots) == 1 and lots[0]["on_hand"] == 60.0, lots
    cards = [c for c in env.docs("item_card") if c.get("trans_type") == "RECV"]
    assert len(cards) == 1 and cards[0]["receive_qty"] == 60.0, cards

    env.run("add_grn", "void", grn_fields(status="Posted"), grn_lines(60))
    item = env.item()
    assert item["on_hand"] == 1000.0, item
    assert env.docs("item_lot") == [], env.docs("item_lot")
    print("ok  GRN post: on_hand + lot + card; void reverses")


def test_grn_post_reduces_po_on_order_and_updates_received(env):
    # PO line already received 0, item has 200 on order
    env.add("po", {"po_number": "PO-9", "po_date": "2026-12-13",
                   "status": "Posted"})
    po_rid = env.docs("po")[0]["_rowid"]
    env.add("po_line", {"part_no": "P1", "order_qty": 200, "received_qty": 0,
                        "unit_cost": 10.0, "_parent_rowid": po_rid})
    doc = env.item()
    doc.pop("_rowid", None)
    doc["on_order"] = 200.0
    env.db.execute(f'UPDATE "item" SET data=? WHERE rowid=?',
                   (json.dumps(doc), env.item_rid))

    env.run("add_grn", "post",
            grn_fields(po_number="PO-9"), grn_lines(50))
    assert env.item()["on_order"] == 150.0, env.item()
    po_line = env.docs("po_line")[0]
    assert po_line["received_qty"] == 50.0, po_line
    print("ok  GRN post: PO on_order -50, po_line.received_qty +50")


def test_generate_pa_then_confirm(env):
    env.run("add_grn", "post", grn_fields(), grn_lines(60))
    msg, _ctx = env.run("add_grn", "generate_pa", grn_fields(status="Posted"),
                        grn_lines(60))
    assert "Put-Away created" in msg, msg
    storage = env.docs("warehouse_storage")
    assert len(storage) == 1 and storage[0]["on_hand"] == 60.0, storage
    pa = env.docs("put_away")[0]
    pa_line = env.docs("pa_line")[0]

    msg, _ = env.run("add_put_away", "confirm_pa",
                     {"pa_no": pa["pa_no"], "grn_no": "GRN-1",
                      "status": "Draft"},
                     [{"part_no": pa_line["part_no"],
                       "loc_id": pa_line["loc_id"]}])
    assert "1 storage rows linked" in msg, msg
    assert env.docs("warehouse_storage")[0]["pa_no"] == pa["pa_no"]
    print("ok  generate_pa creates PA/storage; confirm_pa links pa_no")


# ───────────────────────── sales order ─────────────────────────

def test_so_allocate_and_void(env):
    lines = [{"part_no": "P1", "order_qty": 100, "uom": "EA",
              "pack_uom": "", "pack_qty": 0}]
    env.run("add_so", "post", {"so_number": "SO-1", "so_date": "2026-12-13",
                               "status": "Draft"}, lines)
    item = env.item()
    assert item["allocated"] == 100.0 and item["available"] == 900.0, item
    env.run("add_so", "void", {"so_number": "SO-1", "so_date": "2026-12-13",
                               "status": "Confirmed"}, lines)
    item = env.item()
    assert item["allocated"] == 0.0 and item["available"] == 1000.0, item
    print("ok  SO post allocates, void releases")


# ───────────────────────── issue / transfer / qi / pos ─────────────────────────

def test_issue_post_and_void(env):
    env.stock_lot(1000)
    lines = [{"part_no": "P1", "issue_qty": 50, "uom": "EA",
              "pack_uom": "", "pack_qty": 0, "unit_cost": 10.0}]
    env.run("add_issue", "post",
            {"issue_no": "IS-1", "issue_date": "2026-12-13",
             "warehouse": "MAIN", "status": "Draft"}, lines)
    assert env.item()["on_hand"] == 950.0, env.item()
    storage = env.docs("warehouse_storage")[0]
    assert storage["balance"] == 950.0, storage
    env.run("add_issue", "void",
            {"issue_no": "IS-1", "issue_date": "2026-12-13",
             "warehouse": "MAIN", "status": "Posted"}, lines)
    assert env.item()["on_hand"] == 1000.0, env.item()
    assert env.docs("warehouse_storage")[0]["balance"] == 1000.0
    print("ok  Issue post removes stock (location too), void returns it")


def test_transfer_moves_stock_between_warehouses(env):
    # stock the MAIN lot first
    env.stock_lot(200)
    lines = [{"part_no": "P1", "transfer_qty": 80, "uom": "EA",
              "pack_uom": "", "pack_qty": 0}]
    env.run("add_transfer", "post",
            {"transfer_no": "TR-1", "transfer_date": "2026-12-13",
             "from_wh": "MAIN", "to_wh": "SUB", "status": "Draft"}, lines)
    by_wh = {d["warehouse"]: d for d in env.docs("warehouse_storage")}
    assert by_wh["MAIN"]["balance"] == 120.0, by_wh
    assert by_wh["SUB"]["balance"] == 80.0, by_wh
    lots = env.docs("item_lot")
    in_sub = [lot for lot in lots if lot.get("warehouse") == "SUB"]
    assert in_sub and in_sub[0]["on_hand"] == 80.0, lots
    env.run("add_transfer", "void",
            {"transfer_no": "TR-1", "transfer_date": "2026-12-13",
             "from_wh": "MAIN", "to_wh": "SUB", "status": "Posted"}, lines)
    lots = env.docs("item_lot")
    assert not [lot for lot in lots if lot.get("warehouse") == "SUB"], lots
    print("ok  Transfer moves 80 to SUB, void moves it back")


def test_qi_post_and_void(env):
    env.stock_lot(1000)
    lines = [{"part_no": "P1", "issue_qty": 10, "uom": "EA",
              "pack_uom": "", "pack_qty": 0, "unit_cost": 10.0}]
    env.run("add_qi", "post",
            {"qi_number": "QI-1", "qi_date": "2026-12-13",
             "warehouse": "MAIN", "status": "Draft"}, lines)
    assert env.item()["on_hand"] == 990.0, env.item()
    assert env.docs("warehouse_storage")[0]["balance"] == 990.0
    env.run("add_qi", "void",
            {"qi_number": "QI-1", "qi_date": "2026-12-13",
             "warehouse": "MAIN", "status": "Posted"}, lines)
    assert env.item()["on_hand"] == 1000.0, env.item()
    assert env.docs("warehouse_storage")[0]["balance"] == 1000.0
    print("ok  QI post/void")


def test_pos_slip_post(env):
    env.stock_lot(1000)
    lines = [{"part_no": "P1", "quantity": 5, "uom": "EA",
              "pack_uom": "", "pack_qty": 0, "unit_price": 15.0}]
    env.run("add_pos_slip", "post",
            {"slip_no": "PS-1", "issue_date": "2026-12-13",
             "status": "Draft"}, lines)
    assert env.item()["on_hand"] == 995.0, env.item()
    print("ok  POS slip post removes 5")


def test_insufficient_stock_fails_loudly(env):
    lines = [{"part_no": "P1", "issue_qty": 5000, "uom": "EA",
              "pack_uom": "", "pack_qty": 0}]
    with pytest.raises(ScriptError):
        env.run("add_issue", "post",
                {"issue_no": "IS-2", "issue_date": "2026-12-13",
                 "warehouse": "MAIN", "status": "Draft"}, lines)
    assert env.item()["on_hand"] == 1000.0, env.item()
    print("ok  over-issue raises and leaves stock untouched")


# ───────────────────────── delivery / picking ─────────────────────────

def test_delivery_picking_confirm(env):
    # stock the warehouse through GRN + put-away
    env.run("add_grn", "post", grn_fields(), grn_lines(300))
    env.run("add_grn", "generate_pa", grn_fields(status="Posted"),
            grn_lines(300))
    so_fields = {"so_number": "SO-7", "so_date": "2026-12-13",
                 "status": "Confirmed"}
    env.run("add_so", "post", so_fields,
            [{"part_no": "P1", "order_qty": 100, "uom": "EA",
              "pack_uom": "", "pack_qty": 0}])
    do_lines = [{"part_no": "P1", "ship_qty": 40, "uom": "EA",
                 "pack_uom": "", "pack_qty": 0}]
    msg, _ = env.run("add_delivery", "generate_pk",
                     {"do_number": "DO-1", "do_date": "2026-12-13",
                      "warehouse": "MAIN", "cust_code": "C1",
                      "cust_name": "Customer One", "so_number": "SO-7",
                      "status": "Draft"}, do_lines)
    assert "Picking List created" in msg, msg
    pk = env.docs("picking_list")[0]
    pk_lines = env.docs("pk_line")
    assert len(pk_lines) == 1 and pk_lines[0]["pick_qty"] > 0, pk_lines

    msg, _ = env.run("add_picking_list", "confirm_pick",
                     {"pk_no": pk["pk_no"], "warehouse": "MAIN",
                      "status": "Draft"},
                     [{"part_no": "P1", "pick_qty": pk_lines[0]["pick_qty"],
                       "pick_base_qty": pk_lines[0]["pick_base_qty"],
                       "storage_rowid": pk_lines[0]["storage_rowid"],
                       "uom": "EA", "pack_uom": "", "pack_qty": 0}])
    assert "storage rows updated" in msg, msg
    storage = env.docs("warehouse_storage")[0]
    assert storage["picked"] == 40.0, storage
    assert storage["balance"] == 260.0, storage

    env.run("add_delivery", "post",
            {"do_number": "DO-1", "do_date": "2026-12-13",
             "warehouse": "MAIN", "so_number": "SO-7", "status": "Draft"},
            do_lines)
    item = env.item()
    assert item["on_hand"] == 1260.0, item     # 1000 + 300 received - 40 shipped
    storage = env.docs("warehouse_storage")[0]
    assert storage["on_hand"] == 260.0, storage
    assert storage["picked"] == 0.0, storage   # shipped from the picked qty

    env.run("add_delivery", "void",
            {"do_number": "DO-1", "do_date": "2026-12-13",
             "warehouse": "MAIN", "so_number": "SO-7",
             "status": "Posted"}, do_lines)
    assert env.item()["on_hand"] == 1300.0, env.item()
    storage = env.docs("warehouse_storage")[0]
    assert storage["on_hand"] == 300.0, storage
    assert storage["picked"] == 40.0, storage
    print("ok  DO generate_pk -> confirm_pick -> post -> void")


# ───────────────────────── BOM ─────────────────────────

def test_bom_explode(env):
    env.add("item", {"part_no": "FG1", "part_name": "Finished",
                      "uom": "EA", "on_hand": 0.0})
    # BOM items are stored as one bom_line row with nested _tree_data
    bom_rid = env.add("bom", {"model_no": "FG1", "bom_no": "BOM-1",
                              "base_qty": 1, "status": "Active"})
    env.add("bom_line", {"_parent_rowid": bom_rid, "_tree_data": [
        {"part_no": "P1", "part_name": "Part One", "qty": 2,
         "per": 1, "uom": "EA", "part_level": "PART"}]})
    msg, _ = env.run("add_bom_explosion", "explode",
                     {"bom_no": "BOM-1", "source_bom": "FG1",
                      "compute_qty": 10, "status": "Draft"})
    assert "BOM exploded" in msg, msg
    rows = env.docs("explosion_line")
    assert rows and rows[0]["part_no"] == "P1", rows
    assert rows[0]["total_usage"] == 20.0, rows
    print("ok  BOM explode produces 20 P1 for qty 10")


# ───────────────────────── PO void / partial receipt ─────────────────────────

def test_po_void_blocked_after_goods_received(env):
    lines = [{"part_no": "P1", "order_qty": 200, "uom": "EA",
              "pack_uom": "", "pack_qty": 0}]
    po_rid = env.add("po", {"po_number": "PO-1", "po_date": "2026-12-13",
                            "status": "Posted"})
    env.run("add_po", "post", {"po_number": "PO-1", "po_date": "2026-12-13",
                               "status": "Draft"}, lines, id_=po_rid)
    env.add("po_line", {"part_no": "P1", "order_qty": 200,
                        "received_qty": 50, "unit_cost": 10.0,
                        "_parent_rowid": po_rid})

    with pytest.raises(ScriptError):
        env.run("add_po", "void", {"po_number": "PO-1",
                                   "po_date": "2026-12-13",
                                   "status": "Posted"}, lines, id_=po_rid)
    assert env.item()["on_order"] == 200.0, env.item()
    print("ok  PO void blocked once goods are received")



def test_grn_void_with_po_reverses_received(env):
    env.add("po", {"po_number": "PO-9", "po_date": "2026-12-13",
                   "status": "Posted"})
    po_rid = env.docs("po")[0]["_rowid"]
    env.add("po_line", {"part_no": "P1", "order_qty": 200,
                        "received_qty": 0, "unit_cost": 10.0,
                        "_parent_rowid": po_rid})
    doc = dict(env.item())
    doc.pop("_rowid", None)
    doc["on_order"] = 200.0
    env.db.execute('UPDATE "item" SET data=? WHERE rowid=?',
                   (json.dumps(doc), env.item_rid))

    env.run("add_grn", "post", grn_fields(po_number="PO-9"), grn_lines(50))
    assert env.item()["on_order"] == 150.0, env.item()
    assert env.docs("po_line")[0]["received_qty"] == 50.0

    env.run("add_grn", "void", grn_fields(po_number="PO-9", status="Posted"),
            grn_lines(50))
    assert env.item()["on_order"] == 200.0, env.item()
    assert env.docs("po_line")[0]["received_qty"] == 0.0
    print("ok  GRN void restores PO on_order and received_qty")



def test_po_post_converts_pack_uom_to_base(env):
    doc = dict(env.item())
    doc.pop("_rowid", None)
    doc.update({"uom": "EA", "pack_uom": "BOX", "pack_qty": 10.0})
    env.db.execute('UPDATE "item" SET data=? WHERE rowid=?',
                   (json.dumps(doc), env.item_rid))
    lines = [{"part_no": "P1", "order_qty": 2, "uom": "BOX",
              "pack_uom": "BOX", "pack_qty": 10}]
    env.run("add_po", "post", {"po_number": "PO-2", "po_date": "2026-12-13",
                               "status": "Draft"}, lines)
    assert env.item()["on_order"] == 20.0, env.item()
    print("ok  PO post converts 2 BOX -> +20 EA on_order")



# ───────────────────────── web order picking scope ─────────────────────────

def test_wo_generate_pk_respects_customer(env):
    env.stock_lot(100, warehouse="MAIN")
    # storage for C1 (already) and a second customer C2
    env.add("warehouse_storage", {
        "part_no": "P1", "part_name": "Part One", "warehouse": "MAIN",
        "location": "R1C2L1", "on_hand": 100.0, "picked": 0.0,
        "balance": 100.0, "allocated": 0.0, "available": 100.0,
        "lot_no": "", "grn_no": "GRN-2", "entry_date": "2026-12-02",
        "uom": "EA", "customer": "C2"})
    for row in env.docs("warehouse_storage"):
        if row.get("customer") != "C2":
            doc = dict(row)
            doc.pop("_rowid", None)
            doc["customer"] = "C1"
            env.db.execute('UPDATE "warehouse_storage" SET data=? WHERE rowid=?',
                           (json.dumps(doc), row["_rowid"]))

    msg, ctx = env.run("add_wo", "generate_pk",
                       {"wo_number": "WO-1", "wo_date": "2026-12-13",
                        "warehouse": "MAIN", "cust_code": "C1",
                        "cust_name": "Customer One", "status": "Draft"},
                       [{"part_no": "P1", "order_qty": 30, "uom": "EA",
                         "pack_uom": "", "pack_qty": 0}])
    assert "Picking List" in msg, msg
    picked = env.docs("pk_line")
    assert len(picked) == 1, picked
    grns = [p.get("grn_no") for p in picked]
    assert grns == ["SEED"], grns      # only C1's stock, not C2/GRN-2
    print("ok  WO generate_pk only allocates the customer's stock")



# ───────────────────────── BOM compute / rollup ─────────────────────────

def test_bom_compute_and_rollup(env):
    env.add("item", {"part_no": "FG1", "part_name": "Finished",
                      "uom": "EA", "on_hand": 0.0})
    bom_rid = env.add("bom", {"model_no": "FG1", "bom_no": "BOM-1",
                               "base_qty": 1, "status": "Active"})
    env.add("bom_line", {"_parent_rowid": bom_rid, "_tree_data": [
        {"part_no": "P1", "qty": 2, "per": 1, "uom": "EA",
         "part_level": "PART"},
        {"part_no": "P2", "qty": 1, "per": 1, "uom": "EA",
         "part_level": "PART"}]})
    msg, ctx = env.run("add_bom", "compute_bom",
                       {"model_no": "FG1", "bom_no": "BOM-1",
                        "status": "Active"},
                       None, vars_={"_compute_qty": 10})
    assert msg == "", msg
    result = ctx["vars"].get("result") or []
    rollup = ctx["vars"].get("rollup") or []
    assert len(result) == 2, result
    usage = {r["part_no"]: r["total_usage"] for r in result}
    assert usage == {"P1": 20.0, "P2": 10.0}, usage
    assert len(rollup) == 2, rollup
    print("ok  BOM compute 10 x (2 P1 + 1 P2) = 20 / 10 and rollup")


def test_blank_ordering_compare_is_false():
    """A blank/missing numeric must never compare as greater than zero."""
    ex = ScriptExecutor(None, {})
    assert ex._compare("", ">", 0) is False
    assert ex._compare(None, ">", 0) is False
    assert ex._compare(0, ">", 0) is False
    assert ex._compare(5, ">", 0) is True
    assert ex._compare("", "=", "") is True
    print("ok  blank ordering compares are False (PO void guard)")


# ───────────────────────── costing / rounding ─────────────────────────

def test_grn_receive_normalizes_pack_cost(env):
    doc = dict(env.item())
    doc.pop("_rowid", None)
    doc.update({"uom": "EA", "pack_uom": "BOX", "pack_qty": 10.0})
    env.db.execute('UPDATE "item" SET data=? WHERE rowid=?',
                   (json.dumps(doc), env.item_rid))
    env.run("add_grn", "post", grn_fields(), [
        {"part_no": "P1", "received_qty": 2, "uom": "BOX",
         "pack_uom": "BOX", "pack_qty": 10.0, "unit_cost": 5.0,
         "lot_no": ""}])
    item = env.item()
    assert item["on_hand"] == 1020.0, item
    lot = env.docs("item_lot")[0]
    assert lot["on_hand"] == 20.0 and lot["unit_cost"] == 0.5, lot
    card = [c for c in env.docs("item_card") if c["trans_type"] == "RECV"][0]
    assert card["unit_cost"] == 0.5, card
    print("ok  GRN 2 BOX @ 5.00 -> cost 0.50/EA (not 5.00)")


def test_issue_cost_is_fifo_average_across_lots(env):
    env.add("item_lot", {"entry_date": "2026-12-01", "doc_no": "G1",
                         "lot_no": "", "warehouse": "MAIN", "on_hand": 10.0,
                         "uom": "EA", "unit_cost": 0.5,
                         "_parent_rowid": env.item_rid})
    env.add("item_lot", {"entry_date": "2026-12-02", "doc_no": "G2",
                         "lot_no": "", "warehouse": "MAIN", "on_hand": 10.0,
                         "uom": "EA", "unit_cost": 1.5,
                         "_parent_rowid": env.item_rid})
    lines = [{"part_no": "P1", "issue_qty": 15, "uom": "EA",
              "pack_uom": "", "pack_qty": 0}]
    env.run("add_issue", "post",
            {"issue_no": "IS-1", "issue_date": "2026-12-13",
             "warehouse": "MAIN", "status": "Draft"}, lines)
    card = [c for c in env.docs("item_card")
            if c["trans_type"] == "ISSUE"][0]
    # 10 EA @ 0.50 + 5 EA @ 1.50 = 12.50 / 15 = 0.8333
    assert round(card["unit_cost"], 4) == 0.8333, card
    lots = env.docs("item_lot")
    assert len(lots) == 1 and lots[0]["on_hand"] == 5.0, lots
    assert lots[0]["unit_cost"] == 1.5, lots
    print("ok  Issue cost = FIFO weighted average (0.8333), lot2 left 5")


def test_issue_rounds_quantities_to_six_decimals(env):
    env.add("item_lot", {"entry_date": "2026-12-01", "doc_no": "G1",
                         "lot_no": "", "warehouse": "MAIN",
                         "on_hand": 3.0, "uom": "EA", "unit_cost": 1.0,
                         "_parent_rowid": env.item_rid})
    env.run("add_issue", "post",
            {"issue_no": "IS-1", "issue_date": "2026-12-13",
             "warehouse": "MAIN", "status": "Draft"},
            [{"part_no": "P1", "issue_qty": 0.333333, "uom": "EA",
              "pack_uom": "", "pack_qty": 0}])
    item = env.item()
    assert item["on_hand"] == 999.666667, item
    print("ok  fractional issue keeps 6-decimal precision")


if __name__ == "__main__":
    print("Run with pytest: python -m pytest tests/test_transactions.py -q")
