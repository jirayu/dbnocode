# NocodeServer — Shared Database Server

`server.py` (or the built `dbnocode-server.exe`) turns dbnocode into a
multi-user application. It opens the database of one or more companies and
serves it to any number of terminal clients over a WebSocket using the Hrana 2
protocol — the same protocol libSQL/sqld uses. Clients connect with the
**remote** company type; no database client libraries are needed on the client
machines.

The same program includes a small manager window for starting and stopping the
servers and for editing the company list.

Typical uses:

- several people entering data in the same company at the same time;
- one machine keeps the SQLite/Firebird/PostgreSQL database, others connect
  over the LAN;
- a single place to manage the list of companies used by both the app and the
  server.

If you only use local files, you do not need NocodeServer at all — the app
opens `*.db` (SQLite) or the Firebird/PostgreSQL database directly.

---

## 1. What it serves

| Company `adapter` | Database | Served through WebSocket | Notes |
|---|---|---|---|
| `sqlite` (default) | SQLite file (default `<data-dir>/<company>.db`) | yes | The server acts as the database engine |
| `postgres` | PostgreSQL | yes | Creates the database if the server account may do so |
| `firebird` | Firebird | yes | Path `c:\database\x.fdb`; `fdb` driver + fbclient required |
| `firebird-docstore` | Firebird (doc-store build) | yes | Separate build `dbnocode-fbserver-docstore.exe` |
| `pyrodb` | PyroDB-Go HTTP | **no — direct** | The app connects to `http://host:8087` itself |
| `pyrodb_mongo` | PyroDB-Go Mongo wire | **no — direct** | The app connects to `mongodb://host:27017` itself |

`pyrodb`/`pyrodb_mongo` are already database servers; dbnocode connects to them
directly, so NocodeServer never proxies them.

The server also **creates the app tables** (doc tables, `item`, `po`,
`wh_locations`, …) on first use, exactly like a local run.

---

## 2. Starting the server

### With Python

```bash
python server.py                 # manager window (default)
python server.py --cli           # text menu in the console
python server.py list            # print companies and live status
python server.py start           # start every ws company, keep running
python server.py start "Shop"    # start one company, then exit
python server.py stop            # stop the servers this process started
python server.py serve           # same as `start` (blocking foreground)
```

`start` with **no company name** starts every company that has a `ws://`
database URL and then blocks (Ctrl+C stops them). `start NAME` starts only the
selected company and **returns immediately** — use it on a terminal you keep
open, or use `start`/`serve` for a resident server.

On Windows, `--hidden` together with the GUI hides the console window
(double-click behaviour).

### With the EXE

`build_all.bat` produces two forms:

- `dist\dbnocode-server-dir\dbnocode-server-dir.exe` — **onedir**, needs no
  extraction, starts instantly. Recommended.
- `dist\dbnocode-server.exe` — single-file; it unpacks to `%TEMP%` at every
  start, which fails on machines with a locked-down TEMP folder.

`dbnocode-fbserver.exe` and `dbnocode-fbserver-docstore.exe` are Firebird-only
builds of the same server.

Double-clicking the EXE opens the manager window; use a console (`list`,
`start`) for server-style operation.

---

## 3. The manager window

The window has two tabs:

- **Servers** — the company list from `remote_connections.json` with the
  database, WebSocket port and status; buttons to **Start**, **Stop**,
  **Start All**, **Add**, **Edit**, **Delete**.
- **Activity** — a live log of what the server is doing (start/stop, backend
  connections, client authentication errors).

The list refreshes every few seconds. Status values:

| Status | Meaning |
|---|---|
| `RUNNING` | started by this manager process and listening |
| `ONLINE` | the port answers, started by another process |
| `OFFLINE` | `ws://` company, port is not reachable |
| `LOCAL` | no `ws://` URL — used directly, never served |
| `DIRECT` | PyroDB company — accessed directly, not proxied |

Only servers started by the current process can be stopped (a server started
through `python server.py start` in another console must be stopped there).
Closing the manager window stops the servers it started.

### Adding a company in the window

**Add** opens a form. The fields depend on the chosen adapter:

| Field | Used by | Meaning |
|---|---|---|
| Company Name | all | display name (also the key in the company list) |
| Server Adapter | all | `sqlite`, `postgres`, `firebird`, `pyrodb`, `pyrodb_mongo` |
| WebSocket Host / IP | sqlite, postgres, firebird | address the server listens on (default `127.0.0.1`) |
| WebSocket Port | sqlite, postgres, firebird | port of the shared server (default `8081`) |
| SQLite File / DB Name | sqlite | file name under the data directory (default `<company>.db`) |
| Postgres Host / Port / Database / User / Password | postgres | connection to PostgreSQL |
| Firebird Host / Port / Database / User / Password | firebird | connection to Firebird (default port `3050`, user `sysdba`) |
| Access Password | sqlite, postgres, firebird | clients must supply this password; empty = open |
| PyroDB Host / Port / Database / API Key | pyrodb | e.g. `127.0.0.1`, `8087` |
| PyroDB Mongo Host / Port / Database / API Key | pyrodb_mongo | e.g. `27017` |

The form saves straight into `remote_connections.json` (see
[`nocodeconfig.md`](nocodeconfig.md)).

---

## 4. Security

### Bind address

By default a server listens on `127.0.0.1` only (this machine). To let other
computers on the network connect, set the WebSocket host to `0.0.0.0` (all
interfaces) and open the port in the firewall. A company entry can also carry:

```json
"bind_host": "0.0.0.0"
```

### Access password

Add an **Access Password** to a company profile. The server then requires every
client to send that password in the first protocol message (`hello` → `jwt`).
A missing or wrong password is rejected with a clear message. In the app's
company dialog this is the **Access Pwd** field (`access_password` in JSON).

- Keep `bind_host` on `127.0.0.1` when there is no access password.
- When exposing a server to the LAN: set `bind_host` to `0.0.0.0` **and** set
  `access_password`.
- Browser-originated WebSocket connections are only accepted from localhost;
  native clients (the dbnocode terminal app) are not affected.

The WebSocket link itself is plain `ws://` — for untrusted networks front it
with a TLS reverse proxy or use a VPN.

---

## 5. Data files, logs and configuration

| Item | Location |
|---|---|
| Data directory | `~/.dbnocode-data` (`%USERPROFILE%\.dbnocode-data` on Windows) |
| SQLite databases served | `<data-dir>/<company>.db`, or the file named by `db_file`/`db_name` |
| Company list | `remote_connections.json` found in: current folder → EXE folder → project root → `~/.dbnocode-data` |
| Startup diagnostics | `<data-dir>/dbnocode-server-diag.log` |
| Manager crash log | `<data-dir>/dbnocode-server-crash.log` |
| Activity log | the **Activity** tab of the manager window |

The server creates a default `remote_connections.json` with one company
(`Default`, `ws://localhost:8081`, sqlite) when no company list is found.

For Firebird: the client library is taken from `FIREBIRD_CLIENT` (path to
`fbclient.dll`) or auto-detected. For PostgreSQL: `psycopg2` (installed by
`requirements.txt`). The target database is created automatically if the
PostgreSQL user has permission and the database is missing.

---

## 6. Connecting from the dbnocode app

Start the server, then on each client:

1. Open the main menu → **Switch Company** (or the company selector).
2. **Add** a company.
3. Set **Type** to `remote` (Space cycles the type).
4. Fill in:
   - **Company Name** — any display name (e.g. `Shop (shared)`)
   - **Host / IP** — the server machine, e.g. `192.168.1.20`
   - **Port** — the WebSocket port, e.g. `8081`
   - **Server DB Label** — optional label, stored as `db_name`
   - **Access Pwd** — the company's `access_password` if one is set
5. Save, select the company, and connect.

The equivalent JSON entry:

```json
{
  "company": "Shop (shared)",
  "db_url": "ws://192.168.1.20:8081",
  "active": true,
  "access_password": "secret"
}
```

The client then works exactly like a local database: forms, lists, reports,
stock posting, backup/restore (System → Backup to CSV / Restore from CSV).

---

## 7. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `... port 8081 already in use (external process?)` | another program (or another server) owns the port; change the `ws://` port or stop the other process |
| `backend connect FAILED - unable to open database file` | SQLite path is not writable by the server process (permissions / missing folder / drive) |
| `backend connect FAILED - ...` (Firebird) | wrong host/port/path/user/password; check the database path (`c:\database\x.fdb`) and fbclient |
| `backend connect FAILED - ...` (PostgreSQL) | server not reachable, wrong credentials, or the user cannot connect/create the database |
| Client: access password rejected | the client's **Access Pwd** must equal the company's `access_password` |
| Client: `ws://...` connection failed | server not started, wrong host/port, firewall; test with `python server.py list` (RUNNING/ONLINE) |
| Company shows `LOCAL` in the server list | the profile has no `ws://` URL — it is used directly, nothing to serve |
| Company shows `DIRECT` | PyroDB — the app connects to it directly, no proxy |
| Manager window invisible / EXE flashes | single-file EXE could not unpack to `%TEMP%`; use the onedir build `dbnocode-server-dir\dbnocode-server-dir.exe` |
| App shows "No companies found" but the JSON exists | the file is not valid JSON or is saved with a UTF-8 **BOM**; save as plain UTF-8 |

Full configuration reference: [`nocodeconfig.md`](nocodeconfig.md).
