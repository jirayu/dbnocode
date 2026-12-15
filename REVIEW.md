# REVIEW.md — `dbnocode`: DSL-driven Curses TUI framework

## 1. What this is
A "no-code" framework: users author `.dsl` scripts → `main.py` resolves `INCLUDE`s,
runs a text-level validator, parses to an `app` dict (compact `compact_parser.py`
is canonical; verbose `parser.py` is a secondary path), runs semantic validation,
then `ScriptRunner` renders a Python-`curses` TUI bound to SQLite/libSQL/Postgres/
Firebird. All screens are generated from the DSL — no application code required.

## 2. Architecture / pipeline (`main.py`)
1. `_load_dsl_with_includes` — recursive inline of `INCLUDE`, cycle detection, `//` comment strip.
2. `_is_compact(text)` — heuristic on the first `FORM` line.
3. `DSLValidator.validate` — block-balance + declared-ID + hotkey + undeclared-target checks.
4. `CompactDSLParser` / `DSLParser` → `app` dict.
5. `validate_app_definition` — dict-level semantic checks.
6. `ScriptRunner(app_def).run()` → `curses.wrapper(self._main_loop)`.

## 3. Fixed since the last review
These were previously listed as open defects and have since been resolved
(verified in the current tree):

- **Reset All Data ran for minutes and cleared nothing** — the wipe kept the
  whole reset in ONE transaction and zeroed `item` with a per-row
  read-modify-write (`SELECT rowid, data` for all 3,036 rows, then one UPDATE
  each). Any failing DELETE (missing table, lock, network) made the final
  `rollback()` throw away the item pass too, so a user who waited minutes (or
  closed the app) got "nothing changed". Now `_wipe_ops`:
  * skips tables that do not exist instead of failing the batch;
  * runs all DELETEs first and **commits them** before the slow field pass, so
    an interrupted reset still leaves the transaction tables empty;
  * zeroes fields in batches of `WIPE_BATCH` (250 rows) with a commit per
    batch, skipping rows already at the target values, and reports
    `rows done/total` in the progress window.
  Measured on a local Firebird scratch DB: 3,000 item rows zeroed in **22 s**
  (it used to hold one transaction over the same work and lose it on any
  error). Tests: `tests/test_reset_data.py` 5 pass (zeroes fields, clears
  tables, missing table skipped, progress counters, second run is a no-op,
  Firebird 3,000-row timing).
  Follow-up (user: "Shows wiping data with no status and just terminate"): the
  first version of the progress window used `row = {3: 0}` and then `row[0]`,
  so the very first repaint raised `KeyError: 0`, the exception escaped the
  curses loop and the app closed right after painting "Wiping data...".
  `_execute_wipe` is now defensive: a status list repainted from scratch, a
  `label -> "N/M rows"` counter line per table, `try/except` around the wipe
  (an error paints "Wipe FAILED: <reason>" and waits for a key instead of
  killing the TUI), and every `curses.error` is swallowed. Regression tests
  drive the method with a fake window: `test_execute_wipe_shows_progress_
  and_does_not_crash` and `test_execute_wipe_reports_error_instead_of_dying`
  (`tests/test_reset_data.py` 7 pass).
  Follow-up (user screenshot: Item Master always shows the old on_hand,
  "Reset all data didn't do anything"): the DB **was** zeroed (probe on
  SaengManee: 0 of 3,036 rows with on_hand/on_order != 0) but the listing is
  served from the **row cache**, validated by `COUNT(*)` + `MAX(rowid)` — a
  reset changes neither, so the cached pre-reset values kept being painted.
  `_wipe_ops` now pushes its result into the cache: `_wipe_update_table`
  returns the rewritten rows in lookup-cache format and `_refresh_lookup_cache`
  writes them back (`lookup_cache.save`), so the next listing shows zeros
  without re-reading 3,000 rows; cleared tables drop their cache entry. CSV
  **restore** had the same class of bug (import keeps count/max), so the import
  path now calls `_drop_lookup_cache_after_bulk_write()` ->
  `lookup_cache.clear(key)` (new) plus clearing `lookup_data`/`_lookup_lazy`.
  The stale `item-*.json` files on this machine were removed so the zeroed DB
  shows on the next launch. Tests: `tests/test_reset_data.py` **11 pass**
  (cache rewritten with zeros, clear removes only that company key, bulk-write
  hook clears memory) and `tests/test_backup_progress.py` 4 pass. Suite
  **152 passed / 57 skipped**.

- **Server EXE rebuilt (onedir, 2026-12-13)** — `dist\dbnocode-server-dir\`
  (exe 13.4 MB, folder 108 MB, PyInstaller 6.22.3). Build notes: `--add-data`
  must be absolute when `--specpath` is outside the repo; matplotlib MUST be
  excluded (`pyi_rth_mplconfig` calls `secure_mkdtemp()` at startup and dies
  with "No usable temporary directory" on this machine) along with pandas, and
  websockets/fdb/psycopg2 + `--collect-submodules=pymongo` are bundled so every
  adapter works. Verified: `list` shows all 12 companies; the EXE served a ws
  server on 8097 and passed the 6 transaction flows of
  `tests/test_transactions_backends.py -k remote`.

- **Test data for listings** — new `tools/seed_test_items.py` generates Item
  Master rows in the active company (`--count`, `--company`, `--delete`) with
  part numbers `TST-#####` so they never collide with real items and can be
  removed in one command. It builds the item doc through the same adapter the
  app uses (Firebird/PyroDB/Mongo/remote/SQLite), batches 500 inserts per
  transaction, and skips part numbers that already exist. Seeded 3,000 rows
  into the active company (Sanwa Food, PyroDB mongo) → 3,036 item rows, which
  also exercises listing paging (`Page 1/152` at 20 visible rows). The same
  3,000 rows were then seeded into the remote Firebird company
  (SaengManee Industries, `143.14.9.158`): item table 3,036 rows, next app
  insert rowid 3039 (> max 3038), so saving new items keeps working.

- **Listing paging (PgUp/PgDn) behaved like a cursor jump** — `Grid.page_down`
  moved `row` by a page but `ensure_visible()` then scrolled the viewport by a
  single line, so the screen barely moved. Paging now scrolls the viewport a
  full page while the cursor keeps its screen line (Textual/nocoder
  behaviour), clamps on the last page (extra PgDn sends the cursor to the last
  row), and PgUp is symmetric. The listing info line shows `Page 3/5` and
  `[PgUp/PgDn: Page  Home/End: First/Last]` whenever the list has more than one
  page.

- **"Save FAILED: header record could not be written" on Firebird after a
  restore** — the log showed `-803 violation of PRIMARY or UNIQUE KEY
  constraint "INTEG_15" on table "item" ... ("rowid" = 1)`: the CSV restore
  inserts explicit rowids (1..35), which does **not** advance the Firebird
  IDENTITY generator, so the next Item Master save tried rowid 1 again.
  `_bump_rowid_generator` now also runs
  `ALTER TABLE "<t>" ALTER COLUMN "rowid" RESTART WITH max+1` (plus the
  `gen_<t>_id` sequence) after an import, and the Save-FAILED popup now
  prints the underlying database error instead of only the generic sentence
  (`_save_form_data` / `_update_form_data` record `_last_save_error`).
  The existing SaengManee database was repaired in place: 5 populated
  identity tables restarted, verified with an app-path insert (rowid 37).

- **Restore into Firebird looked frozen mid-table** — it was slow, not hung:
  `_import_doc_table` committed **per row** and rewrote every row, so a
  3,200-row Shopee table over the WAN cost ~72 ms/row (measured on
  SaengManee: 1,400 rows ≈ 65 s — exactly the screenshot's 01:34) while the
  progress line only moved every 100 rows. Fixes:
  * rows are written in batches (one transaction per 500, commit/rollback
    aware) — 2.5× faster than per-row commits;
  * rows whose stored JSON already equals the backup payload are **skipped
    entirely**, so a same-company restore is near-instant (400 identical rows:
    0.23 s) and only changed rows are written;
  * the `existing` fetch now reads `rowid, data` once per table for that
    comparison;
  * progress events every 25 rows (was 100) so the counter/elapsed time moves
    visibly.
  Measured on a local Firebird: 400 inserts 2.7 s → batched restore into an
  empty table 0.40 s; all-identical restore 0.23 s.

- **Backup/Restore looked hung** — `_open_backup_transfer` ran
  `export_tables`/`import_tables` with no progress callback, so the TUI sat on
  the menu for the whole transfer. It now paints a live window
  (`Backup to CSV` / `Restore from CSV`) with *Table i/N*, rows processed,
  skipped/warning counts, elapsed time and a percentage bar, updated on every
  table and every 200 exported / 100 imported rows; **ESC** (or q) sets the
  cancel event, the transfer stops after the current table and the summary
  says "Cancelled early — tables/files already written were kept."
  `backup_transfer` gained row-level `phase="rows"` events for that.

- **Add/Edit Company had no API Key field for PyroDB** — field 6 was hidden
  for `pyrodb`/`pyrodb_mongo`, so a key-protected PyroDB server could never be
  configured from the TUI. Field 6 is now **API Key** for those types (masked,
  prefilled, swapped with the Password when the type cycles), F9 tests with
  the key, and the default ports are 8087 (HTTP) / 27017 (Mongo). The profile
  builders accept `api_key` and only write it when non-empty.
  Guarded by `tests/test_company_dialog.py` (5 tests). Related: the local
  PyroDB server now enforces `PYRODB_API_KEY=good99a` — profiles without the
  key (Nitto Seiko) get HTTP 401 until edited in this dialog; SaengThai
  (remote host) does not require one.

- **`pyrodb_mongo` connect failed with "dictionary update sequence element #0
  has length 1; 2 is required"** — the adapter injects `pyrodb:<api_key>@host`
  into the MongoDB URI, so pymongo defaulted to SCRAM-SHA-1; PyroDB implements
  **SASL PLAIN only**, so its reply broke pymongo's SCRAM parser. The adapter
  now appends `authMechanism=PLAIN` whenever credentials are present (query
  strings preserved), leaves anonymous URIs untouched when no api_key is set,
  and wraps a failed ping in a clear message naming `PYRODB_MONGO_ADDR` /
  `PYRODB_API_KEY`. Guarded by `tests/test_pyrodb_mongo_auth.py` (URI shape +
  a live connect when the wire port is up). Note: a fresh database gets its
  37 tables created on first switch (`_ensure_tables`).

- **Newly added PyroDB company never appeared in the manager** — the GUI list
  showed only `get_remote_companies()` (ws:// proxies), so a company added with
  the PyroDB adapter was saved to `remote_connections.json` but invisible (and
  un-editable/un-deletable). The list now shows **every** company with a
  status: `DIRECT` for `pyrodb`/`pyrodb_mongo` (endpoint in the Database
  column, port `-`), `LOCAL` for backends without a WS endpoint, and
  ONLINE/OFFLINE/RUNNING for proxies. Selection is by row index (the old
  `int(values[2])` crashed on `-`), Start/Stop/double-click refuse non-proxy
  rows with a status message, and the probe runs in parallel threads so the
  first paint is not blocked by unreachable hosts. Worker threads publish
  results instead of calling `root.after` (that raised "main thread is not in
  main loop" when the first probe finished before `mainloop()` started).
  Verified with `probe_manager_list.py` (11 rows, PyroDB + the new Sanwa
  company DIRECT) and the rebuilt onedir EXE (`list` shows Sanwa/DIREct).

- **Server EXE flashes and closes** — onefile builds unpack ~140 MB into
  `%TEMP%` on every start. The machine TEMP here is `C:\WINDOWS\TEMP`, whose
  ACL lets `BUILTIN\Users` create files but **not directories**, so a normally
  launched EXE dies with `[PYI-…:ERROR] Could not create temporary directory!`
  (a window/console flashes for a moment). Ship the **onedir** build instead
  (`dist\dbnocode-server-dir\dbnocode-server-dir.exe` + `_internal\`) — no
  extraction, starts instantly. `find_companies_file()` also searches cwd →
  exe folder → `dist`/project root → `~/.dbnocode-data`, so a double-clicked
  EXE still reads the real `remote_connections.json`.
  GUI mode now **frees its console** (`FreeConsole` + stdio to `devnull`)
  before building the Tk window, so double-clicking no longer leaves a black
  console behind the manager; `list`/`start` keep their console for output.

- **Server GUI + PyroDB**: two defects introduced with the PyroDB company
  support. (1) "Add New Company" showed only *Company Name* and *Server
  Adapter* — `refresh_fields()` packed the adapter frames with
  `before=active_check` while `active_check` was still unmanaged, so the first
  call raised `TclError` and the dialog stopped building. Fields are now
  forgotten and re-packed in order each time. (2) PyroDB companies were
  offered to the WebSocket proxy, which fell through to SQLite (creating a
  stray `~/.dbnocode-data/<company>.db`) and then tried to bind the port
  PyroDB already owns. PyroDB is a server: `get_remote_companies()` excludes
  `pyrodb`/`pyrodb_mongo`, `start_server()` refuses them with an explanation,
  `_connect_backend()` raises instead of opening SQLite, and the status table
  shows `DIRECT` with the real `http://host:8087/db` endpoint. The dialog's
  save path also no longer demands the hidden WebSocket port for PyroDB.
  Guarded by `tests/test_server_pyrodb.py` and `tests/test_server_dialog.py`.
  The server EXE build now passes `%EXCLUDES%` too (the 2026-12-10 build was
  379 MB without it — a onefile that size is slow/fragile to extract).

- **Confirmation dialog drew multi-line text outside the box** — `_confirm_action`
  sized the box from `len(message)` (the whole string, newline included) and
  passed the raw message to one `addstr`, so every line after the first was
  drawn at column 0 over the border. It now splits the message, sizes the box
  from the longest line, draws one padded row per line inside the border and
  centres ` Y = Yes      N / ESC = No ` on the row above the bottom border,
  clamps to the terminal, and loops until Y / N / ESC (other keys ignored).
  Guarded by `tests/test_confirm_dialog.py` (4 tests incl. a 40-column
  terminal).

- **F3 (New) could wipe a form that was being typed** — F3 sits next to F4
  (lookup), and in the form screen it returned `__new__`, discarding the header
  silently. `LayoutRenderer` now keeps a value snapshot (`_initial_values`)
  and exposes `_has_unsaved_changes()`; F3 in a form with unsaved input is
  refused with *"F3 New is disabled while editing — F10 saves, ESC cancels"*,
  and a dirty ESC now asks *"Discard unsaved changes?"* before closing. A
  clean form still starts a new record. Numeric formatting differences
  (`1500` vs `1500.0`) do not count as changes. Guarded by
  `tests/test_f3_guard.py`.

- **Listing grids: view toggle + local search** — `Warehouse Storage` already
  declared two LISTVIEWs (`View All`, `View with Balance` → `balance > 0`),
  but nothing advertised F2 and there was no free-text search over the loaded
  rows. The second view is now labelled **`View pending Balance`**, and the
  listing screen paints its own selector line just above the footer —
  `Views: [View All]  View pending Balance   Rows: 3   (F2: switch view   /:
  search)` — so both options are visible without opening anything. The footer
  shows **F2 View** (only when the grid declares LISTVIEWs) and **/ Search**;
  pressing `/` (or Ctrl+F) opens a small search box that filters the
  already-loaded rows across every visible column (case-insensitive, numbers
  included), Enter applies, empty clears, ESC cancels. The search composes
  with per-column F7 filters; nothing is re-queried — `Grid.set_search()`
  rebuilds the view indices locally (`_matches_search`). Guarded by
  `tests/test_list_search.py` (including a real `balance > 0` filter check on
  SQLite) and driven end-to-end through `_run_grid_loop`.

- **Vendor lookup intermittently empty on the PO screen** — the lookup cache
  is built once at startup; a *failed* table read (PyroDB/Mongo bridge hiccup,
  remote server busy) replaced that table with `[]`, so F4 said "No records
  found" for the rest of the session. `_load_lookups` now records failed
  tables, `_reload_lookups` keeps the previous rows for them (a genuinely
  empty table still empties), the renderer drops its 5 s reload throttle after
  an empty result so the next F4 retries immediately, and an empty lookup
  reports "No '<name>' rows found in the database" in the footer.
  Guarded by `tests/test_lookup_reload.py`. Note for users: a packaged
  `dsl_tui_app.exe` built before this change has neither the refresh nor the
  cache protection — run `python main.py` (or rebuild) to get it.

- **PO/GRN lines priced in the base unit instead of the receiving pack** — the
  line price picked ``pack_cost`` only when the line UOM matched the item's
  ``pack_uom``. Item 201227 has ``uom=EA, pack_uom=EA, pack_qty=3000,
  recv_uom=BOX, unit_cost=0.275, pack_cost=825``, so a PO line in BOX was
  priced 0.275/BOX (250 × 0.275 = 68.75 instead of 250 × 825 = 206,250).
  ``_detail_uom_profile`` now also returns the *transaction* pack field
  (``recv_uom`` for PO/GRN, ``issue_uom`` for SO/DO/issue documents) and
  ``_line_pack_uom`` resolves the UOM that ``pack_qty`` refers to — matching
  pystock's ``_item_po_lookup``/``_item_so_lookup`` (``recv_uom``→``uom``,
  ``pack_cost``→``unit_cost``; ``issue_uom``→``uom``, ``pack_price``→
  ``unit_price``). A transaction UOM equal to the base UOM still means "in
  base units", so base cost is kept. The same inconsistency broke quantity
  conversion (250 BOX received as 250 EA): ``ScriptExecutor._effective_pack_uom``
  now treats the transaction UOM as the pack when ``pack_uom`` merely repeats
  the base unit, used by ``_line_base_qty``/``_line_pack_count``,
  ``STOCK RECEIVE``, picking allocation and the picking CBM step. Guarded by
  ``tests/test_line_uom_price.py`` (7 tests). Note: PO/GRN lines already saved
  keep their old price until re-picked (F4) or UOM-toggled (Ctrl+U twice).

- **Warehouse Storage `Picked` never changed** — `PICKING_CONFIRM` updated
  `picked`/`balance` but (a) recomputed balance as `on_hand - picked` instead of
  decrementing the stored balance, so an over-pick could go negative, (b) never
  refreshed `available` (`on_hand - picked - allocated`), and (c) silently
  skipped any pick line that matched no storage row — the popup still said
  "Picking confirmed. 0 storage rows updated." and `Picked` stayed blank, which
  is exactly what the list showed. Confirmation is now all-or-nothing: every
  line is resolved to a storage row first (`storage_rowid`, verified against the
  part number so a rowid recycled by a backup restore can't pick the wrong
  part, else part+lot+location FIFO), then `picked += qty`,
  `balance -= qty` (capped at the balance) and
  `available = on_hand - picked - allocated` are written together. Unmatched
  lines raise `ScriptError` naming the part/lot/location and telling the user to
  regenerate the picking list. Note the grid still renders numeric zero as a
  blank cell, so an all-blank `Picked` column means zero picks, not missing
  data. Guarded by `tests/test_picking_confirm.py` (4 tests, SQLite).

- **Web Order entry listed every item instead of the customer's stock** — the
  ENTRY grid was `PREFILL item filter:on_hand>0`, enriched with a
  warehouse-wide balance and no customer condition, so a Web Order for ESTECH
  showed SEAGTH's (and everyone's) parts. `_run_entry_mode` now scopes the rows
  to `warehouse_storage.customer == cust_code` (plus the header warehouse),
  drops parts the customer has no stock for, and reports "No inventory found
  for customer X" instead of silently listing everything. Rows are expressed in
  the item's **ISSUE UOM** (e.g. 1,500 EA → 0.5 BOX) with `pack_uom`,
  `pack_qty` and `avail_pack` (availability converted to packs) visible, and the
  unit price switches to `pack_price` when the issue unit is the pack.
  `PICKING_ALLOCATE(warehouse, lines, customer)` only consumes that customer's
  storage rows, and `pick_qty` comes back in the line's issue UOM.
  `PREFILL item` no longer filters on `on_hand` (stock lives in
  `warehouse_storage`). Reference: pystock `modules/web_order.py`
  (`entry_source: warehouse_storage`, `entry_filter: customer`,
  `where balance > 0`). Guarded by `tests/test_wo_customer_scope.py`.

- **PyroDB backup restore dropped every row** — `INSERT ... (rowid, data)`
  was rejected by `PyroDBAdapter` ("phase 1" guard), so restoring a backup into
  a PyroDB company imported **0 rows** and the app showed only whatever was
  already there (the "restore shows one record" report). The adapter now
  reproduces the requested id: existing id → PATCH the document; otherwise fill
  the id gap with throwaway records, create the real one, delete the fillers,
  and verify the allocated id equals the target (a mismatch deletes the row and
  raises rather than leaving `_parent_rowid` pointing at the wrong record).
  `backup_transfer._import_doc_table` imports in ascending rowid order so a
  contiguous restore burns nothing. Verified on a live PyroDB: the real
  `csv_backup` restores into a fresh database as `item` ids 1–7 with
  byte-identical documents; id-hole (`1,2,5,9`), partially-filled-table and
  re-import (idempotent) cases pass; 20 PyroDB tests green
  (`tests/test_pyrodb_adapter.py`). Docs: `docs/pyrodb_backend_assessment.md`
  phase 3.

- **F4 found nothing on every document (empty lookup cache)** — the real
  cause was in `FirebirdAdapter._query_many_inner()`: lookup tables are loaded
  in one `UNION ALL` ("fast batch") query tagged with a literal `_src` column.
  Firebird types a UNION string literal as `CHAR(n)` of the widest branch, so
  `'item'` came back as `'item     '` and never matched the `by_table` key —
  those rows were dropped without an error. Only the longest-named table
  (`warehouse`) survived; `item`, `customer`, `po`, `vendor`, `so`, `bom`
  all loaded as empty, so F4 on Part No / Po Number / For Customer opened a
  picker with no rows. `_src` is now `.strip()`ped and the loader falls back to
  sequential queries instead of dropping unmatched rows. Verified against the
  live DB: `item` 0 → 28, `customer` 0 → 4, `po` 0 → 1, `vendor` 0 → 2.

- **F4 silently dead in detail grids** — form *header* lookup fields
  open the searchable `SearchDialog` (`tui/widgets.py`), but DETAIL grids went
  through a second, hand-rolled picker (`Grid._show_lookup_picker`) that draws
  directly on `stdscr`. Worse, `Grid._draw_status_bar()` returns early for
  embedded grids (`max_height > 0`), so every early return in `_open_lookup`
  ("no lookup on this column", "lookup returned no items") was invisible: F4
  looked like a dead key on PO/GRN/SO/DO lines alike. Now
  `Grid._open_lookup()` drives the same `SearchDialog` (search box,
  arrow/PgUp/PgDn/Home/End, ENTER pick, ESC cancel, multi-column via the
  target form's `LIST`), derives key/display fields from `lookup_list_cols`
  (`part_no` → `part_name`, etc.), keeps the copy/fill logic, and falls back to
  the old picker only if the dialog cannot be created. `LayoutRenderer`
  mirrors the grid status into the hotkey bar (`_flash`) so a no-lookup column
  explains itself, and `LookupField`/grid handlers now re-read lookup tables on
  demand (`ScriptRunner._reload_lookups`) — the cache used to be built once at
  startup, so a first read that failed (remote DB not ready, table created
  later) left F4 empty for the whole session while grids still rendered rows.

- **Menu selection reset on reopen** — returning to any menu restarted the
  highlight at the first item (fresh `LayoutRenderer` every iteration +
  hard-reset selection state in `_run_center_only`/`_run_hybrid`). Selection
  per layout is now remembered in a shared dict
  (`ScriptRunner._menu_sel_mem` keyed by layout name, passed into
  `MenuManager.memory`), restored on reopen (clamped to valid, selectable
  indexes) and updated on Enter / mouse click / first-character selection;
  hybrid mode also restores center and per-pulldown `sel_idx`. In 2-column
  menus each column remembers its own last position (`key\0col0`/`key\0col1`
  + `key\0active`): reopening lands on the last-active column, and Left/Right
  round-trips to where you were on both sides; mouse clicks record the
  clicked column/position.

- **Server hardening (auth + binding)** — `server.py` now binds
  `127.0.0.1` only (opt-in `"bind_host"` in the company profile for LAN use,
  with a startup warning when binding non-loopback without a password),
  rejects browser `Origin:` headers that are not localhost (cross-site
  WebSocket hijacking guard), and enforces an optional per-company
  `access_password`: clients must send it as the Hrana `hello` `jwt`; the
  backend connection is opened only *after* the hello passes, and denials
  are logged as activity `DENIED` entries. The dialog/CLI company editors
  expose the field, the host TUI company editor stores it for `remote`
  profiles and sends it on connect, and the Firebird "silent rewrite to
  `masterkey`" fallback is gone. Verified by integration smoke test
  (wrong/no password rejected, correct password + SELECT/INSERT works,
  open-access localhost still works, foreign origin closed, denials logged).

- **Excel-to-app bootstrap** - `.xlsx`/`.xlsm` worksheets can generate
  validated compact DSL and preloaded JSON-row SQLite data through
  `main.py --import-excel` or the injected main-menu action. Generated forms use
  the classic `FORM` list + add/edit layout (no `TABBED`), so imported sheets
  look and behave like the app's existing screens without requiring tab
  switching. Every worksheet column becomes a grid column (scroll horizontally
  to reach the rest), non-Latin headers keep their native script, and
  re-importing existing forms asks to Replace or Stop first.
  `System → Delete Imported Excel` lists registered imports and removes a
  picked one (unregister + delete sidecar + drop its data tables).
  Importing from the **System → Import Excel** action of a running app registers
  the generated forms (`<script>.imports.json`) and seeds the workbook rows into
  that app's own database; the forms are merged into its menu on the next
  launch. Field lines are no longer confused with compact block headers, so
  sheets containing columns such as `stock` or `detail` import cleanly.

- **Unicode/terminal crash** — `locale.setlocale(locale.LC_ALL, "")` is now set
  in `ScriptRunner.run()` before `curses.wrapper` (`dsl_lib/runner.py`), so
  box/arrow glyphs no longer raise `UnicodeEncodeError` on stock locales.
- **Color-pair collision** — `curved_box.py` uses `_CP_OFFSET = 70`; warehouse
  pairs derive from it (78–84), leaving themes (1–65) untouched. No module
  re-inits another's pair IDs.
- **Nested-commit atomicity** — `ScriptExecutor.run` now tracks `started_txn`
  and only commits when it began the transaction, honoring `_in_txn`.
- **Remote DB write crash** — `business_settings` save is wrapped in
  `try/except`, logs via `_log`, and reports a friendly message instead of
  killing the session.
- **Validator B2B false-positive** — `B2B` (and `.INBOX`/`.OUTBOX` via base
  split) is in the builtin target set.
- **Silent Hrana batch failures** — `RemoteSQLAdapter.execute_many` /
  `query_many` now raise on `response_error` (or unanswered requests) instead of
  discarding results; both callers already fall back per-statement.
- **Whole-table `_rowid` scans** — FETCH/UPDATE/DELETE with a single
  `_rowid = expr` predicate now query `WHERE rowid = ?` instead of loading and
  filtering the entire table.
- **Server duplication** — `FBServer.py` is now a thin entry point over
  `server.py`; the near-duplicate implementation is gone.
- **Repo hygiene** — binaries, per-user JSON, logs and
  throwaway `_test_*.bat`/`_debug.bat` scripts are removed/gitignored; build
  scripts consolidated to `build_all.bat` + `run.bat`; README added.
- **CSV backup/restore (System → Backup to CSV / Restore from CSV)** — ported
  from the NoCode project's admin CSV transfer and now a default menu pair in
  every project. One `<table>.csv` per table with
  JSON-encoded cells (utf-8-sig) plus `_manifest.json`; doc tables export
  `rowid,data`, the Thai column tables (`thai_memo`/`thai_phrase`/
  `thai_name`) export their real columns, and the `tui/thai_*_side.json`
  mirrors are copied into `_side_files/` so Thai text typed in the tkinter
  popup dialog is included in every backup. Import merges by rowid (doc
  tables; empty tables restore original rowids so `_parent_rowid` links and
  `<table>:<rowid>:<field>` memo keys survive) or by first column (Thai
  tables), bumps the Firebird rowid sequence past restored ids, and merges
  side files without erasing local entries. New module
  `dsl_lib/backup_transfer.py`; menu via `compact_parser._SYSTEM_ITEMS`,
  dispatch + screen in `runner.py` (`_open_backup_transfer`). Menu injection
  only targets a surface the runner renders (the main layout's `center_menu`
  or `top_menus`); it used to fall back to the parser's app-level `top_menus`,
  which nothing reads, so center-menu apps (`01_main_menu_compact`,
  `02_membership_compact`, `medic`) never showed the items. Center menus with
  no system entry now get a trailing "System" section. Guarded by
  `tests/test_system_menu.py`. Dismissing the folder prompt (or a restore
  confirm) now reports "Cancelled — nothing was written" instead of silently
  returning, and the same engine is reachable without the TUI:
  `python main.py <script.dsl> --backup-csv <folder>` /
  `--restore-csv <folder>` (headless, same `export_tables`/`import_tables`).

## 4. Remaining findings

### 🟠 Maintainability / duplication
- **Three god-objects (~11.4k lines):** `runner.py` (~6.0k: entry + all screens +
  DSL engine + DB), `cxgrid.py` (~3.0k), `layout.py` (~2.5k). DSL runtime is
  co-located with UI.
- **Parallel verbose/compact parsers** share no base and re-implement field/flag
  logic → drift risk. Compact is canonical; the verbose dialect is lightly used
  and effectively untested.
- **`_safe_addstr` duplicated** in ~5 modules (`curved_box`, `cxgrid`, `cxreport`,
  `menu`, `tree_grid`, `report_designer`) — extract one helper.
- **No `delwin` anywhere** — long-running draw loops allocate windows per
  iteration and rely on GC (`report_designer.py`, `runner.py`).

### 🟡 Robustness gaps
- **Resize handling is partial:** `cxreport`, `menu`, `report_designer` and the
  runner handle `KEY_RESIZE`; `cxgrid`, `pos_screen`, `warehouse_grid`,
  `widgets`, `layout`, `curved_box` do not. `cxgrid` caches dimensions at
  construction.
- **No minimum-terminal-size guard** — small terminals can overflow on direct
  `addstr` paths.
- **`eval()` formula/filter sandboxes** (`runner.py`, `layout.py`,
  `report_engine.py`) restrict builtins but are not a real security boundary —
  acceptable only because DSL is developer-authored.
- **`_ensure_rowid_gen` swallows all exceptions** when creating the Firebird
  sequence/trigger (`adapters.py`); a genuine failure (e.g. permissions) is
  silent.
- **Load-then-filter remains for non-`_rowid` predicates** — WHERE clauses on
  other fields still read the whole table; only `_rowid` equality is pushed down.

### 🟡 Testing / CI / build hygiene
- **No automated test suite or CI.** There is no `tests/`, `conftest.py`,
  `.github/`, or pytest config; the largest/riskiest modules (`runner.py`,
  `cxgrid.py`, `layout.py`) have no behavioral coverage.
- **No LICENSE or CHANGELOG** (README added).
- **`errors.log` has no rotation** and grows unbounded (gitignored, local only).
- **Secrets in `remote_connections.json`** (plaintext passwords + production IPs)
  — now gitignored and absent from history; keep it that way and rotate any
  credentials ever shared.

### 🟢 Strengths to preserve
- Script engine is a real tokenizer→AST interpreter (no `eval` of user logic).
- Parameterized SQL throughout; no end-user injection surface.
- Four backends; standalone local SQLite by default, server optional.
- Atomic multi-statement postings, centralized Hrana error propagation.
- DSL docs are excellent: `docs/dsl_tutorial.md`, `canonical_dsl.md`,
  `grammar.ebnf`, `tutorial.txt`, `bnf_gramma.txt`.

## 5. Prioritized remediation roadmap
1. **Testability:** add `pytest` + a curses smoke test for `ScriptRunner.run()`;
   cover `cxgrid`/`layout`/`adapters` and the compact parser; wire a GitHub
   Action.
2. **Cross-cutting TUI concerns:** finish `KEY_RESIZE` handling and add a
   minimum-size guard; add `delwin` to per-frame window loops.
3. **Extract shared utilities:** one `_safe_addstr`; centralize cursor policy +
   theme-color init.
4. **Architecture:** decompose `runner.py` (DSL engine vs UI controller);
   extend predicate pushdown beyond `_rowid`; unify or formally deprecate the
   verbose dialect.
5. **Hygiene:** add LICENSE + CHANGELOG; log rotation; keep secrets out of the
   repo and rotate anything ever exposed.

## 6. Verdict
A functional, well-documented framework whose DSL layer, docs and multi-backend
data engine are the real assets. The crash-class defects have been cleared; the
remaining work is structural — decomposing the god-objects, finishing
cross-cutting TUI concerns (resize, window cleanup), and adding a real test/CI
safety net.

## 7. PyroDB backend (phases 1–2, 2026-11-29)

`dsl_lib/adapters.py` now has `PyroDBAdapter`, a stdlib-only HTTP adapter for
PyroDB-Go (a JSON document database: one SQLite file per database, collections
of JSON records). It translates the SQL shapes dbnocode emits (doc tables with
`rowid`/`data`, the three `thai_*` column tables, `json_extract` filters,
`IN` deletes, `MAX(rowid)`, `CREATE/DROP TABLE`) into REST calls:

- doc table row -> PyroDB record `{"doc": "<json text>"}` (string wrapper, so
  `UPDATE ... SET data = ?` replaces instead of deep-merging),
- column table row -> record with those fields at top level,
- table names PyroDB cannot use (spaces/Thai/CJK) -> `t_<sha1>` alias recorded
  in the `_pyro_tables` collection; mode/columns survive restarts.

Wiring: `validator.ALLOWED_ADAPTERS` accepts `pyrodb`;
`runner._init_database()` builds it from `DATASOURCE ... ADAPTER "pyrodb"`
(`PYRODB_URL` / `PYRODB_DB`) or from a company profile with
`"adapter": "pyrodb", "db_url": ..., "db_name": ...`.

Switch Company: **P** adds a new PyroDB company (pre-set type/host/port),
**E** edits one, **T** tests the selected connection, and inside the Add/Edit
dialog **F9** creates the PyroDB database if needed and verifies the
connection before saving. The editor builds an `http://host:port` URL;
`ws://`/`wss://` are accepted as aliases for http/https (PyroDB is HTTP REST
on the same host:port), so an existing ws-style habit still works. Existing
ws:// Hrana companies (`RemoteSQLAdapter` / server.py) are untouched —
`adapter: pyrodb` is the only switch that selects `PyroDBAdapter`.

Transactions: PyroDB-Go gained database-wide transaction sessions
(`POST /api/databases/{db}/tx`, then `X-Pyro-Tx: <id>` on every request,
commit/rollback; see `docs/API.md` §6.11 in the PyroDB repo). Because every
collection is in one SQLite file, one transaction spans all tables, and reads
inside the session see uncommitted writes. The adapter's
`begin`/`commit`/`rollback` map 1:1, so script postings and F10 header+detail
saves are atomic again. Sessions are single-use and expire after 2 minutes idle;
collection DDL is rejected inside them. (PyroDB used to run
`PRAGMA journal_mode=WAL` on every connection, which made a second connection
block while a transaction was open; WAL/auto_vacuum are now applied once at
database open.)

Reset All Data: the wipe list is the DSL `CLEAR`/`UPDATE` list plus every
live table not protected by `KEEP`, a `thai_*` prefix or a leading `_`.
`KEEP` is parsed by the compact parser and defaults cover item/product,
customer, vendor, warehouse, business_settings, translations and the B2B
integration queues. This picks up newer transaction tables (e.g. `pos_slip`,
`pos_slip_line`) without editing the RESET block. The wipe runs in one
transaction when the adapter supports `begin`/`commit`/`rollback`, so a
failure rolls the whole reset back. `tests/test_reset_wipe.py` covers the DSL
directive, live-table discovery and an atomic wipe against a throwaway PyroDB
database.

Remaining limits:

- **No explicit rowids.** Backup restore into an empty table
  (`INSERT ... (rowid, data)`) is rejected with a clear warning. Phase 3 adds
  an import endpoint.
- PyroDB has no auth/TLS; keep it on localhost or behind a proxy. Its
  `limit` is capped at 1000 per request, so the adapter pages (keep-alive is
  required for usable write throughput).

Verified against PyroDB-Go: `tests/test_pyrodb_adapter.py` (18 tests: doc CRUD,
replacement updates, paging, column tables, aliasing, backup readers, loud
failures, cross-table commit/rollback, disconnect rollback, the real
`ScriptRunner` save/update path inside a transaction, a real DSL
`FETCH`/`UPDATE` script touching two tables (commit and rollback), ws:// URL
aliasing, and the Switch Company profile helpers), `tests/test_reset_wipe.py`
(4 tests: KEEP parsing, live-table discovery, defaults, atomic PyroDB wipe),
and a live startup of `scripts/main.dsl` that created 37 tables with no
errors.log entries.
