"""Server GUI dialog: every adapter shows its own fields (PyroDB included).

Reported: "parameter UI ก็พังไปด้วย แสดงไม่ครบหรือผิดพลาดอย่างแรง" - the Add
New Company dialog showed only Company Name + Server Adapter and nothing else.
Cause: refresh_fields() packed the adapter frames with ``before=active_check``
while active_check was not managed yet, so Tk raised TclError on the very first
call and the dialog stopped building after the combobox.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

tk = pytest.importorskip("tkinter")
ttk = tk
from tkinter import ttk  # noqa: E402

import server  # noqa: E402


class Stub:
    def __init__(self, root):
        self.root = root


def open_dialog(company):
    try:
        root = tk.Tk()
    except tk.TclError as exc:          # no display / headless CI
        pytest.skip(f"Tk unavailable: {exc}")
    root.withdraw()
    root.wait_window = lambda _w: None  # do not block
    server.ServerManagerGUI._company_dialog(
        Stub(root), "Add New Company", company)
    dlg = [w for w in root.winfo_children()
           if isinstance(w, tk.Toplevel)][-1]
    return root, dlg


def _visible(widget):
    for child in widget.winfo_children():
        if isinstance(child, tk.Frame) and not child.winfo_manager():
            if not isinstance(child.master, tk.Canvas):
                continue
        yield child
        yield from _visible(child)


def labels(dlg):
    return [str(w.cget("text")) for w in _visible(dlg)
            if isinstance(w, tk.Label) and w.winfo_manager()]


def entries(dlg):
    return [w.get() for w in _visible(dlg)
            if isinstance(w, tk.Entry) and w.winfo_manager()]


def combobox(dlg):
    for w in _visible(dlg):
        if isinstance(w, ttk.Combobox):
            return w
    return None


def test_pyrodb_shows_only_its_fields():
    root, dlg = open_dialog({"adapter": "pyrodb"})
    try:
        texts = labels(dlg)
        assert any("PyroDB Host" in t for t in texts), texts
        assert any("PyroDB Database Name" in t for t in texts), texts
        assert any("PyroDB API Key" in t for t in texts), texts
        for other in ("Postgres", "Firebird", "SQLite File", "WebSocket"):
            assert not any(other in t for t in texts), (other, texts)
        print("ok  pyrodb: only the PyroDB fields are packed")
    finally:
        root.destroy()


def test_switching_adapter_swaps_fields():
    root, dlg = open_dialog({"adapter": "sqlite"})
    try:
        box = combobox(dlg)
        assert box is not None
        assert any("SQLite File" in t for t in labels(dlg))

        box.set("postgres")
        box.event_generate("<<ComboboxSelected>>")
        root.update()
        texts = labels(dlg)
        assert any("Postgres Host" in t for t in texts), texts
        assert not any("SQLite File" in t for t in texts), texts

        box.set("pyrodb_mongo")
        box.event_generate("<<ComboboxSelected>>")
        root.update()
        texts = labels(dlg)
        assert any("PyroDB Host" in t for t in texts), texts
        assert not any("Postgres Host" in t for t in texts), texts
        assert "27017" in entries(dlg), entries(dlg)
        print("ok  sqlite -> postgres -> pyrodb_mongo swaps fields, port 27017")
    finally:
        root.destroy()


def test_existing_pyrodb_company_is_prefilled():
    root, dlg = open_dialog({"adapter": "pyrodb",
                             "db_url": "http://localhost:8087",
                             "db_name": "NittoSeiko"})
    try:
        values = entries(dlg)
        assert "localhost" in values, values
        assert "8087" in values, values
        assert "NittoSeiko" in values, values
        print("ok  existing company prefills:", values)
    finally:
        root.destroy()


if __name__ == "__main__":
    test_pyrodb_shows_only_its_fields()
    test_switching_adapter_swaps_fields()
    test_existing_pyrodb_company_is_prefilled()
    print("ALL SERVER DIALOG TESTS PASSED")
