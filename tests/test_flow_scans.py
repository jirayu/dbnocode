"""Transaction-flow data reads are filtered server-side (no full-table scans).

Audit follow-up: a 3,000-row item table (or years of po_line / item_lot rows)
must not be read in full for a save/post/append/next-number step over a WAN
link. These helpers push the simple equality/prefix filters into SQL.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dsl_lib.runner import ScriptRunner      # noqa: E402


class FakeDB:
    def __init__(self, tables):
        self.tables = tables
        self.queries = []
        self.writes = []

    def query(self, sql, params=()):
        self.queries.append((sql, params))
        table = next((t for t in self.tables if f'"{t}"' in sql), None)
        docs = list(self.tables.get(table, []))
        if " LIKE ?" in sql:
            import re
            out = []
            for pattern in params:
                m = re.match(r'^%"([^"]+)": (.*)%$', str(pattern))
                if not m:
                    continue
                key = m.group(1)
                rest = m.group(2)
                if rest.startswith('"') and not rest.endswith('"'):
                    prefix = rest[1:]
                    out.extend(d for d in docs
                               if str(d.get(key, "")).startswith(prefix))
                else:
                    value = json.loads(rest)
                    out.extend(d for d in docs if d.get(key) == value)
            seen = set()
            unique = []
            for doc in out:
                rid = doc.get("rowid")
                if rid in seen:
                    continue
                seen.add(rid)
                unique.append(doc)
            docs = unique
        if "rowid=?" in sql:
            docs = [d for d in docs if d.get("rowid") == params[0]]
        return [{"rowid": d.get("rowid"), "data": json.dumps(d)} for d in docs]

    def execute(self, sql, params=()):
        self.writes.append((sql, params))
        return (1, None)


def make_runner(tables):
    r = ScriptRunner.__new__(ScriptRunner)
    r.db = FakeDB(tables)
    r.app = {"grids": {"item_grid": {"parent": "item_form"},
                       "lot_grid": {"parent": "item_lot_form"}},
             "forms": {"item_form": [{"id": "part_no", "prefix": "ITM"},
                                     {"id": "online_id"}]}}
    r.lookup_data = {}
    r._lookup_failed = set()
    r._lookup_lazy = set()
    r._log = lambda *_a, **_k: None
    r._lookup_cache_key = ""
    r.db_connect_error = None
    r.is_fallback = False
    return r


ITEMS = [{"rowid": 1, "part_no": "ITM-00001", "online_id": "abc"},
         {"rowid": 2, "part_no": "ITM-00002", "online_id": "def"}]
LOTS = [{"rowid": 10, "_parent_rowid": 1, "lot_no": "L1"},
        {"rowid": 11, "_parent_rowid": 1, "lot_no": "L2"},
        {"rowid": 12, "_parent_rowid": 2, "lot_no": "L3"}]


def _like_queries(runner):
    return [sql for sql, _p in runner.db.queries if '"data" LIKE ?' in sql]


def test_detail_grid_filters_by_parent():
    r = make_runner({"item_lot": [dict(d) for d in LOTS]})
    rows = r._load_grid_data("lot_grid", parent_rowid=1)
    assert len(rows) == 2, rows
    assert _like_queries(r), r.db.queries
    print("ok  detail grid: filtered by _parent_rowid")


def test_save_detail_filters_by_parent():
    r = make_runner({"item_lot": [dict(d) for d in LOTS]})
    r._save_detail_grid_data("lot_grid", [{"lot_no": "NEW"}], parent_rowid=2)
    assert _like_queries(r), r.db.queries
    deletes = [(sql, params) for sql, params in r.db.writes
               if sql.startswith("DELETE")]
    assert deletes and deletes[0][1] == (12,), deletes
    print("ok  save detail: deletes only this parent's rows")


def test_next_doc_no_filters_by_prefix():
    r = make_runner({"item": [dict(d) for d in ITEMS]})
    nxt = r._next_doc_no("item_form", "part_no", "ITM")
    assert nxt == "ITM-00003", nxt
    assert _like_queries(r), r.db.queries
    print("ok  next doc no: prefix-filtered scan")


def test_online_id_collision_check_is_filtered():
    r = make_runner({"item": [dict(d) for d in ITEMS]})
    # Deterministic candidate collides only if it equals a stored id
    r._gen_online_id = lambda seed: seed
    value = r._make_unique_online_id("abc", "item")
    assert value != "abc", value
    assert _like_queries(r), r.db.queries
    print("ok  online_id: collision check filtered")


if __name__ == "__main__":
    print("Run with pytest: python -m pytest tests/test_flow_scans.py -q")
