# NocodeConfig — Configuration Reference

dbnocode keeps its settings in plain JSON files. The most important one is
**`remote_connections.json`**: the list of companies ("database profiles")
used by both the terminal application and `server.py`. This page explains
every field, where the files are looked up, and how the dialogs in the app map
to JSON.

All configuration files are per-machine state and are **gitignored** — never
commit them (they can contain passwords).

---

## 1. Where the files live

### Company list (`remote_connections.json`)

The file is a plain JSON array (see the next section). dbnocode looks for it in
this order:

1. the current working directory;
2. the folder of the running EXE (frozen builds);
3. when the EXE lives in `dist\<name>\`, the project root above `dist`;
4. the per-user data directory `~/.dbnocode-data`
   (`%USERPROFILE%\.dbnocode-data` on Windows).

The first match wins. `server.py` additionally accepts
`*_companies.json`, `company_server.json`, and a nocoder-style `settings.json`
that contains a `db_profiles` array. When nothing is found, a default
`remote_connections.json` is created with one company:

```json
[
  {"company": "Default", "db_url": "ws://localhost:8081",
   "active": true, "adapter": "sqlite"}
]
```

Save the file as **UTF-8 without BOM**. A BOM makes the JSON unreadable and
the app / server then sees an empty company list.

### Per-user state

| File | Purpose |
|---|---|
| `dbnocode_settings.json` | UI preferences (`theme`, …) |
| `<app name>_colcfg.json` | grid column visibility / order / width (F8 Columns), one entry per grid |
| `print_config.json` | print/PDF layout per form (column order, landscape) |
| `custom_options.json` | extra dropdown options added from the grid (dropdown editor) |
| `udf_schemas.json` | user-defined field schemas (UDF panel) |
| `thai_name_side.json`, `thai_memo_side.*.json` | mirrors of the Thai print descriptions |
| `lookup_cache/` (under `~/.dbnocode-data`) | validated row cache for lookups/listings/reports |
| `errors.log` | application error log |

---

## 2. Format of `remote_connections.json`

```json
[
  {
    "company": "Shop",
    "db_file": "shop.db",
    "active": true
  },
  {
    "company": "Shop (shared)",
    "db_url": "ws://192.168.1.20:8081",
    "access_password": "secret"
  }
]
```

Each object is a **company profile**. Common fields:

| Field | Required | Meaning |
|---|---|---|
| `company` | yes | display name, also the key shown in Switch Company and in the server list |
| `adapter` | no | database type; default `sqlite` (see the table below) |
| `active` | no | `true` = this company is opened by default (the first active wins) |
| `warehouse` | no | default warehouse code for the company (optional) |
| `db_url` | depending on type | connection URL (`ws://`, `http://`, `mongodb://`) |
| `db_file` | sqlite | SQLite file name under the data directory, or an absolute path |
| `db_name` | sqlite / pyrodb / remote | database name or label |
| `host`, `port`, `database`, `user`, `password` | firebird / postgres | server connection |
| `api_key` | pyrodb / pyrodb_mongo | PyroDB API key (when the server enforces one) |
| `access_password` | remote (client) | password required by NocodeServer for this company |
| `bind_host` | remote (server) | address the server listens on; default `127.0.0.1` |

### Supported `adapter` values

| `adapter` | Where the data is | Default port |
|---|---|---|
| `sqlite` (or omitted, no `db_url`) | local SQLite file | — |
| `remote` (no `adapter`, `db_url: ws://…`) | shared server (NocodeServer or any Hrana 2 server) | `8081` |
| `firebird` | Firebird database, connected directly | `3050` |
| `postgres` | PostgreSQL, connected directly | `5432` |
| `pyrodb` | PyroDB-Go HTTP server, connected directly | `8087` |
| `pyrodb_mongo` | PyroDB-Go Mongo protocol, connected directly | `27017` |
| `firebird-docstore` | Firebird through the doc-store adapter | `3050` |

`pyrodb` and `pyrodb_mongo` are servers themselves: the app talks to them
directly, and NocodeServer refuses to proxy them.

A profile with `adapter: firebird` **and** a `ws://` `db_url` is the legacy
"Firebird via server" form; the database connection fields
(`host`/`port`/`database`/`user`/`password`) are kept so the server can open
the database. New setups should use a plain `ws://` profile and let the server
hold the Firebird connection fields.

---

## 3. Examples per type

### Local SQLite (default)

```json
[
  {"company": "Shop", "db_file": "shop.db", "active": true}
]
```

`db_file` may be relative (inside `~/.dbnocode-data`) or absolute
(`D:\data\shop.db`). If omitted, the file is `<company>.db` in the data
directory.

### Shared server (WebSocket / Hrana 2)

```json
[
  {"company": "Shop (shared)",
   "db_url": "ws://192.168.1.20:8081",
   "access_password": "secret",
   "active": true}
]
```

Start the server with the matching profile on the server machine (same
`db_url` port, `access_password`). See [`nocodeserver.md`](nocodeserver.md).

### Firebird (direct)

```json
[
  {"company": "Accounting",
   "adapter": "firebird",
   "host": "143.14.9.158",
   "port": 3050,
   "database": "c:\\database\\SaengManee.fdb",
   "user": "sysdba",
   "password": "masterkey"}
]
```

A local path that is not absolute is resolved under the data directory
(`~/.dbnocode-data`).

### PostgreSQL (direct)

```json
[
  {"company": "HQ",
   "adapter": "postgres",
   "host": "127.0.0.1",
   "port": 5432,
   "database": "hq",
   "user": "postgres",
   "password": "secret"}
]
```

### PyroDB (HTTP)

```json
[
  {"company": "Sanwa Food",
   "adapter": "pyrodb",
   "db_url": "http://127.0.0.1:8087",
   "db_name": "SanwaFood",
   "api_key": "good99a"}
]
```

`ws://` is accepted as an alias for `http://` on the same host/port.

### PyroDB (Mongo wire)

```json
[
  {"company": "Sanwa Food",
   "adapter": "pyrodb_mongo",
   "db_url": "mongodb://127.0.0.1:27017",
   "db_name": "SanwaFood",
   "api_key": "good99a"}
]
```

The adapter forces SASL PLAIN (PyroDB's Mongo surface does not speak SCRAM).

### Legacy: Firebird through the server

```json
[
  {"company": "Old FB proxy",
   "adapter": "firebird",
   "db_url": "ws://localhost:8082",
   "host": "localhost",
   "port": 3050,
   "database": "c:\\database\\old.fdb",
   "user": "sysdba",
   "password": "masterkey"}
]
```

---

## 4. The Add / Edit Company dialog

Switch Company → **A** (add) or **E** (edit) opens the profile dialog; the
type cycles with the **Space** key: `sqlite`, `remote`, `firebird`,
`remote-fb`, `pyrodb`, `pyrodb_mongo`. `F9` tests the connection; `F10` saves
into `remote_connections.json`.

| Dialog field | JSON key |
|---|---|
| Type | `adapter` (empty → sqlite; `remote` is written as `db_url` only) |
| Company Name | `company` |
| Host / IP | `host` (firebird/postgres), or the host part of `db_url` |
| Port | `port` (firebird/postgres), or the port part of `db_url` |
| Database File / Server DB Label / Database Path / PyroDB DB | `db_file` / `db_name` / `database` / `db_name` |
| User | `user` (firebird / remote-fb) |
| Password / Access Pwd / API Key | `password` / `access_password` / `api_key` |

`remote-fb` writes `adapter: firebird` + `db_url: ws://host:8082` and keeps
the Firebird `host`, `port`, `database`, `user`, `password`

Selecting a company in Switch Company stores its index as `active: true`
(and clears the others). The connection priority at startup is:

1. `--db` command-line argument (bypasses company selection);
2. the company marked `active: true`;
3. the `DB_URL` environment variable;
4. the `DATASOURCE … ADAPTER …` line in the DSL script.

Related environment variables: `PYRODB_URL`, `PYRODB_DB`, `PYRODB_API_KEY`,
`PYRODB_MONGO_ADDR`, `DB_URL`.

---

## 5. Same file, two roles

`remote_connections.json` is read by both sides:

| Side | Uses |
|---|---|
| terminal app | the `active` profile to connect to the database |
| `server.py` | every profile with a `ws://` `db_url` and a non-PyroDB adapter — those are the servers it can start |

The server list shows other profiles as `LOCAL` (no URL, used directly) or
`DIRECT` (PyroDB). See [`nocodeserver.md`](nocodeserver.md).

### Nocoder-style `settings.json` (fallback)

If `remote_connections.json` does not exist, a `settings.json` with a
`db_profiles` array is accepted:

```json
{
  "server_url": "ws://localhost:8081",
  "db_active_profile_id": "work",
  "db_profiles": [
    {"id": "work", "company": "Work",
     "db_backend": "firebird", "db_host": "127.0.0.1", "db_port": 3050,
     "db_name": "c:\\data\\work.fdb", "db_user": "sysdba",
     "db_password": "masterkey"}
  ]
}
```

`db_backend` is `sqlite`, `firebird`, `postgres`/`postgresql`, or `pyrodb`
(with `db_transport: "mongo"` for the Mongo wire). `warehouse` (if present) is
kept as the company's default warehouse.

---

## 6. Security notes

- The files store passwords and API keys **in plain text**; they are listed in
  `.gitignore` and are meant to stay on the machine.
- Use `access_password` on profiles that are shared through `server.py`; the
  client's **Access Pwd** must match it.
- Keep the server's `bind_host` at the default `127.0.0.1` unless the company
  is meant to be shared on the LAN (then use `0.0.0.0` + `access_password`).
- The `api_key` for PyroDB is only required when the PyroDB server sets
  `PYRODB_API_KEY`.

---

## 7. Common problems

| Problem | Fix |
|---|---|
| Switch Company shows no companies | `remote_connections.json` is missing or invalid JSON; make sure it is a JSON **array** and saved as UTF-8 without BOM |
| Server sees no companies | same as above — the server reads the same file (search order includes `dist` / project root for the EXE) |
| App opens the wrong company | only one profile should have `"active": true`; selecting a company rewrites the flag |
| `Connect FAILED` on a `remote` profile | start NocodeServer for that company and check host/port/firewall; `python server.py list` shows ONLINE/RUNNING |
| `Connect FAILED` on `firebird` | check host/port/database path/user/password and that `fbclient.dll` is found (`FIREBIRD_CLIENT`) |
| `Connect FAILED` on `pyrodb` | PyroDB server must be running (HTTP 8087 / Mongo 27017) and the `api_key` must match `PYRODB_API_KEY` |
| Wrong port for PyroDB | HTTP: `8087`, Mongo: `27017`; the Add Company dialog fills these defaults |
| Company name duplicated | names are the key in the list — remove or rename one entry |
| Server refuses to start a PyroDB company | expected: PyroDB is a server itself; connect directly instead |

---

See also: [`nocodeserver.md`](nocodeserver.md) for the shared server guide.
