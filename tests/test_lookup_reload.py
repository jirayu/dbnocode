"""Lookup cache must survive a transient DB read failure.

Reported: "some time Purchase Order can no longer pick vendor" — a failed
vendor read used to replace the cache with [], so the F4 picker said
"No records found" for the rest of the session (and while the 5 s throttle
held). A failed table read now keeps the previous rows.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dsl_lib.runner import ScriptRunner      # noqa: E402


class FakeDB:
    def __init__(self):
        self.fail_vendor = False

    def _docs(self, table):
        if table == "vendor":
            if self.fail_vendor:
                raise RuntimeError("bridge down")
            return [{"rowid": 1, "data": json.dumps({"vendor_code": "VESPA",
                                                     "vendor_name": "VESPA"})},
                    {"rowid": 2, "data": json.dumps({"vendor_code": "NTSK",
                                                     "vendor_name": "NITTO"})}]
        if table == "customer":
            return [{"rowid": 1, "data": json.dumps({"cust_code": "ESTECH"})}]
        return []

    def query(self, sql, params=()):
        table = next((t for t in ("vendor", "customer") if t in sql), None)
        if "COUNT(*)" in sql.upper():
            rows = self._docs(table) if table else []
            mx = max([r.get("rowid", 0) for r in rows] or [0])
            return [{"n": len(rows), "mx": mx}]
        return self._docs(table) if table else []


class Host:
    _load_lookups = ScriptRunner._load_lookups
    _reload_lookups = ScriptRunner._reload_lookups
    _reload_one_lookup = ScriptRunner._reload_one_lookup
    _lookup_tables = ScriptRunner._lookup_tables
    _lookup_stats = ScriptRunner._lookup_stats
    _parse_lookup_rows = ScriptRunner._parse_lookup_rows
    _read_lookup_table = ScriptRunner._read_lookup_table
    _effective_cache_key = ScriptRunner._effective_cache_key
    LOOKUP_EAGER_MAX_ROWS = ScriptRunner.LOOKUP_EAGER_MAX_ROWS
    _log = staticmethod(lambda *a, **k: None)

    def __init__(self, db):
        self.db = db
        self.app = {"forms": {"po": [
            {"id": "vendor_code", "lookup": "vendor"},
            {"id": "cust_code", "lookup": "customer"},
        ]}, "grids": {}}
        self.lookup_data = {}
        self._lookup_cache_key = ""      # no disk cache in this test
        self._lookup_failed = set()
        self._lookup_lazy = set()


def test_failed_reload_keeps_cached_rows():
    db = FakeDB()
    host = Host(db)
    host.lookup_data = host._load_lookups()
    assert len(host.lookup_data["vendor"]) == 2, host.lookup_data

    db.fail_vendor = True                     # transient bridge failure
    host._reload_lookups()
    assert len(host.lookup_data["vendor"]) == 2, "cache was blanked by a failed read"
    assert host.lookup_data["vendor"][0]["vendor_name"] == "VESPA"

    db.fail_vendor = False                    # recovered, sees the 2nd vendor
    host._reload_lookups()
    assert len(host.lookup_data["vendor"]) == 2
    print("ok  failed vendor read keeps the cached picker rows")


def test_genuinely_empty_table_stays_empty():
    db = FakeDB()
    host = Host(db)
    host.lookup_data = host._load_lookups()

    class EmptyVendor(FakeDB):
        def _docs(self, table):
            if table == "vendor":
                return []                     # real "no rows", not a failure
            return super()._docs(table)

    host.db = EmptyVendor()
    host._reload_lookups()
    assert host.lookup_data["vendor"] == [], host.lookup_data["vendor"]
    print("ok  a genuinely empty table still empties (deleted vendors disappear)")


if __name__ == "__main__":
    test_failed_reload_keeps_cached_rows()
    test_genuinely_empty_table_stays_empty()
    print("ALL LOOKUP RELOAD TESTS PASSED")
