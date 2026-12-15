"""F4 lookup refresh must not wipe the rows it just loaded.

The per-table loader (`_reload_lookups(table)`) updates the shared
``lookup_data`` dict in place and returns that same dict. The renderer used to
``clear()`` its dict and then ``update(fresh)`` — with ``fresh`` being the same
object that emptied it, so every first F4 on a lazily-loaded table (item)
reported "No 'item' records to choose from".
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tui.layout import LayoutRenderer      # noqa: E402


class Host:
    _refresh_lookup_data = LayoutRenderer._refresh_lookup_data

    def __init__(self, loader):
        self.lookup_data = {"item": []}
        self.lookup_loader = loader
        self._lookup_reload_at = 0.0
        self.calls = []


def test_same_dict_loader_keeps_rows():
    host = Host(None)

    def loader(table=None):
        host.calls.append(table)
        host.lookup_data["item"] = [{"part_no": "ITM-00001"},
                                    {"part_no": "ITM-00002"}]
        return host.lookup_data          # same object, updated in place

    host.lookup_loader = loader
    rows = host._refresh_lookup_data("item")
    assert len(rows) == 2, rows
    assert host.calls == ["item"], host.calls
    print("ok  on-demand item load keeps its rows (no self-clear)")


def test_copy_loader_replaces_cache():
    host = Host(None)

    def loader(table=None):
        host.calls.append(table)
        return {"item": [{"part_no": "X"}]}

    host.lookup_loader = loader
    rows = host._refresh_lookup_data("item")
    assert len(rows) == 1 and host.lookup_data["item"][0]["part_no"] == "X", rows
    print("ok  a loader returning a new dict updates the cache")


def test_failed_load_retries_immediately():
    host = Host(None)
    attempts = {"n": 0}

    def loader(table=None):
        attempts["n"] += 1
        raise RuntimeError("bridge down")

    host.lookup_loader = loader
    assert host._refresh_lookup_data("item") == []
    assert host._lookup_reload_at == 0.0, host._lookup_reload_at
    assert host._refresh_lookup_data("item") == []
    assert attempts["n"] == 2, attempts
    print("ok  a failed load does not throttle the next F4")


def test_throttle_serves_cached_rows_without_reloading():
    host = Host(None)
    calls = {"n": 0}

    def loader(table=None):
        calls["n"] += 1
        host.lookup_data["item"] = [{"part_no": "A"}]
        return host.lookup_data

    host.lookup_loader = loader
    host._refresh_lookup_data("item")
    rows = host._refresh_lookup_data("item")      # within 5 s
    assert len(rows) == 1 and calls["n"] == 1, (rows, calls)
    print("ok  the 5 s throttle serves the cache")


if __name__ == "__main__":
    print("Run with pytest: python -m pytest tests/test_lookup_refresh.py -q")
