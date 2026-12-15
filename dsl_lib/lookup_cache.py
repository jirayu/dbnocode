"""On-disk cache for lookup tables of large JSON doc tables.

fdb (Firebird) fetches result rows one round trip at a time, so reading a
3,000-row ``item`` table over a WAN link costs ~1 minute. Lookup tables are
read-mostly: the parsed rows are cached per company+table and validated with
two cheap queries (``COUNT(*)`` and ``MAX(rowid)``) before reuse, so switching
companies and opening F4 pickers stays instant.

The cache is invalidated per table whenever the app writes to that table, and
``force=True`` reloads from the database and refreshes the file.
"""
import hashlib
import json
import os
from pathlib import Path


def _cache_dir() -> Path:
    base = Path(os.path.expanduser("~")) / ".dbnocode-data" / "lookup_cache"
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return base


def _path(key: str, table: str) -> Path:
    digest = hashlib.sha1(f"{key}|{table}".encode("utf-8")).hexdigest()[:16]
    return _cache_dir() / f"{table}-{digest}.json"


def load(key: str, table: str, count: int, max_rowid: int):
    """Return cached rows when they still match the table's count/max id."""
    try:
        data = json.loads(_path(key, table).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("count") != count or data.get("max_rowid") != max_rowid:
        return None
    rows = data.get("rows")
    return rows if isinstance(rows, list) else None


def save(key: str, table: str, count: int, max_rowid: int, rows: list) -> None:
    try:
        _path(key, table).write_text(
            json.dumps({"count": count, "max_rowid": max_rowid, "rows": rows},
                       ensure_ascii=False),
            encoding="utf-8")
    except OSError:
        pass


def clear(key: str) -> int:
    """Drop EVERY cached table for one company key.

    Bulk writers (CSV restore, reset) change row values without changing
    COUNT(*)/MAX(rowid), so the per-table validation cannot see them. Clearing
    the whole key forces the next read to refill from the database.
    """
    removed = 0
    for path in _cache_dir().glob("*-*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        # The file name carries only the table + a digest, so re-derive the
        # digest for each cached table name and compare.
        table = path.name.rsplit("-", 1)[0]
        if _path(key, table) == path:
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def invalidate(key: str, table: str) -> None:
    try:
        _path(key, table).unlink()
    except OSError:
        pass


def patch(key: str, table: str, rowid, doc=None, deleted: bool = False) -> bool:
    """Apply one app-side write to the cached rows.

    Returns False when there is no usable cache for the table (the caller can
    simply invalidate; the next read fills it).
    """
    path = _path(key, table)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    rows = data.get("rows")
    if not isinstance(rows, list):
        return False
    wanted = str(rowid)
    existed = any(str(r.get("rowid")) == wanted for r in rows)
    rows = [r for r in rows if str(r.get("rowid")) != wanted]
    if not deleted and doc is not None:
        rows.append(doc)
    if deleted:
        data["count"] = max(0, int(data.get("count") or 0) - (1 if existed else 0))
    elif not existed:
        data["count"] = int(data.get("count") or 0) + 1
    ids = []
    for row in rows:
        try:
            ids.append(int(row.get("rowid")))
        except (TypeError, ValueError):
            continue
    if ids:
        data["max_rowid"] = max(ids)
    data["rows"] = rows
    try:
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError:
        return False
    return True
