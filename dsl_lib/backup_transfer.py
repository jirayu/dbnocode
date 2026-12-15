"""CSV database backup/restore: one CSV per table, with JSON-encoded cells.

Ported from the NoCode (d:\\nocoder) ``app/csv_transfer.py`` admin screen and
adapted to this project's adapters and row model:

- Every business table is a JSON document store: one ``data`` column holding
  the record blob, keyed by ``rowid`` (implicit on SQLite/libSQL, a real
  column with a sequence on Firebird).  So a doc-table CSV has two columns:
  ``rowid,data``.
- The Thai tkinter-popup stores (``thai_memo``, ``thai_phrase``,
  ``thai_name``) are real column tables; their CSV carries the actual
  columns and they are upserted by their primary key (first column).
- Thai side-file mirrors (``tui/thai_*_side.json``) are copied into
  ``_side_files/`` on export and merged back on import, so Thai text typed
  via the popup dialog survives a backup/restore round trip even when the
  database was unavailable at type time.

The CSV is meant for moving a database between machines (or keeping an
occasional backup), not for hand-editing.  Every cell is JSON so strings
such as "00123", numbers, booleans and nested detail arrays survive a round
trip unchanged.

Import merges rather than replaces (same semantics as nocoder): rows are
upserted by rowid / primary key; local rows not present in the backup are
kept.
"""
from __future__ import annotations

import csv
import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional


@dataclass
class TransferReport:
    tables: int = 0
    rows: int = 0
    files: List[str] = field(default_factory=list)
    skipped: int = 0
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    cancelled: bool = False

    def summary(self) -> str:
        parts = [f"{self.tables} table(s)", f"{self.rows} row(s)"]
        if self.skipped:
            parts.append(f"{self.skipped} skipped")
        if self.errors:
            parts.append(f"{len(self.errors)} error(s)")
        if self.cancelled:
            parts.append("CANCELLED")
        return ", ".join(parts)


# ── Known column tables (everything else is a rowid+data doc table) ──

KNOWN_COLUMN_TABLES: dict = {
    "thai_memo": ["memo_key", "thai_text", "updated_at"],
    "thai_phrase": ["phrase", "field", "use_count", "updated_at"],
    "thai_name": ["original", "thai_text", "field", "updated_at"],
}

_THAI_ENSURES = ("thai_memo", "thai_phrase", "thai_name")

_TUI_DIR = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "tui")

_INTERNAL_TABLE_PREFIXES = ("sqlite_",)


def _is_internal(table: str) -> bool:
    low = str(table).lower()
    return any(low.startswith(p) for p in _INTERNAL_TABLE_PREFIXES)


def _ensure_thai_tables(db) -> None:
    """Create the Thai stores so they always appear in a backup (and can be
    restored into a fresh database)."""
    try:
        from tui import thai_memo, thai_phrase, thai_name
        thai_memo._ensure_table(db)
        thai_phrase._ensure_table(db)
        thai_name._ensure_table(db)
    except Exception:
        pass


def known_tables(db) -> List[str]:
    """Tables present in the database (plus the Thai stores)."""
    tables = set()
    try:
        tables.update(str(t) for t in (db.get_table_names() or []))
    except Exception:
        pass
    tables.update(_THAI_ENSURES)
    return sorted(t for t in tables if t and not _is_internal(t))


def _side_files() -> List[Path]:
    """Existing Thai side-file mirrors (thai_*_side.json in tui/)."""
    try:
        return sorted(Path(_TUI_DIR).glob("thai_*_side.json"))
    except Exception:
        return []


def _encode(value) -> str:
    if value is None:
        return ""
    return json.dumps(value, ensure_ascii=False)


def _decode(text: str):
    if text == "":
        return ""
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return text


def _emit(progress, **event) -> None:
    """Send one progress event to the UI. A callback failure never aborts
    the transfer itself."""
    if progress is None:
        return
    try:
        progress(event)
    except Exception:
        pass


def _aborted(cancel_event) -> bool:
    """True when the caller asked to cancel (threading.Event or None)."""
    return cancel_event is not None and cancel_event.is_set()


# ── Export ────────────────────────────────────────────────────────────────

def export_tables(db, folder: str, progress=None, cancel_event=None) -> TransferReport:
    """Write one ``<table>.csv`` per table into ``folder`` plus the Thai
    side-file mirrors, and a ``_manifest.json`` describing the backup."""
    root = Path(folder).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    report = TransferReport()
    manifest: dict = {"tables": {}, "side_files": []}
    tables = known_tables(db)
    _emit(progress, phase="start", mode="export", tables=len(tables))
    for table in tables:
        if _aborted(cancel_event):
            report.cancelled = True
            _emit(progress, phase="cancelled", tables_done=report.tables)
            break
        _emit(progress, phase="table_start", table=table)
        rows, columns, mode = _read_table(db, table)
        if rows is None:
            report.warnings.append(f"{table}: unreadable; skipped")
            _emit(progress, phase="warning", table=table,
                  message="unreadable; skipped")
            continue
        manifest["tables"][table] = {"mode": mode, "columns": columns}
        path = root / f"{table}.csv"
        try:
            with path.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=columns,
                                        extrasaction="ignore")
                writer.writeheader()
                written = 0
                for row in rows:
                    writer.writerow({
                        name: _encode(row.get(name))
                        for name in columns
                    })
                    written += 1
                    if written % 200 == 0:
                        _emit(progress, phase="rows", table=table,
                              rows=written)
        except Exception as exc:
            report.errors.append(f"{table}: {exc}")
            _emit(progress, phase="error", table=table, message=str(exc))
            continue
        report.tables += 1
        report.rows += len(rows)
        report.files.append(path.name)
        _emit(progress, phase="table_done", table=table,
              file=path.name, rows=len(rows))
    # Thai side-file mirrors (popup-dialog fallback store)
    side_dir = root / "_side_files"
    for side in _side_files():
        try:
            side_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(str(side), str(side_dir / side.name))
            manifest["side_files"].append(side.name)
            report.files.append(f"_side_files/{side.name}")
        except Exception as exc:
            report.warnings.append(f"{side.name}: {exc}")
            _emit(progress, phase="warning", table=side.name, message=str(exc))
    try:
        (root / "_manifest.json").write_text(
            json.dumps({"format": "dbnocode-csv-v1",
                        "tables": manifest["tables"],
                        "side_files": manifest["side_files"]},
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as exc:
        report.warnings.append(f"manifest: {exc}")
        _emit(progress, phase="warning", table="manifest", message=str(exc))
    _emit(progress, phase="done", report=report)
    return report


def _read_table(db, table: str):
    """Read one table. Returns (rows, columns, mode) or (None, None, None).

    Doc tables (rowid + data) are tried first; real column tables fall back
    to SELECT * with columns derived from the first row or the known DDL.
    """
    try:
        rows = db.query(f'SELECT rowid AS rowid, data FROM "{table}"')
        return [dict(r) for r in rows], ["rowid", "data"], "doc"
    except Exception:
        pass
    try:
        rows = [dict(r) for r in db.query(f'SELECT * FROM "{table}"')]
    except Exception as exc:
        return None, None, None
    if rows:
        columns = list(rows[0].keys())
        for row in rows:
            for name in row.keys():
                if name not in columns:
                    columns.append(name)
        return rows, columns, "columns"
    # Empty table: adapters only return row dicts, so fall back to the
    # known DDL columns when we have them.
    known = KNOWN_COLUMN_TABLES.get(table.lower())
    if known:
        return [], list(known), "columns"
    return [], ["rowid"], "unknown"


# ── Import ────────────────────────────────────────────────────────────────

def import_tables(db, folder: str, progress=None, cancel_event=None) -> TransferReport:
    """Import every CSV in ``folder``, upserting by rowid (doc tables) or by
    the first column (column tables).  Local rows not present in the backup
    are kept."""
    root = Path(folder).expanduser()
    if not root.is_dir():
        raise FileNotFoundError(f"Folder not found: {root}")
    paths = sorted(root.glob("*.csv"))
    if not paths:
        raise FileNotFoundError(f"No .csv files in {root}")
    report = TransferReport()
    _ensure_thai_tables(db)
    _emit(progress, phase="start", mode="import", files=len(paths))
    for path in paths:
        if _aborted(cancel_event):
            report.cancelled = True
            _emit(progress, phase="cancelled", tables_done=report.tables)
            break
        table = path.stem
        _emit(progress, phase="table_start", table=table, file=path.name)
        try:
            with path.open("r", encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle)
                headers = [str(name or "") for name in (reader.fieldnames or [])]
                raw_rows = list(reader)
        except Exception as exc:
            report.errors.append(f"{table}: {exc}")
            _emit(progress, phase="error", table=table, message=str(exc))
            continue
        if not headers:
            report.warnings.append(f"{table}: no header row")
            _emit(progress, phase="warning", table=table,
                  message="no header row")
            continue
        if "data" in headers:
            done, skipped, warn = _import_doc_table(
                db, table, headers, raw_rows, progress=progress)
        else:
            done, skipped, warn = _import_column_table(
                db, table, headers, raw_rows, progress=progress)
        report.rows += done
        report.skipped += skipped
        report.warnings.extend(f"{table}: {w}" for w in warn)
        if done or not skipped:
            report.tables += 1
            report.files.append(path.name)
        _emit(progress, phase="table_done", table=table,
              rows=done, skipped=skipped, warnings=warn)
    _import_side_files(root, report)
    _emit(progress, phase="done", report=report)
    return report


def _canon_doc(text):
    """Canonical form of a doc payload, for unchanged-row detection."""
    if text is None:
        return None
    try:
        return json.dumps(json.loads(text), sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(text)


def _import_doc_table(db, table: str, headers: List[str],
                      raw_rows: list, progress=None) -> tuple:
    """Upsert rowid+data rows. Empty target tables are restored with their
    original rowids so ``_parent_rowid`` links and ``<table>:<rowid>:<field>``
    memo keys keep working."""
    done = 0
    skipped = 0
    warns: List[str] = []
    try:
        db.execute(f'CREATE TABLE IF NOT EXISTS "{table}" (data TEXT)')
    except Exception:
        pass  # exists (Firebird reports "already exists" as an error too)
    existing_canon = {}
    try:
        existing = db.query(f'SELECT rowid AS rowid, data FROM "{table}"')
        empty = not existing
        for row in existing:
            try:
                existing_canon[int(row["rowid"])] = _canon_doc(row.get("data"))
            except (TypeError, ValueError, KeyError):
                continue
    except Exception:
        existing = []
        empty = True

    # Restore ids in ascending order: backends that allocate ids themselves
    # (PyroDB) can only reproduce an id by filling the gap up to it, which
    # requires monotonically increasing targets.
    prepared = []
    for raw in raw_rows:
        rid = str(raw.get("rowid") or "").strip()
        data = raw.get("data")
        if not rid or data is None:
            skipped += 1
            continue
        try:
            rid_i = int(float(rid))
        except (TypeError, ValueError):
            skipped += 1
            continue
        doc = _decode(data) if "data" in headers else None
        payload = doc if isinstance(doc, str) else json.dumps(
            doc, ensure_ascii=False)
        prepared.append((rid_i, rid, payload))
    prepared.sort(key=lambda item: item[0])

    # Batch commits: over a network link a per-row commit costs ~2.5x more
    # than a transaction covering 500 rows (measured on Firebird).
    begin = getattr(db, "begin", None)
    commit = getattr(db, "commit", None)
    rollback = getattr(db, "rollback", None)
    can_batch = bool(begin and commit)
    began = False

    def _commit_batch():
        nonlocal began
        if began and commit:
            commit()
        began = False

    total = len(prepared)
    for index, (rid_i, rid, payload) in enumerate(prepared, 1):
        if not empty and existing_canon.get(rid_i) == _canon_doc(payload):
            done += 1   # identical row — nothing to write
        else:
            try:
                if can_batch and not began:
                    begin()
                    began = True
                if empty:
                    db.execute(
                        f'INSERT INTO "{table}" (rowid, data) VALUES (?, ?)',
                        (rid_i, payload))
                else:
                    updated = db.execute(
                        f'UPDATE "{table}" SET data = ? WHERE rowid = ?',
                        (payload, rid_i))
                    if not updated or (updated[0] or 0) == 0:
                        db.execute(
                            f'INSERT INTO "{table}" (rowid, data) VALUES (?, ?)',
                            (rid_i, payload))
                done += 1
            except Exception as exc:
                skipped += 1
                warns.append(f"rowid {rid}: {exc}")
                if began and rollback:
                    try:
                        rollback()
                    except Exception:
                        pass
                    began = False
        if began and index % 500 == 0:
            _commit_batch()
        if index % 25 == 0:
            _emit(progress, phase="rows", table=table, rows=index)
    _commit_batch()
    if done:
        _bump_rowid_generator(db, table)
    return done, skipped, warns


def _bump_rowid_generator(db, table: str) -> None:
    """After restoring explicit rowids, push the id generators past the
    highest restored id so future inserts don't collide.

    Firebird doc tables get an IDENTITY ``rowid`` column *and* a
    ``gen_<table>_id`` sequence/trigger; a restore inserts explicit ids, which
    advances neither, so the very next app insert tried rowid 1 and failed
    with "violation of PRIMARY or UNIQUE KEY constraint ... (rowid = 1)".
    """
    name = type(db).__name__.lower()
    if "firebird" not in name:
        return
    mx = 0
    try:
        rows = db.query(f'SELECT MAX(rowid) AS mx FROM "{table}"')
        mx = int((rows[0].get("mx") if rows else 0) or 0)
    except Exception:
        return
    if mx <= 0:
        return
    try:
        db.execute(f'ALTER SEQUENCE "gen_{table}_id" RESTART WITH {mx + 1}')
    except Exception:
        pass
    try:
        db.execute(f'ALTER TABLE "{table}" ALTER COLUMN "rowid" '
                   f'RESTART WITH {mx + 1}')
    except Exception:
        pass  # not an IDENTITY column (older tables use the trigger only)


def _import_column_table(db, table: str, headers: List[str],
                         raw_rows: list, progress=None) -> tuple:
    """Upsert real-column rows (Thai stores) keyed by the first column."""
    done = 0
    skipped = 0
    warns: List[str] = []
    cols = [h for h in headers if h]
    if not cols:
        return 0, len(raw_rows), ["no usable columns"]
    key = cols[0]
    set_sql = ", ".join(f'"{c}" = ?' for c in cols[1:])
    insert_cols = ", ".join(f'"{c}"' for c in cols)
    insert_ph = ", ".join("?" * len(cols))
    for raw in raw_rows:
        values = []
        for c in cols:
            cell = raw.get(c)
            values.append(_decode(cell) if cell not in (None, "") else None)
        keyval = values[0]
        if keyval in (None, ""):
            skipped += 1
            continue
        params = tuple(values)
        try:
            if set_sql:
                updated = db.execute(
                    f'UPDATE "{table}" SET {set_sql} WHERE "{key}" = ?',
                    params[1:] + (keyval,))
            else:
                updated = None
            if not updated or (updated[0] or 0) == 0:
                db.execute(
                    f'INSERT INTO "{table}" ({insert_cols}) '
                    f'VALUES ({insert_ph})', params)
            done += 1
            if done % 100 == 0:
                _emit(progress, phase="rows", table=table, rows=done)
        except Exception as exc:
            skipped += 1
            warns.append(f"{key}={keyval!r}: {exc}")
    return done, skipped, warns


def _import_side_files(root: Path, report: TransferReport) -> None:
    """Merge backed-up Thai side-file mirrors into the local tui/ files.

    Local entries win (they may be newer); backup entries fill gaps, so a
    restore never erases Thai text typed locally since the backup."""
    side_dir = root / "_side_files"
    if not side_dir.is_dir():
        return
    for src in sorted(side_dir.glob("thai_*_side.json")):
        dst = Path(_TUI_DIR) / src.name
        backup_data = _load_json(src)
        if not isinstance(backup_data, dict):
            continue
        local = _load_json(dst)
        if not isinstance(local, dict):
            local = {}
        added = 0
        for key, value in backup_data.items():
            if key not in local or local[key] in (None, ""):
                local[key] = value
                added += 1
        try:
            with dst.open("w", encoding="utf-8") as f:
                json.dump(local, f, ensure_ascii=False, indent=0)
            report.files.append(f"_side_files/{src.name}")
            if added:
                report.warnings.append(
                    f"{src.name}: merged {added} entr(y/ies) from backup")
        except Exception as exc:
            report.warnings.append(f"{src.name}: {exc}")


def _load_json(path: Path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None
