"""Seed (or remove) test Item Master rows in the active company.

Usage:
  python tools/seed_test_items.py                 # add 3000 TST- items
  python tools/seed_test_items.py --count 500     # add 500
  python tools/seed_test_items.py --delete        # remove TST- items
  python tools/seed_test_items.py --company "SaengManee Industries"

Rows use part_no ``TST-#####`` so they never collide with real item numbers
and ``--delete`` can find them again (the item table is a JSON document store,
so filtering happens in Python).
"""
import argparse
import json
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dsl_lib.adapters import (FirebirdAdapter, FirebirdDocStoreAdapter,  # noqa: E402
                              PyroDBAdapter, PyroDBMongoAdapter,
                              RemoteSQLAdapter, SQLiteAdapter)

PREFIX = "TST-"
CATEGORIES = ["Raw Material", "Packaging", "Finished Good", "Consumable"]
PART_TYPES = ["snack", "filler", "packing", "spare", "ingredient"]
UOMS = ["EA", "BOX", "KG", "L"]
PACKS = [0, 6, 12, 24, 50, 100]
NAMES = ["Widget", "Carton Insert", "Screw Set", "Label Roll", "Bearing",
         "Nut Assy", "Gasket", "Tape Roll", "Sensor", "Cable Tie"]
SIZES = ["S", "M", "L", "XL", "10mm", "12mm", "25mm", "50mm", "1L", "5L"]


def find_company(name=None):
    for path in ("remote_connections.json",
                 os.path.join(os.path.expanduser("~"), ".dbnocode-data",
                              "remote_connections.json")):
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                companies = json.load(fh)
            break
    else:
        raise SystemExit("remote_connections.json not found")
    if name:
        for company in companies:
            if company.get("company") == name:
                return company
        raise SystemExit(f"company not found: {name}")
    for company in companies:
        if company.get("active"):
            return company
    return companies[0]


def build_adapter(company):
    db_url = company.get("db_url", "")
    kind = company.get("adapter")
    if kind in ("firebird", "firebird-docstore") and not db_url:
        cls = (FirebirdDocStoreAdapter if kind == "firebird-docstore"
               else FirebirdAdapter)
        return cls(host=company.get("host", "localhost"),
                   port=int(company.get("port", 3050)),
                   db=company.get("database", ""),
                   user=company.get("user", "sysdba"),
                   pwd=company.get("password", "masterkey"))
    if kind == "pyrodb":
        return PyroDBAdapter(company.get("db_url") or "http://127.0.0.1:8087",
                             company.get("db_name") or company.get("company"),
                             api_key=company.get("api_key", ""))
    if kind == "pyrodb_mongo":
        return PyroDBMongoAdapter(
            company.get("db_url") or "mongodb://127.0.0.1:27017",
            company.get("db_name") or company.get("company"),
            api_key=company.get("api_key", ""))
    if db_url:
        return RemoteSQLAdapter(db_url, company.get("access_password", "")
                                or company.get("auth_token", ""))
    return SQLiteAdapter(company.get("db_file", "app.db"))


def make_doc(index, rnd):
    pack_qty = rnd.choice(PACKS)
    uom = rnd.choice(UOMS)
    unit_cost = round(rnd.uniform(0.4, 60.0), 2)
    unit_price = round(unit_cost * rnd.uniform(1.15, 1.8), 2)
    on_hand = rnd.choice([0, 0, rnd.randint(1, 500), rnd.randint(500, 5000)])
    return {
        "part_no": f"{PREFIX}{index:05d}",
        "part_name": f"{rnd.choice(NAMES)} {index:05d} {rnd.choice(SIZES)}",
        "code_name": f"TST{index:05d}",
        "category": rnd.choice(CATEGORIES),
        "part_type": rnd.choice(PART_TYPES),
        "part_level": rnd.choice(["", "RM", "FG"]),
        "uom": uom,
        "pack_uom": uom if pack_qty == 0 else rnd.choice(UOMS),
        "pack_qty": float(pack_qty),
        "recv_uom": uom,
        "issue_uom": uom,
        "barcode_tag": f"8851{rnd.randint(10000000, 99999999)}",
        "unit_cost": unit_cost,
        "pack_cost": round(unit_cost * (pack_qty or 1), 2),
        "unit_price": unit_price,
        "pack_price": round(unit_price * (pack_qty or 1), 2),
        "cbm": round(rnd.uniform(0.0005, 0.2), 4),
        "min_qty": float(rnd.choice([0, 10, 50, 100])),
        "max_qty": float(rnd.choice([0, 500, 1000, 5000])),
        "reorder_qty": float(rnd.choice([0, 50, 100, 250])),
        "moq": float(rnd.choice([0, 1, 10, 100])),
        "lead_days": float(rnd.choice([0, 7, 14, 30, 45])),
        "on_hand": float(on_hand),
        "on_order": 0.0,
        "allocated": 0.0,
        "back_order": 0.0,
        "available": float(on_hand),
        "specs": "",
        "udf": {"VENDOR_SKU": f"V-{index:05d}", "BARCODE": ""},
    }


def load_existing_test_items(db):
    """Return {part_no: rowid} for every TST- item already in the table."""
    rows = db.query('SELECT rowid AS rowid, data FROM "item"')
    existing = {}
    for row in rows:
        try:
            doc = json.loads(row.get("data") or "{}")
        except (TypeError, ValueError):
            continue
        if str(doc.get("part_no", "")).startswith(PREFIX):
            existing[doc["part_no"]] = int(row["rowid"])
    return existing


def delete_test_items(db, progress=None):
    """Delete every TST- item; returns the number removed."""
    existing = load_existing_test_items(db)
    removed = 0
    for i, rid in enumerate(sorted(existing.values()), 1):
        db.execute('DELETE FROM "item" WHERE rowid = ?', (rid,))
        removed += 1
        if progress and i % 500 == 0:
            progress(i, len(existing))
    return removed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=3000)
    parser.add_argument("--company", default=None)
    parser.add_argument("--delete", action="store_true")
    parser.add_argument("--batch", type=int, default=500)
    args = parser.parse_args()

    company = find_company(args.company)
    print(f"company: {company.get('company')} ({company.get('adapter')})")
    db = build_adapter(company)
    db.connect()
    try:
        db.execute('CREATE TABLE IF NOT EXISTS "item" (data TEXT)')
        existing = load_existing_test_items(db)

        if args.delete:
            print(f"deleting {len(existing)} {PREFIX} item(s)...")
            removed = delete_test_items(
                db, progress=lambda done, total: print(f"  deleted {done}/{total}"))
            total = len(db.query('SELECT rowid AS rowid FROM "item"'))
            print(f"deleted {removed} test item(s); item rows now {total}")
            return

        start = 1
        while f"{PREFIX}{start:05d}" in existing:
            start += 1
        todo = []
        index = start
        while len(todo) < args.count:
            part_no = f"{PREFIX}{index:05d}"
            if part_no not in existing:
                todo.append((index, part_no))
            index += 1

        rnd = random.Random(20261213)
        print(f"inserting {len(todo)} item(s) starting at {todo[0][1]} ...")
        begin = getattr(db, "begin", None)
        commit = getattr(db, "commit", None)
        written = 0
        for i, (idx, _part_no) in enumerate(todo, 1):
            doc = make_doc(idx, rnd)
            try:
                if begin and commit and (i - 1) % args.batch == 0:
                    begin()
                db.execute('INSERT INTO "item" (data) VALUES (?)',
                           (json.dumps(doc, ensure_ascii=False),))
                written += 1
            except Exception as exc:
                print(f"  row {idx} failed: {exc}")
                if commit:
                    try:
                        db.rollback()
                    except Exception:
                        pass
            if i % args.batch == 0:
                if commit:
                    commit()
                print(f"  inserted {written}/{len(todo)}")
        if commit:
            commit()

        total = len(db.query('SELECT rowid AS rowid FROM "item"'))
        sample = db.query('SELECT rowid AS rowid, data FROM "item"')
        print(f"done: {written} inserted, item table now {total} rows")
        if sample:
            last = max(sample, key=lambda r: int(r["rowid"]))
            doc = json.loads(last["data"])
            print("last row:", last["rowid"], doc.get("part_no"),
                  doc.get("part_name"))
    finally:
        try:
            db.disconnect()
        except Exception:
            pass


if __name__ == "__main__":
    main()
