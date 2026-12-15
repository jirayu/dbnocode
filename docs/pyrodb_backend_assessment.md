# PyroDB as a dbnocode backend — feasibility assessment

Status: **phases 1–3 implemented (2026-11-29).** Explicit-rowid restore is
solved adapter-side (no server change), so backup/restore preserves `rowid`,
`_parent_rowid` links and `<table>:<rowid>:<field>` keys. Date: 2026-11-29.

## Verdict

**Feasible.** dbnocode's data layer is a narrow, regular SQL surface over
JSON-document tables (`rowid`, `data TEXT`) plus three small column tables
(`thai_name`, `thai_memo`, `thai_phrase`). PyroDB-Go exposes exactly the
operations that surface needs (create collection, insert, get by id, list,
patch, delete, bulk delete). A drop-in adapter was prototyped and drove both a
21-check CRUD/semantics suite and the **real** `dsl_lib/backup_transfer.py`
readers/importers to green.

Both original blockers are **resolved**:

1. **Restoring explicit rowids** — backup import does
   `INSERT INTO t (rowid, data) VALUES (?, ?)`; PyroDB allocates its own id, so
   the adapter reproduces the requested id by burning the id gap with throwaway
   records (phase 3 below). `_parent_rowid` links and
   `<table>:<rowid>:<field>` keys survive a restore unchanged.
2. **Atomic multi-table transactions** — PyroDB is one SQLite file per
   database, so a database-wide transaction session makes a multi-table
   posting atomic, with read-your-writes inside the session.

Everything else — including Thai/Unicode table names, column tables,
`json_extract` filters, `DELETE ... IN`, `MAX(rowid)`, `SELECT *`, `DROP
TABLE` — maps cleanly (see evidence below).

## Phase 1 — implemented 2026-11-29

- `dsl_lib/adapters.py`: `PyroDBAdapter` (+ `PyroDBError`,
  `PyroDBUnsupportedSQL`) maps the SQL surface above onto PyroDB REST calls:
  doc tables as `{"doc": "<json text>"}` records, column tables as flat
  records, table-name aliasing in the `_pyro_tables` collection, paging,
  keep-alive HTTP.
- `dsl_lib` wiring: `validator.ALLOWED_ADAPTERS` accepts `pyrodb`;
  `runner._init_database()` builds the adapter from
  `DATASOURCE ... ADAPTER "pyrodb"` (`PYRODB_URL` / `PYRODB_DB`) or a company
  profile (`adapter: pyrodb`, `db_url`, `db_name`).
- `tests/test_pyrodb_adapter.py`: 18 tests against a live PyroDB — doc CRUD and
  replacement updates, Thai round-trip, paging/MAX, column tables, non-ASCII
  table aliasing, JSON filtering, loud failures, and the real
  `backup_transfer` readers/column importer.
- Live check: `scripts/main.dsl` started against PyroDB and created 37 tables
  with no `errors.log` entries; `--validate-only` accepts the new adapter.
- Remaining limit from this phase: explicit-rowid backup restore was rejected
  with a warning — **closed in phase 3** (below); no auth/TLS in PyroDB.

## Phase 2 — transactions, implemented 2026-11-29

- **PyroDB-Go:** database-wide transaction sessions.
  `POST /api/databases/{db}/tx` starts one `*sql.Tx`; any request carrying
  `X-Pyro-Tx: <id>` runs on it; `POST .../tx/{id}/commit|rollback` finishes it.
  Reads see uncommitted writes, other clients see the last commit, sessions
  expire after 2 min idle, and unknown ids are `404`. Collection DDL /
  maintenance / database drop are rejected inside a session (registry state
  cannot be rolled back). Implementation: `internal/api/tx.go`, a
  `queryer`/`*sql.Tx` view in `internal/store/store.go`, and 7 Go tests.
- **PyroDB pragma fix:** `journal_mode=WAL` used to be applied on every new
  connection; while a transaction was open, opening another connection blocked
  (`SQLITE_BUSY`). WAL and `auto_vacuum` are now set once when the database is
  opened, so reads from other clients work during a write transaction.
- **Adapter:** `begin()`/`commit()`/`rollback()` map to the session endpoints
  and every request carries the header; `disconnect()` rolls back an open
  session. Script postings and F10 header+detail saves are atomic again.
- **Switch Company:** PyroDB is a connection type in Add/Edit Company
  (host/port/database, `http://` URL; `ws://` accepted as an alias). **P** adds
  a PyroDB company, **T** tests the selected one, **F9** in the dialog creates
  the database if needed and verifies it before saving. Existing ws:// Hrana
  companies are unchanged (adapter type still selects `RemoteSQLAdapter`).
- Verified by `tests/test_pyrodb_adapter.py` (cross-table commit/rollback,
  read-your-writes, update/delete rollback, disconnect rollback, and a real
  DSL `FETCH`/`UPDATE`/`INSERT` script touching two tables) and the Go
  transaction tests (`internal/api/api_tx_test.go`).

## Phase 3 — explicit-rowid restore, implemented 2026-11-29

PyroDB always allocates record ids, and its POST body ignores an `id` field
(verified: posting `{"id": 42}` still creates id 1). Rather than change the
server, the adapter reproduces an exact id client-side, using the fact that ids
are allocated sequentially:

1. `INSERT INTO t (rowid, data) VALUES (?, ?)` is routed to
   `PyroDBAdapter._insert_with_rowid()` instead of being rejected.
2. If the record already exists, its document is PATCHed (re-import replaces,
   never duplicates).
3. Otherwise the gap between the current maximum id and the target is filled
   with throwaway records (`POST {"doc": ""}`), the real record is created, the
   fillers are deleted, and the allocated id is verified to equal the target.
   A mismatch (concurrent writer) deletes the misplaced row and raises rather
   than leaving `_parent_rowid` pointing at the wrong record.
4. `backup_transfer._import_doc_table()` now imports rows in ascending rowid
   order, which keeps gap burning monotonic and cheap (a contiguous restore
   burns nothing).

Limits: an id that is *below* the current maximum but missing (a hole in an
already-populated table) cannot be created — the adapter raises a clear error
and the row is reported as skipped; restoring into an empty database is exact.
Gaps larger than `_PYRO_MAX_ID_GAP` (20 000) are refused instead of hammering
the server.

Verified against a live PyroDB: restoring the real `csv_backup` of a company
(47 tables, 11 doc rows) into a fresh database gives `item` ids 1–7 with
byte-identical documents, plus id-hole (`1,2,5,9`) and partially-filled-table
cases; re-import is idempotent. Covered by
`tests/test_pyrodb_adapter.py::test_explicit_rowid_insert_and_gaps` and
`...::test_backup_restore_preserves_rowids_and_parent_links`.

## What dbnocode expects from an adapter

`dsl_lib/adapters.py` is the only seam. Consumers call:

```
connect() / disconnect()
query(sql, params)        -> List[dict]
execute(sql, params)      -> (rowcount, lastrowid)
begin() / commit() / rollback()
get_table_names() / discover_fields(table)
optional: execute_many(stmts), query_many(queries), name/db_path
```

`FirebirdDocStoreAdapter` already proves a **non-SQL backend** is an accepted
pattern: it maps the same SQL-ish calls onto `docstore.DocStore` (NC_DOC).
A `PyroDBAdapter` can do the same with fewer compromises.

### The complete SQL surface actually used at runtime

Derived from `runner.py`, `script_engine.py`, `layout.py`, `report_engine.py`,
`report_designer.py`, `tui/*.py`, `backup_transfer.py`, `excel_importer.py`:

```
CREATE TABLE [IF NOT EXISTS] "t" (data TEXT)             -- doc table
CREATE TABLE [IF NOT EXISTS] "t" (col TYPE, ...)         -- column table
DROP TABLE [IF EXISTS] "t"

SELECT rowid, data FROM "t" [WHERE rowid = ?]
SELECT rowid AS rowid, data FROM "t"
SELECT data FROM "t" [WHERE rowid = ?] [LIMIT ?]
SELECT rowid AS rowid FROM "t"
SELECT rowid FROM "t" WHERE json_extract(data, '$.name') = ?
SELECT * FROM "t"
SELECT MAX(rowid) AS mx FROM "t"
SELECT col1, col2 FROM "t" [WHERE col = ?]
SELECT col FROM "t" WHERE 1=0

INSERT INTO "t" (data) VALUES (?)
INSERT INTO "t" (rowid, data) VALUES (?, ?)             -- backup restore
INSERT INTO "t" (col, ...) VALUES (?, ...)
UPDATE "t" SET data = ? WHERE rowid = ?
UPDATE "t" SET col = ?, ... WHERE key = ?
DELETE FROM "t"
DELETE FROM "t" WHERE rowid = ?
DELETE FROM "t" WHERE rowid IN (?, ...)
DELETE FROM "t" WHERE col = ?
DELETE FROM "t" WHERE json_extract(data, '$.name') = ?
```

No JOINs, no GROUP BY, no ORDER BY, no subqueries, no ALTER TABLE in the runtime
path. Filtering/aggregation/ordering is done in Python after fetching rows, so
the backend only needs single-row lookups and full-table scans.

## Mapping

| dbnocode concept | PyroDB concept |
|---|---|
| database file / company DB | PyroDB database (`/api/databases/{db}`) |
| table | collection |
| `rowid` | record `id` |
| doc table `data` column | record `{"doc": "<json text>"}` (string wrapper, see below) |
| column table row | record with those columns as top-level fields |
| `INSERT` | `POST .../records` (returns `id` → lastrowid) |
| `UPDATE ... SET data` | `PATCH .../records/{id}` with the new `doc` **string** |
| `DELETE ... WHERE rowid = ?` | `DELETE .../records/{id}` |
| `DELETE ... WHERE rowid IN (...)` | `POST .../delete_many` |
| `CREATE TABLE` | `POST .../collections` (idempotent) |
| `DROP TABLE` | `DELETE .../collections/{name}` |
| `SELECT rowid, data` | paged `GET .../records?limit=1000&offset=...` |
| `SELECT MAX(rowid)` | tracked last id (or `sort=id`, see gaps) |
| `json_extract(data, '$.x') = ?` | fetch + filter in the adapter (small `_reports` table) |

**Why the `{"doc": "<json string>"}` wrapper is important**

- `PATCH` deep-merges objects; a document stored as an **object** could never
  be replaced exactly (`UPDATE ... SET data = ?` must drop removed keys).
  Patching a scalar string replaces it wholesale — verified.
- `id`, `created`, `updated` are PyroDB metadata; keeping the document inside
  a string means user fields named `id`/`created`/`updated` never collide.
- It mirrors dbnocode's own `data TEXT` model, so `json.dumps` output round
  trips byte-exact (including `\uXXXX` escapes and Thai).

Column tables (`thai_*`) are stored flat because backup/CSV needs `SELECT *`
to return exactly those columns (no `rowid` column, no metadata).

## Evidence from the prototype

Throwaway adapter (`tmp_pyro_poc/pyro_adapter_proto.py`) against PyroDB-Go
1.x on `127.0.0.1:18090`, using `http.client` with keep-alive.

**CRUD / semantics — 21/21 checks**

- insert returns ascending ids; `lastrowid` usable
- `SELECT rowid, data` returns both rows; Thai JSON round-trips
- `SELECT ... WHERE rowid = ?` / `rowid IN`
- `UPDATE ... SET data` **replaces** the document (old field gone)
- `MAX(rowid)`, `DELETE ... WHERE rowid IN`, delete-all
- `SELECT rowid AS rowid` projection
- `json_extract(data,'$.name') = ?` filter and delete
- column table: `CREATE`, `SELECT ... WHERE 1=0`, column `SELECT`, update via
  key, `SELECT *`, delete
- non-ASCII table name (Thai) aliasing and round-trip
- `DROP TABLE`
- explicit-rowid insert correctly identified as the known gap

**Real dbnocode code — `dsl_lib/backup_transfer.py` loaded standalone — 8/8**

- doc-table reader detects `rowid,data` mode
- column-table reader's `SELECT rowid, data` probe fails like SQLite and falls
  back to `SELECT *`; column mode detected, no `rowid` in columns
- `known_tables()` sees the PyroDB collections
- `_import_column_table` upserts correctly (Thai value round-trips)
- `_import_doc_table` with explicit rowids fails as expected (gap confirmed)

**Performance (local loopback, keep-alive)**

```
300 inserts      0.07 s   (0.2 ms/row)
full 300-row fetch 0.00 s
```

Without keep-alive the same inserts took 4.78 s (16 ms/row). A persistent
HTTP connection is mandatory; `urllib` per request is not acceptable.

`GET .../records` is capped at `limit=1000`, so the adapter pages internally
(3 requests for 3,000 rows). That matches dbnocode's habit of loading whole
tables into Python.

## Gaps and how to close them

### 1. Atomic multi-table transactions — **resolved in phase 2**

`ScriptExecutor.run()` wraps a whole script in `begin()/commit()/rollback()`;
postings update `item`, `item_card`, `po_line`, etc. in one go.

Implemented as **transaction sessions**: `POST /api/databases/{db}/tx` holds a
real `*sql.Tx`; the `X-Pyro-Tx` header routes any request onto that
transaction; commit/rollback finish it. Because every collection is a table in
one SQLite file, the transaction spans all of them, reads inside the session
see uncommitted writes, and a rollback is exact. The adapter maps its
`begin/commit/rollback` 1:1 (see phase 2 above).

An adapter-side undo log was considered and rejected: it is crash-unsafe and
would have needed explicit rowids to restore deleted rows.

### 2. Explicit rowids on backup restore — **resolved in phase 3**

`_import_doc_table` restores with `INSERT INTO "t" (rowid, data) VALUES (?, ?)`
to preserve `_parent_rowid` links. PyroDB always allocates ids, so the adapter
burns the gap with throwaway records and verifies the allocated id — see
"Phase 3" above. A server-side `POST .../import` endpoint would be faster for
bulk restores, but is no longer required for fidelity.

Not supported (by design): creating an id *below* the current maximum when that
id is missing (a hole in an already-populated table). Restore into an empty
database is exact; otherwise the row is reported as skipped.

### 3. Minor gaps (adapter can handle without server changes)

| Gap | Handling |
|---|---|
| `SELECT MAX(rowid)` per DSL INSERT | Adapter remembers the id returned by its own INSERT; fall back to paged scan (or add `sort=id` to PyroDB: ~20 lines) |
| `DELETE FROM t` (all) | list ids, `delete_many` (or add truncate later) |
| Table names with spaces/Thai/CJK | alias `t_<sha1>` + `_pyro_tables` metadata collection (proven) |
| `SELECT *` on doc table | not used because the `rowid,data` probe succeeds first |
| `LIMIT ?` | pass through to PyroDB `limit` |

## Proposed integration shape

**In dbnocode**

1. `dsl_lib/adapters.py` — add `PyroDBAdapter` (stdlib only:
   `http.client`, `json`, `re`, `hashlib`), implementing the interface above.
2. `dsl_lib/validator.py` — allow `pyrodb` in `ALLOWED_ADAPTERS`.
3. `dsl_lib/runner.py` — `_init_database()` branch for
   `DATASOURCE "x" ADAPTER "pyrodb"` and company profiles with
   `"adapter": "pyrodb"`, `"db_url": "http://host:8080"`, `"db_name": "shop"`.
4. Connection UI (`server.py` / runner company editor) — add a `pyrodb`
   choice; or document manual `remote_connections.json` editing for v1.
5. Docs — README "Choose your database", `docs/dsl_tutorial.md`, REVIEW.md.

Nothing else in the engine should change: all call sites already go through
the adapter interface. `server.py` is not required — PyroDB *is* the server;
multiple TUI clients can point at the same base URL.

**In PyroDB-Go**

1. Transaction sessions (`POST /tx` + `X-Pyro-Tx`) — **done** (phase 2).
2. Explicit-id import endpoint — next.
3. Optional: `sort=id` / id-only projection, truncate, API key auth.

## Suggested phases

| Phase | Content | Outcome |
|---|---|---|
| 0 | This assessment + decisions | done |
| 1 | `PyroDBAdapter` core (doc/column tables, name map, keep-alive, CRUD, paging) + adapter unit tests against a live PyroDB | **done** — sample apps run read/write, `--validate-only` unaffected |
| 2 | PyroDB transaction sessions + adapter begin/commit/rollback | **done** — postings/scripts atomic |
| 3 | Explicit-id import + backup restore round-trip | **done** — adapter burns the id gap; `rowid`/`_parent_rowid` preserved |
| 4 | UI/config/docs, packaged-EXE rebuild, smoke on `scripts/main.dsl` | shippable |

Rough effort: phase 1 ≈ 1–2 days; phase 2 ≈ 1–2 days (Go + tests + adapter);
phase 3 ≈ 0.5 day; phase 4 ≈ 0.5–1 day. A usable read/write backend after
phase 1; production-safe postings after phase 2.

## Risks / caveats to accept

- **No auth/TLS in PyroDB.** Do not expose it beyond localhost without a
  reverse proxy or a new API-key middleware. dbnocode's `access_password` has
  no PyroDB equivalent.
- **Single writer.** SQLite serialises writes; multiple clients wait up to the
  5 s busy timeout. Fine for a small business LAN, not for high concurrency.
- **No server-side field indexes.** dbnocode already scans tables in Python, so
  this matches its cost model, but PyroDB paging adds HTTP round trips
  (~1 request per 1,000 rows).
- **Document stored as a JSON string** — no server-side querying of document
  fields; only `_reports` needs it, handled in the adapter.
- **Crash safety** equals SQLite's WAL: a committed transaction survives; an
  interrupted script or a dropped server connection rolls the open transaction
  back, so a failed posting leaves no partial writes. (Idle sessions are
  rolled back after 2 min.)
- **`updated`/`created` metadata** are ignored by the adapter and never leak
  into `data` or `SELECT *`.
- **Packaged EXE** (`dsl_tui_app.exe`) must be rebuilt with the new adapter.

## Recommendation

Phases 1–3 are done. Next: **(4)** rebuild the packaged EXE with the new
adapter and run a real posting plus a backup/restore round-trip on
`scripts/main.dsl` against each PyroDB company.

The SQL translation, the transaction layer, and rowid-faithful restore are
implemented; only packaging/rollout remains.
