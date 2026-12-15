"""Backup/Restore shows live progress (like nocoder) instead of looking hung.

The transfer runs on the UI thread with a progress callback that repaints a
small window (table i/N, rows, elapsed, bar) and reads ESC to cancel.
"""
import curses
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest  # noqa: E402

from test_f4_lookup_smoke import FakeWin      # noqa: E402
from dsl_lib.adapters import SQLiteAdapter    # noqa: E402
from dsl_lib.runner import ScriptRunner       # noqa: E402


class Win(FakeWin):
    """nodelay getch + erase that keeps the drawing for assertions."""

    def erase(self):
        pass

    def getch(self):
        return FakeWin.keys.pop(0) if FakeWin.keys else -1


class Stub:
    _open_backup_transfer = ScriptRunner._open_backup_transfer
    _drop_lookup_cache_after_bulk_write = (
        ScriptRunner._drop_lookup_cache_after_bulk_write)

    def __init__(self, db, folder):
        self.db = db
        self.folder = folder
        self.popups = []
        self.lookup_data = {}
        self._lookup_lazy = set()
        self._lookups_dirty = False
        self._lookup_cache_key = ""        # no cache in this test

    def _prompt_text(self, *_a, **_k):
        return self.folder

    def _confirm_action(self, *_a, **_k):
        return True

    def _show_multiline_popup(self, stdscr, title, text):
        self.popups.append((title, text))


@pytest.fixture
def sandbox(monkeypatch):
    drawn = []

    def newwin(h, w, y, x):
        win = Win(h, w)
        drawn.append(win)
        return win

    monkeypatch.setattr(curses, "newwin", newwin)
    monkeypatch.setattr(curses, "curs_set", lambda _n: 0)

    tmp = tempfile.mkdtemp()
    folder = os.path.join(tmp, "csv_backup")
    yield tmp, folder, drawn
    shutil.rmtree(tmp, ignore_errors=True)


def make_db(path, rows=5):
    db = SQLiteAdapter(path)
    db.connect()
    for table in ("item", "customer", "po"):
        db.execute(f'CREATE TABLE IF NOT EXISTS "{table}" (data TEXT)')
        for i in range(rows):
            db.execute(f'INSERT INTO "{table}" (data) VALUES (?)',
                       (json.dumps({"n": i}),))
    return db


def screen_text(drawn):
    return "\n".join(str(t) for win in drawn for (_y, _x, t) in win.written)


def test_export_shows_progress_and_writes_files(sandbox):
    tmp, folder, drawn = sandbox
    src = make_db(os.path.join(tmp, "src.db"))
    stub = Stub(src, folder)
    FakeWin.keys = []
    stub._open_backup_transfer(Win(40, 130), "export")

    text = screen_text(drawn)
    assert "Backup to CSV" in text, text[:300]
    assert "elapsed:" in text, text[:300]
    assert "Rows:" in text, text[:300]
    files = sorted(os.listdir(folder))
    assert "item.csv" in files and "_manifest.json" in files, files
    assert stub.popups and stub.popups[-1][0] == "Backup Complete", stub.popups
    print("ok  export: progress window +", len(files), "files")


def test_import_shows_progress_and_restores_rows(sandbox):
    tmp, folder, drawn = sandbox
    src = make_db(os.path.join(tmp, "src.db"))
    Stub(src, folder)._open_backup_transfer(Win(40, 130), "export")

    dst = make_db(os.path.join(tmp, "dst.db"), rows=0)
    drawn.clear()
    stub = Stub(dst, folder)
    FakeWin.keys = []
    stub._open_backup_transfer(Win(40, 130), "import")

    text = screen_text(drawn)
    assert "Restore from CSV" in text, text[:300]
    assert "Table " in text, text[:300]
    rows = dst.query('SELECT rowid AS rowid, data FROM "item"')
    assert len(rows) == 5, len(rows)
    assert stub.popups[-1][0] == "Backup Restored", stub.popups
    print("ok  import: progress window, item rows =", len(rows))


def test_escape_cancels_and_says_so(sandbox):
    tmp, folder, drawn = sandbox
    src = make_db(os.path.join(tmp, "src.db"))
    stub = Stub(src, folder)
    FakeWin.keys = [27]          # first progress event sets the cancel flag
    stub._open_backup_transfer(Win(40, 130), "export")

    title, text = stub.popups[-1]
    assert title == "Backup Complete", stub.popups
    assert "Cancelled early" in text, text
    print("ok  ESC cancels the export and reports it")


def test_firebird_identity_is_restarted_after_restore():
    """Restore inserts explicit rowids; the IDENTITY generator must jump past
    them or the next save fails with -803 (rowid = 1)."""
    from dsl_lib.backup_transfer import _bump_rowid_generator

    class FakeFirebirdAdapter:
        def __init__(self):
            self.sqls = []

        def query(self, sql, params=()):
            return [{"mx": 35}]

        def execute(self, sql, params=()):
            self.sqls.append(sql)
            return (0, None)

    db = FakeFirebirdAdapter()
    _bump_rowid_generator(db, "item")
    joined = " | ".join(db.sqls)
    assert 'ALTER SEQUENCE "gen_item_id" RESTART WITH 36' in joined, joined
    assert ('ALTER TABLE "item" ALTER COLUMN "rowid" RESTART WITH 36'
            in joined), joined
    print("ok  identity + sequence restarted past max(rowid)")

    class OtherAdapter(FakeFirebirdAdapter):
        pass

    OtherAdapter.__name__ = "SQLiteAdapter"
    other = OtherAdapter()
    _bump_rowid_generator(other, "item")
    assert other.sqls == [], other.sqls
    print("ok  non-Firebird adapters are untouched")


if __name__ == "__main__":
    print("Run with pytest: python -m pytest tests/test_backup_progress.py -q")
