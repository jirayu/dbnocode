"""Thai print description store — ENGLISH description -> equivalent THAI
description.

This is NOT language translation: the curses UI cannot display or accept
Thai (or any foreign script), so printed documents need an equivalent
description in Thai keyed by the English text. Keyed by the description
itself, NOT by table or record: whenever Thai is typed via Alt-L for a
value, the pair (english, thai) is saved here, so the SAME description
anywhere in the program (any document, any report, any master — PO, GRN,
SO, report rows) prints with its Thai version. The "ไม่สนใจว่าจะต้อง table
ไหน" store: lookup chains (GRN vendor_name <- po <- vendor) need no
special handling because the text itself is the key. Other foreign-
language descriptions can be added later as additional columns/rows.

Storage follows the thai_memo/thai_phrase pattern: a `thai_name` table in
the app database (original VARCHAR PK) with a JSON side file mirror as
fallback when the DB is unavailable.
"""
import datetime
import json
import os

_SIDE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "thai_name_side.json")

_TABLE_OK = {}        # id(db) -> True/False (DDL attempted and succeeded?)
_ORIG_LEN = 500
_THAI_LEN = 2000
_FIELD_LEN = 100


def _side_load() -> dict:
    try:
        with open(_SIDE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _side_save(data: dict) -> None:
    try:
        with open(_SIDE_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=0)
    except Exception:
        pass  # fallback mirror is best-effort


def _ensure_table(db) -> bool:
    """Create thai_name once per adapter instance. Returns True when the
    table is usable (False → caller falls back to the JSON mirror)."""
    if db is None:
        return False
    tag = id(db)
    if tag in _TABLE_OK:
        return _TABLE_OK[tag]
    try:
        db.execute(
            "CREATE TABLE IF NOT EXISTS thai_name ("
            "original VARCHAR(500) PRIMARY KEY, "
            "thai_text VARCHAR(2000), "
            "field VARCHAR(100), "
            "updated_at VARCHAR(32))")
        _TABLE_OK[tag] = True
    except Exception:
        # Firebird reports "already exists" as an error too — treat as OK
        try:
            db.query("SELECT original FROM thai_name WHERE 1=0")
            _TABLE_OK[tag] = True
        except Exception:
            _TABLE_OK[tag] = False
    return _TABLE_OK[tag]


def put_name(db, original: str, thai: str, field: str = "") -> bool:
    """Upsert one description pair. Skipped when either side is empty or
    both texts are identical. Returns True when written to the DB; False
    means only the JSON fallback holds it."""
    original = (original or "").strip()
    thai = (thai or "").strip()
    if not original or not thai or original == thai:
        return False
    field = (field or "")[:_FIELD_LEN]
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    data = _side_load()                      # JSON mirror always
    data[original[:_ORIG_LEN]] = thai[:_THAI_LEN]
    _side_save(data)

    if not _ensure_table(db):
        return False
    try:
        db.execute("DELETE FROM thai_name WHERE original = ?",
                   (original[:_ORIG_LEN],))
        db.execute(
            "INSERT INTO thai_name (original, thai_text, field, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (original[:_ORIG_LEN], thai[:_THAI_LEN], field, now))
        return True
    except Exception:
        return False


def get_all(db) -> dict:
    """All descriptions as {original: thai}. DB rows win over the JSON
    mirror (the DB is the authoritative store)."""
    merged = dict(_side_load())
    if _ensure_table(db):
        try:
            for row in db.query("SELECT original, thai_text FROM thai_name"):
                k = str(row.get("original") or "").strip()
                v = str(row.get("thai_text") or "")
                if k and v:
                    merged[k] = v
        except Exception:
            pass
    return merged


def match(all_names: dict, original) -> str:
    """Look up one original text in a get_all() map: exact first, then
    case-insensitive (small table, linear scan is fine)."""
    orig = str(original or "").strip()
    if not orig or not all_names:
        return ""
    v = all_names.get(orig)
    if v:
        return v
    low = orig.casefold()
    for k, val in all_names.items():
        if str(k).casefold() == low:
            return str(val)
    return ""


def get_name(db, original) -> str:
    """Convenience: resolve one original text directly."""
    return match(get_all(db), original)


def delete_name(db, original) -> bool:
    """Remove one description pair from the DB table and the JSON mirror.
    Returns True when the DB row was deleted."""
    original = (original or "").strip()
    if not original:
        return False
    data = _side_load()
    if original in data:
        del data[original]
        _side_save(data)
    if not _ensure_table(db):
        return False
    try:
        db.execute("DELETE FROM thai_name WHERE original = ?", (original,))
        return True
    except Exception:
        return False
