"""Thai phrase dictionary — typed-once, reuse-forever.

Every Thai text confirmed in the Tk dialog (Alt-L memo editor and direct
Thai typing) is upserted here, so recurring phrases (vendor names,
addresses, item notes...) can be picked from a searchable list inside the
dialog instead of retyped every time.

Storage follows the thai_memo pattern: a `thai_phrase` table created on
demand in the app database through the adapter layer (SQLite / libSQL /
Postgres / Firebird), with a JSON side file mirror as fallback when the
DB is unavailable. The list is small and read whole — ordering is done in
Python so no dialect-specific LIMIT/OFFSET is needed.
"""
import datetime
import json
import os

try:
    from .thai_util import has_thai
except ImportError:  # direct-script execution
    from thai_util import has_thai

_SIDE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "thai_phrase_side.json")

_TABLE_OK = {}        # id(db) -> True/False (DDL attempted and succeeded?)
_PHRASE_LEN = 500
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
    """Create thai_phrase once per adapter instance. Returns True when the
    table is usable (False → caller falls back to the JSON mirror)."""
    if db is None:
        return False
    tag = id(db)
    if tag in _TABLE_OK:
        return _TABLE_OK[tag]
    try:
        db.execute(
            "CREATE TABLE IF NOT EXISTS thai_phrase ("
            "phrase VARCHAR(500) PRIMARY KEY, "
            "field VARCHAR(100), "
            "use_count INT, "
            "updated_at VARCHAR(32))")
        _TABLE_OK[tag] = True
    except Exception:
        # Firebird reports "already exists" as an error too — treat as OK
        try:
            db.query("SELECT phrase FROM thai_phrase WHERE 1=0")
            _TABLE_OK[tag] = True
        except Exception:
            _TABLE_OK[tag] = False
    return _TABLE_OK[tag]


def put(db, phrase: str, field: str = "") -> bool:
    """Upsert one phrase (bumps use_count, refreshes updated_at). Returns
    True when it was written to the DB; False means only the JSON
    fallback holds it. Empty phrases are ignored."""
    phrase = (phrase or "").strip()
    if not phrase:
        return False
    field = (field or "")[:_FIELD_LEN]
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # JSON mirror always — DB failure never loses the dictionary
    data = _side_load()
    rec = data.get(phrase) or {}
    try:
        rec["use_count"] = int(rec.get("use_count") or 0) + 1
    except Exception:
        rec["use_count"] = 1
    rec["field"] = field or str(rec.get("field") or "")
    rec["updated_at"] = now
    data[phrase[:_PHRASE_LEN]] = rec
    _side_save(data)

    if not _ensure_table(db):
        return False
    try:
        old = 0
        rows = db.query("SELECT use_count FROM thai_phrase WHERE phrase = ?",
                        (phrase[:_PHRASE_LEN],))
        if rows:
            try:
                old = int(rows[0].get("use_count") or 0)
            except Exception:
                old = 0
        db.execute("DELETE FROM thai_phrase WHERE phrase = ?",
                   (phrase[:_PHRASE_LEN],))
        db.execute(
            "INSERT INTO thai_phrase (phrase, field, use_count, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (phrase[:_PHRASE_LEN], field, old + 1, now))
        return True
    except Exception:
        return False


def get(db, field: str = "", limit: int = 60) -> list:
    """Phrases for the picker: same-field entries first, then everything
    else; most-used and most-recent first. DB rows win over the JSON
    mirror (the DB is the authoritative store); the mirror may still hold
    phrases written when the DB was down, so both are merged."""
    field = (field or "")[:_FIELD_LEN]
    merged = {}   # phrase -> record
    for p, rec in _side_load().items():
        if isinstance(rec, dict):
            merged[p] = dict(rec)
        else:  # very old side file — plain text values
            merged[p] = {"field": "", "use_count": 1, "updated_at": ""}
    if _ensure_table(db):
        try:
            rows = db.query(
                "SELECT phrase, field, use_count, updated_at FROM thai_phrase")
            for row in rows or []:
                p = str(row.get("phrase") or "").strip()
                if p:
                    merged[p] = {
                        "field": str(row.get("field") or ""),
                        "use_count": row.get("use_count") or 0,
                        "updated_at": str(row.get("updated_at") or ""),
                    }
        except Exception:
            pass

    def sort_key(item):
        p, rec = item
        same = 0 if (rec.get("field") or "") == field and field else 1
        try:
            uses = int(rec.get("use_count") or 0)
        except Exception:
            uses = 0
        return (same, -uses, rec.get("updated_at") or "", p)

    ordered = [p for p, _ in sorted(merged.items(), key=sort_key)]
    return ordered[:max(1, limit)]
