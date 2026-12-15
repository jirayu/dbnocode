"""TUI Add/Edit Company dialog: PyroDB needs an API Key field.

Reported: "Pyro DB might need to ask for api key which is no entry available
when setup new or edit" — the dialog only had Type/Company/Host/Port/Database;
field 6 was hidden for PyroDB types, so api_key could never be set.

Field 6 is now the **API Key** for pyrodb / pyrodb_mongo (masked), the
Password for firebird/remote, and hidden for sqlite.
"""
import curses
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest  # noqa: E402

from test_f4_lookup_smoke import FakeWin      # noqa: E402
import dsl_lib.runner as R                     # noqa: E402


class Stub:
    _edit_company_dialog = R.ScriptRunner._edit_company_dialog
    _pyrodb_db_name = staticmethod(R.ScriptRunner._pyrodb_db_name)
    _pyrodb_company_from_fields = staticmethod(
        R.ScriptRunner._pyrodb_company_from_fields)
    _pyrodb_mongo_company_from_fields = staticmethod(
        R.ScriptRunner._pyrodb_mongo_company_from_fields)
    _test_pyrodb_connection = R.ScriptRunner._test_pyrodb_connection
    _test_pyrodb_mongo_connection = R.ScriptRunner._test_pyrodb_mongo_connection


@pytest.fixture
def dialog(monkeypatch):
    created = []

    def newwin(h, w, y, x):
        win = FakeWin(h, w)
        created.append(win)
        return win

    monkeypatch.setattr(curses, "newwin", newwin)
    monkeypatch.setattr(curses, "curs_set", lambda _n: 0)

    def open_dialog(existing, keys):
        created.clear()
        FakeWin.keys = list(keys)
        stdscr = FakeWin(40, 130)
        return Stub()._edit_company_dialog(stdscr, existing), created

    return open_dialog


NITTO = {"company": "Nitto Seiko Thailand Co.,Ltd.", "adapter": "pyrodb",
         "db_url": "http://localhost:8087", "db_name": "NittoSeiko",
         "api_key": "good99a", "active": False}
SANWA = {"company": "Sanwa Food Industries (Thailand)",
         "adapter": "pyrodb_mongo", "db_url": "mongodb://127.0.0.1:27017",
         "db_name": "SanwaFood", "api_key": "good99a", "active": True}


def _text(win):
    return [str(t) for (_y, _x, t) in win.written]


def test_edit_shows_masked_api_key_and_saves_it(dialog):
    res, wins = dialog(NITTO, [curses.KEY_F10])
    labels = _text(wins[0])
    assert any("API Key" in t for t in labels), labels
    assert any(t.strip() == "*" * 7 for t in labels), labels
    assert res["api_key"] == "good99a", res
    assert res["adapter"] == "pyrodb", res
    print("ok  edit: API Key row shown (masked), prefilled and saved")


def test_mongo_company_uses_27017(dialog):
    res, wins = dialog(SANWA, [curses.KEY_F10])
    assert any("27017" in t for t in _text(wins[0])), _text(wins[0])
    assert res["adapter"] == "pyrodb_mongo", res
    assert res["db_url"] == "mongodb://127.0.0.1:27017", res
    assert res["api_key"] == "good99a", res
    print("ok  edit(mongo): port 27017 and API Key preserved")


def test_typing_replaces_the_api_key(dialog):
    keys = [9, 9, 9, 9, 9] + [8] * 7 + list(b"newkey") + [curses.KEY_F10]
    res, _wins = dialog(NITTO, keys)
    assert res["api_key"] == "newkey", res
    print("ok  typed a new API Key:", res["api_key"])


def test_add_new_mongo_company(dialog):
    keys = [32] * 5                      # sqlite -> ... -> pyrodb_mongo
    keys += [9] + list(b"Sanwa2")        # Company Name
    keys += [9, 9, 9] + list(b"SanwaFood2")   # host, port, db
    keys += [9] + list(b"k1")            # API Key (user field skipped)
    keys += [curses.KEY_F10]
    res, _wins = dialog(None, keys)
    assert res is not None, "dialog returned None"
    assert res["adapter"] == "pyrodb_mongo", res
    assert res["db_url"] == "mongodb://localhost:27017", res
    assert res["api_key"] == "k1", res
    print("ok  add new: pyrodb_mongo 27017 + api key:", res)


def test_firebird_still_keeps_password_separate(dialog):
    keys = [32] * 2 + [9] + list(b"FB")             # type firebird, company
    keys += [9, 9, 9] + list(b"x.fdb")              # host, port, database
    keys += [9] + list(b"sysdba")                   # user
    keys += [9] + list(b"secret")                   # password
    keys += [curses.KEY_F10]
    res, _wins = dialog(None, keys)
    assert res is not None, "dialog returned None"
    assert res["adapter"] == "firebird", res
    assert res["password"] == "secret", res
    assert "api_key" not in res, res
    print("ok  firebird password unchanged:", res)


if __name__ == "__main__":
    print("Run with pytest: python -m pytest tests/test_company_dialog.py -q")
