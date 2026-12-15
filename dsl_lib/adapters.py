import hashlib
import http.client
import json
import logging
import os
import re
import sqlite3
import time
import urllib.parse
from datetime import date, datetime, time as dtime
from typing import List, Dict, Any, Optional

try:
    from docstore import ConcurrencyError  # noqa: F401
except ImportError:  # pragma: no cover - docstore always present in this repo
    class ConcurrencyError(Exception):
        pass

_perf_log = logging.getLogger("perf")
_perf_log.setLevel(logging.DEBUG)
if not _perf_log.handlers:
    _h = logging.FileHandler("errors.log", encoding="utf-8")
    _h.setFormatter(logging.Formatter("%(asctime)s PERF %(message)s"))
    _perf_log.addHandler(_h)

class SQLiteAdapter:
    def __init__(self, db_path: str = "sample_data.db"):
        self.db_path = db_path
        self.conn = None
        self._in_txn = False  # True between begin() and commit()/rollback()

    def connect(self):
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row

    def disconnect(self):
        if self.conn: self.conn.close()

    def query(self, sql: str, params: tuple = ()) -> List[Dict]:
        if not self.conn: self.connect()
        cur = self.conn.cursor()
        try:
            cur.execute(sql, params)
            return [dict(row) for row in cur.fetchall()]
        finally:
            cur.close()

    def execute(self, sql: str, params: tuple = ()):
        if not self.conn: self.connect()
        cur = self.conn.cursor()
        try:
            cur.execute(sql, params)
            # Auto-commit only when not inside an explicit transaction;
            # the caller (begin/commit/rollback) owns commit in that case.
            if not self._in_txn:
                self.conn.commit()
            return cur.rowcount, cur.lastrowid
        finally:
            cur.close()

    # ── Explicit transaction control ────────────────────────────────────
    # Used by the posting/script engines to make multi-statement postings
    # atomic: begin() suspends per-execute auto-commit, commit()/rollback()
    # resume it. Nested begins are ignored (the outermost owns the txn).
    def begin(self):
        if not self.conn: self.connect()
        if not self._in_txn:
            self._in_txn = True
            # sqlite3 starts a transaction implicitly on the next DML; we
            # just suppress the per-execute commit until commit()/rollback().

    def commit(self):
        if self.conn:
            self.conn.commit()
        self._in_txn = False

    def rollback(self):
        if self.conn:
            self.conn.rollback()
        self._in_txn = False

    def get_table_names(self) -> List[str]:
        rows = self.query(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '\\_%' ESCAPE '\\' "
            "ORDER BY name")
        return [r["name"] for r in rows]

    def discover_fields(self, table_name: str, limit: int = 50) -> List[str]:
        rows = self.query(
            f'SELECT data FROM "{table_name}" LIMIT ?', (limit,))
        fields = set()
        for r in rows:
            try:
                obj = json.loads(r["data"]) if isinstance(r["data"], str) else r["data"]
                if isinstance(obj, dict):
                    fields.update(obj.keys())
            except (json.JSONDecodeError, TypeError):
                pass
        return sorted(f for f in fields if not f.startswith("_"))


class ConnectionLost(RuntimeError):
    """WebSocket transport failure — connection dropped mid-session."""


class RemoteSQLAdapter:
    """Adapter for a remote libSQL/sqld server via Hrana 2 WebSocket.

    Activated by setting the ``DB_URL`` environment variable to a
    ``ws://`` or ``wss://`` URL pointing at sqld's Hrana port.

    Requires the ``websocket-client`` package.
    """

    def __init__(self, db_url: str, auth_token: str = "",
                 io_timeout: float = 10.0):
        self.db_url = db_url.rstrip("/")
        self.db_path = self.db_url
        self.auth_token = auth_token
        # Socket timeout for every send/recv after the handshake.  The old
        # hard-coded 3s was tighter than real-world WAN round-trips (connect
        # alone was measured at 2.1s; a lookup query hit 2.099s) — one burst
        # of latency raised ConnectionLost mid-batch and killed F4 lookups
        # for the whole session.
        self.io_timeout = io_timeout
        self._ws: Optional[Any] = None
        self._next_req_id = 1
        self._next_stream_id = 1
        self._stream_id: Optional[int] = None
        self._in_txn = False

    # -- display name for company / status UI --------------------------------
    @property
    def name(self) -> str:
        return self.db_url

    # -- Hrana 2 low-level helpers --------------------------------------------
    def _send(self, msg: dict):
        try:
            self._ws.send(json.dumps(msg))
        except Exception as exc:
            raise ConnectionLost(f"WebSocket send failed: {exc}") from exc

    def _recv(self) -> dict:
        try:
            raw = self._ws.recv()
        except Exception as exc:
            raise ConnectionLost(f"WebSocket recv failed: {exc}") from exc
        if raw in (None, ""):
            raise ConnectionLost("Hrana server closed the connection before sending a response")
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                f"Hrana server returned invalid JSON: {raw!r}") from exc

    def _send_request(self, req: dict) -> int:
        rid = self._next_req_id
        self._next_req_id += 1
        self._send({"type": "request", "request_id": rid, "request": req})
        return rid

    def _recv_response(self, expected_rid: int) -> dict:
        for _ in range(200):
            raw = self._recv()
            if raw["type"] == "response_ok":
                if raw["request_id"] == expected_rid:
                    return raw["response"]
            elif raw["type"] == "response_error":
                if raw["request_id"] == expected_rid:
                    err = raw.get("error", {})
                    raise RuntimeError(
                        f"Hrana error (req {raw['request_id']}): {err.get('message', err)}")
            elif raw["type"] == "hello_ok":
                continue
        raise RuntimeError(f"Hrana: no response for request {expected_rid}")

    @staticmethod
    def _to_hrana_value(v: Any) -> dict:
        if v is None:
            return {"type": "null"}
        if isinstance(v, bool):
            return {"type": "integer", "value": "1" if v else "0"}
        if isinstance(v, int):
            return {"type": "integer", "value": str(v)}
        if isinstance(v, float):
            return {"type": "float", "value": v}
        return {"type": "text", "value": str(v)}

    @staticmethod
    def _from_hrana_value(val: dict) -> Any:
        t = val["type"]
        if t == "null":
            return None
        if t == "integer":
            return int(val["value"])
        if t == "float":
            return val["value"]
        if t == "text":
            return val["value"]
        if t == "blob":
            return val["value"]
        return val.get("value")

    def _execute_stmt(self, sql: str, params: tuple = (), want_rows: bool = True) -> dict:
        t0 = time.perf_counter()
        # Auto-reconnect if websocket dropped
        if self._ws is None:
            self.connect()
        stmt: dict = {"sql": sql, "want_rows": want_rows}
        if params:
            stmt["args"] = [self._to_hrana_value(p) for p in params]
        try:
            rid = self._send_request({
                "type": "execute",
                "stream_id": self._stream_id,
                "stmt": stmt,
            })
            response = self._recv_response(rid)
        except ConnectionLost:
            if self._in_txn:
                # Inside transaction — reconnect would lose tx state.
                # Raise so caller can retry the whole transaction.
                self._ws = None
                self._stream_id = None
                self._in_txn = False
                raise
            # Connection/transport failure — reconnect and retry once.
            self.connect()
            rid = self._send_request({
                "type": "execute",
                "stream_id": self._stream_id,
                "stmt": stmt,
            })
            response = self._recv_response(rid)
        elapsed = time.perf_counter() - t0
        if elapsed > 0.5:
            _perf_log.debug("SLOW query %.3fs: %s", elapsed, sql[:120])
        return response.get("result", response)

    # -- public interface (mirrors SQLiteAdapter) ----------------------------
    def connect(self):
        t0 = time.perf_counter()
        try:
            from websocket import create_connection
        except ImportError:
            raise RuntimeError(
                "RemoteSQLAdapter requires the 'websocket-client' package. "
                "Install it with: pip install websocket-client")

        try:
            self._ws = create_connection(
                self.db_url,
                subprotocols=["hrana2"],
                timeout=self.io_timeout,
            )
        except TimeoutError as exc:
            raise RuntimeError(
                f"WebSocket server unreachable: {self.db_url} timed out. "
                "Check the server is running and that the host/port are open "
                "through firewall/router."
            ) from exc
        except OSError as exc:
            raise RuntimeError(
                f"WebSocket connect failed: {self.db_url} ({exc}). "
                "Check the host/IP, port, and firewall."
            ) from exc
        self._send({"type": "hello", "jwt": self.auth_token or None})
        resp = self._recv()
        if resp["type"] != "hello_ok":
            raise RuntimeError(f"Hrana authentication failed: {resp.get('error', resp)}")

        stream_id = self._next_stream_id
        self._next_stream_id += 1
        rid = self._send_request({"type": "open_stream", "stream_id": stream_id})
        self._recv_response(rid)
        self._stream_id = stream_id
        _perf_log.debug("connect %.3fs %s", time.perf_counter() - t0, self.db_url)

    def disconnect(self):
        if self._ws:
            try:
                if self._stream_id is not None:
                    self._send_request({"type": "close_stream", "stream_id": self._stream_id})
            except Exception:
                pass
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None
            self._stream_id = None

    def query(self, sql: str, params: tuple = ()) -> List[Dict]:
        result = self._execute_stmt(sql, params, want_rows=True)
        cols = [c.get("name", "") for c in result.get("cols", [])]
        rows = result.get("rows", [])
        return [
            dict(zip(cols, [self._from_hrana_value(v) for v in row]))
            for row in rows
        ]

    def query_many(self, queries: List[tuple]) -> List[List[Dict]]:
        """Execute multiple SELECT queries in a single Hrana batch request.

        Each entry in *queries* is (sql, params).
        Returns a list of result sets, one per query.
        Retries once on a dropped connection (SELECT batches are idempotent);
        the previous behaviour let one 3s timeout during the startup lookup
        batch leave every F4 lookup empty for the rest of the session.
        """
        if self._ws is None:
            self.connect()
        try:
            return self._query_many_inner(queries)
        except ConnectionLost:
            if self._in_txn:
                self._ws = None
                self._stream_id = None
                self._in_txn = False
                raise
            self.connect()
            return self._query_many_inner(queries)

    def _query_many_inner(self, queries: List[tuple]) -> List[List[Dict]]:
        t0 = time.perf_counter()
        steps = []
        for sql, params in queries:
            stmt: dict = {"sql": sql, "want_rows": True}
            if params:
                stmt["args"] = [self._to_hrana_value(p) for p in params]
            steps.append({
                "type": "execute",
                "stream_id": self._stream_id,
                "stmt": stmt,
            })
        # Send all as individual requests (Hrana 2 multiplexes on same stream)
        rids = []
        for step in steps:
            rids.append(self._send_request(step))
        # Collect all responses
        results = {}
        errors = {}
        pending = set(rids)
        for _ in range(len(rids) * 200):
            if not pending:
                break
            raw = self._recv()
            if raw["type"] == "response_ok" and raw["request_id"] in pending:
                pending.discard(raw["request_id"])
                results[raw["request_id"]] = raw["response"].get("result", raw["response"])
            elif raw["type"] == "response_error" and raw["request_id"] in pending:
                pending.discard(raw["request_id"])
                err = raw.get("error", {})
                errors[raw["request_id"]] = err.get("message", err)
            elif raw["type"] == "hello_ok":
                continue
        if errors:
            msgs = "; ".join(f"req {rid}: {m}" for rid, m in errors.items())
            raise RuntimeError(f"Hrana batch query failed: {msgs}")
        if pending:
            raise RuntimeError(
                f"Hrana: no response for {len(pending)} of {len(rids)} query requests")
        out = []
        for rid in rids:
            result = results.get(rid, {"cols": [], "rows": []})
            cols = [c.get("name", "") for c in result.get("cols", [])]
            rows = result.get("rows", [])
            out.append([
                dict(zip(cols, [self._from_hrana_value(v) for v in row]))
                for row in rows
            ])
        _perf_log.debug("query_many %d queries %.3fs", len(queries), time.perf_counter() - t0)
        return out

    def execute_many(self, statements: List[tuple]):
        """Execute multiple non-SELECT statements in parallel.

        Each entry in *statements* is (sql, params).
        Raises RuntimeError if any statement fails (no silent partial commits).
        """
        if not statements:
            return
        t0 = time.perf_counter()
        if self._ws is None:
            self.connect()
        rids = []
        for sql, params in statements:
            stmt: dict = {"sql": sql, "want_rows": False}
            if params:
                stmt["args"] = [self._to_hrana_value(p) for p in params]
            rids.append(self._send_request({
                "type": "execute",
                "stream_id": self._stream_id,
                "stmt": stmt,
            }))
        pending = set(rids)
        errors = {}
        for _ in range(len(rids) * 200):
            if not pending:
                break
            raw = self._recv()
            rid = raw.get("request_id")
            if rid not in pending:
                continue
            pending.discard(rid)
            if raw["type"] == "response_error":
                err = raw.get("error", {})
                errors[rid] = err.get("message", err)
        if errors:
            msgs = "; ".join(f"req {rid}: {m}" for rid, m in errors.items())
            raise RuntimeError(f"Hrana batch execute failed: {msgs}")
        if pending:
            raise RuntimeError(
                f"Hrana: no response for {len(pending)} of {len(rids)} execute requests")
        _perf_log.debug("execute_many %d stmts %.3fs", len(statements), time.perf_counter() - t0)

    def execute(self, sql: str, params: tuple = ()):
        result = self._execute_stmt(sql, params, want_rows=False)
        rowcount = result.get("affected_row_count", 0)
        lastid = result.get("last_insert_rowid")
        if lastid is not None:
            lastid = int(lastid)
        return (rowcount, lastid)

    def begin(self):
        self._execute_stmt("BEGIN", (), want_rows=False)
        self._in_txn = True

    def commit(self):
        if not self._in_txn:
            return
        self._in_txn = False
        self._execute_stmt("COMMIT", (), want_rows=False)

    def rollback(self):
        if not self._in_txn:
            self._in_txn = False
            return
        self._in_txn = False
        try:
            self._execute_stmt("ROLLBACK", (), want_rows=False)
        except Exception:
            pass

    def get_table_names(self) -> List[str]:
        rows = self.query(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '\\_%' ESCAPE '\\' "
            "ORDER BY name")
        return [r["name"] for r in rows]

    def discover_fields(self, table_name: str, limit: int = 50) -> List[str]:
        rows = self.query(
            f'SELECT data FROM "{table_name}" LIMIT ?', (limit,))
        fields = set()
        for r in rows:
            try:
                obj = json.loads(r["data"]) if isinstance(r["data"], str) else r["data"]
                if isinstance(obj, dict):
                    fields.update(obj.keys())
            except (json.JSONDecodeError, TypeError):
                pass
        return sorted(f for f in fields if not f.startswith("_"))

class FirebirdAdapter:
    """Adapter for Firebird 3.0+ via the fdb driver.

    Tables are created with an explicit ``rowid`` identity column so that
    existing SQL (``SELECT rowid, data FROM ...``, ``WHERE rowid = ?``)
    works without modification.
    """

    def __init__(self, host: str = "localhost", port: int = 3050,
                 db: str = "", user: str = "sysdba", pwd: str = "masterkey"):
        self.host = host
        self.port = port
        self.db = db
        self.db_path = db          # used by runner for db_key
        self.user = user
        self.pwd = pwd
        self.conn = None
        self._in_txn = False
        self._fb_major = 5  # default; updated on connect
        self._use_identity = True  # try IDENTITY syntax first

    @staticmethod
    def _find_fbclient() -> Optional[str]:
        """Locate a 64-bit fbclient.dll from Firebird install directories."""
        import struct
        if struct.calcsize("P") * 8 != 64:
            return None  # only needed for 64-bit Python
        base = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"),
                            "Firebird")
        if not os.path.isdir(base):
            return None
        # Prefer newest version
        for subdir in sorted(os.listdir(base), reverse=True):
            candidate = os.path.join(base, subdir, "fbclient.dll")
            if os.path.isfile(candidate):
                return candidate
        return None

    def connect(self):
        try:
            import fdb
        except ImportError:
            raise RuntimeError(
                "fdb package required for Firebird. Install with: pip install fdb")
        # Avoid the full driver timeout when the remote host is unreachable.
        is_local_host = not self.host or self.host in ("localhost", "127.0.0.1")
        if not is_local_host:
            import socket
            try:
                with socket.create_connection((self.host, self.port), timeout=0.75):
                    pass
            except (OSError, TimeoutError) as exc:
                raise ConnectionError(
                    f"Firebird server unreachable ({self.host}:{self.port})"
                ) from exc
        fb_lib = os.environ.get("FIREBIRD_CLIENT") or self._find_fbclient()
        if fb_lib and not getattr(fdb, '_fbnocode_loaded', False):
            fdb.load_api(fb_lib)
            fdb._fbnocode_loaded = True
        # Resolve relative paths to prevent .fdb landing in System32
        # (Firebird service cwd). For local connections, expand to absolute.
        is_local = is_local_host
        if is_local and self.db and not os.path.isabs(self.db):
            default_dir = os.path.join(os.path.expanduser("~"),
                                       ".dbnocode-data")
            os.makedirs(default_dir, exist_ok=True)
            self.db = os.path.join(default_dir, self.db)
            self.db_path = self.db
        import threading
        result = [None, None]  # [conn, error]

        def _try_connect():
            try:
                result[0] = fdb.connect(
                    host=self.host, port=self.port, database=self.db,
                    user=self.user, password=self.pwd, charset="UTF8")
            except fdb.fbcore.DatabaseError as e:
                if "-902" in str(e):
                    try:
                        if is_local:
                            db_dir = os.path.dirname(self.db)
                            if db_dir:
                                os.makedirs(db_dir, exist_ok=True)
                        result[0] = fdb.create_database(
                            host=self.host, port=self.port, database=self.db,
                            user=self.user, password=self.pwd, charset="UTF8",
                            page_size=16384)
                    except Exception as e2:
                        result[1] = e2
                else:
                    result[1] = e
            except Exception as e:
                result[1] = e

        t = threading.Thread(target=_try_connect, daemon=True)
        t.start()
        t.join(timeout=10)
        if t.is_alive():
            raise ConnectionError(
                f"Firebird connection timed out after 10s ({self.host}:{self.port})")
        if result[1]:
            raise result[1]
        self.conn = result[0]
        # Detect server major version for DDL compatibility
        try:
            ver = getattr(self.conn, 'server_version', '') or ''
            # server_version format: "WI-V5.0.1.1234 Firebird 5.0" or similar
            import re
            vm = re.search(r'(\d+)\.', ver)
            if vm:
                self._fb_major = int(vm.group(1))
        except Exception:
            pass

    def disconnect(self):
        if self.conn:
            try:
                if self._in_txn:
                    self.conn.rollback()
                    self._in_txn = False
            except Exception:
                pass
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None

    def _rewrite_sql(self, sql: str) -> str:
        """Translate SQLite-isms to Firebird dialect."""
        import re
        stripped = sql.strip()
        upper = stripped.upper()

        # CREATE TABLE IF NOT EXISTS "name" (data TEXT)
        # → check existence, create with rowid identity column
        if upper.startswith("CREATE TABLE IF NOT EXISTS"):
            return self._rewrite_create_table(stripped)

        # Quote column names: unquoted data/rowid → "data"/"rowid"
        # so they match the lowercase quoted columns in the table.
        # Use word-boundary matching to avoid mangling table names or
        # JSON content.  Skip if already quoted.
        sql = re.sub(r'(?<!")(?<!\w)rowid(?!"|\w)', '"rowid"', sql,
                     flags=re.IGNORECASE)
        sql = re.sub(r'(?<!")(?<!\w)data(?!"|\w)', '"data"', sql,
                     flags=re.IGNORECASE)

        return sql

    def _rewrite_create_table(self, sql: str) -> str:
        """Rewrite CREATE TABLE for Firebird column types.

        The fdb driver uses legacy wire protocol that doesn't support
        IF NOT EXISTS or newer DDL syntax. Use plain CREATE TABLE;
        caller catches -607 (table exists).
        """
        import re
        m = re.match(
            r'CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+"([^"]+)"\s*\((.+)\)',
            sql, re.IGNORECASE | re.DOTALL)
        if not m:
            return sql
        table_name = m.group(1)
        # Try IDENTITY first (Firebird 3+); fallback column def stored
        # for retry on syntax error (fdb may not support IDENTITY syntax)
        if self._use_identity:
            cols = ('"rowid" INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, '
                    '"data" BLOB SUB_TYPE TEXT CHARACTER SET UTF8')
        else:
            cols = ('"rowid" INTEGER NOT NULL PRIMARY KEY, '
                    '"data" BLOB SUB_TYPE TEXT CHARACTER SET UTF8')
        return f'CREATE TABLE "{table_name}" ({cols})'

    def _is_conn_dead(self, exc) -> bool:
        """Check if exception indicates a dead connection."""
        s = str(exc)
        return any(k in s for k in ("-902", "connection", "writing data",
                                     "reading data", "shutdown"))

    def _reconnect(self):
        """Close stale connection and reconnect."""
        try:
            if self.conn:
                self.conn.close()
        except Exception:
            pass
        self.conn = None
        self.connect()

    def query(self, sql: str, params: tuple = ()) -> List[Dict]:
        if not self.conn:
            self.connect()
        sql = self._rewrite_sql(sql)
        for attempt in range(2):
            cur = self.conn.cursor()
            try:
                cur.execute(sql, params)
                if not cur.description:
                    cur.close()
                    return []
                cols = [d[0].lower() for d in cur.description]
                rows = []
                for row in cur.fetchall():
                    decoded = []
                    for v in row:
                        if hasattr(v, 'read'):
                            v = v.read()
                        if isinstance(v, bytes):
                            v = v.decode('utf-8', errors='replace')
                        decoded.append(v)
                    rows.append(dict(zip(cols, decoded)))
                cur.close()
                return rows
            except Exception as e:
                try:
                    cur.close()
                except Exception:
                    pass
                if attempt == 0 and not self._in_txn and self._is_conn_dead(e):
                    self._reconnect()
                    continue
                raise
        return []

    def query_many(self, queries) -> List[List[Dict]]:
        """Execute multiple SELECT queries in a single round-trip.

        For queries with identical column structure (e.g. all 'SELECT rowid,
        data FROM ...'), uses UNION ALL to batch into one query. Otherwise
        falls back to sequential execution with cursor reuse.
        """
        if not self.conn:
            self.connect()
        try:
            return self._query_many_inner(queries)
        except Exception as e:
            if not self._in_txn and self._is_conn_dead(e):
                self._reconnect()
                return self._query_many_inner(queries)
            raise

    def _query_many_inner(self, queries) -> List[List[Dict]]:
        # Optimization: if all queries select same columns (rowid, data),
        # batch via UNION ALL with a _src tag column — single round-trip
        can_union = True
        table_names = []
        for sql, params in queries:
            if params:
                can_union = False
                break
            import re
            m = re.match(
                r'SELECT\s+"?rowid"?\s*,\s*"?data"?\s+FROM\s+"([^"]+)"',
                sql.strip(), re.IGNORECASE)
            if not m:
                can_union = False
                break
            table_names.append(m.group(1))

        if can_union and table_names:
            parts = []
            for t in table_names:
                parts.append(
                    f"SELECT '{t}' AS \"_src\", \"rowid\", \"data\" "
                    f"FROM \"{t}\"")
            union_sql = " UNION ALL ".join(parts)
            cur = self.conn.cursor()
            try:
                cur.execute(union_sql)
                # Split results by _src
                by_table = {t: [] for t in table_names}
                fetched = 0
                for row in cur.fetchall():
                    fetched += 1
                    src = row[0]
                    rid = row[1]
                    data = row[2]
                    if hasattr(data, 'read'):
                        data = data.read()
                    if isinstance(src, bytes):
                        src = src.decode('utf-8', errors='replace')
                    if isinstance(data, bytes):
                        data = data.decode('utf-8', errors='replace')
                    # Firebird types a UNION's string literal as CHAR(n) where
                    # n is the widest branch, so 'item' comes back as
                    # 'item     '. Without stripping, only a table whose name
                    # is already the longest would ever match and every other
                    # lookup table silently loaded as empty.
                    if isinstance(src, str):
                        src = src.strip()
                    if src in by_table:
                        by_table[src].append({"rowid": rid, "data": data})
                if sum(len(v) for v in by_table.values()) < fetched:
                    # Unmatched tags — never drop rows silently, use the
                    # sequential path instead.
                    raise ValueError("lookup batch returned unmatched _src tags")
                return [by_table[t] for t in table_names]
            except Exception:
                pass  # fall through to sequential
            finally:
                cur.close()

        # Fallback: sequential with cursor reuse
        results = []
        cur = self.conn.cursor()
        try:
            for sql, params in queries:
                sql = self._rewrite_sql(sql)
                try:
                    cur.execute(sql, params)
                    if not cur.description:
                        results.append([])
                        continue
                    cols = [d[0].lower() for d in cur.description]
                    rows = []
                    for row in cur.fetchall():
                        decoded = []
                        for v in row:
                            if hasattr(v, 'read'):
                                v = v.read()
                            if isinstance(v, bytes):
                                v = v.decode('utf-8', errors='replace')
                            decoded.append(v)
                        rows.append(dict(zip(cols, decoded)))
                    results.append(rows)
                except Exception:
                    results.append([])
        finally:
            cur.close()
        return results

    def _ensure_rowid_gen(self, table_name: str):
        """Create sequence + trigger for auto-increment rowid if missing."""
        gen_name = f"gen_{table_name}_id"
        cur = self.conn.cursor()
        try:
            cur.execute(f'CREATE SEQUENCE "{gen_name}"')
            if not self._in_txn:
                self.conn.commit()
        except Exception:
            pass  # already exists
        try:
            cur.execute(
                f'CREATE TRIGGER "trg_{table_name}_bi" '
                f'FOR "{table_name}" ACTIVE BEFORE INSERT '
                f'AS BEGIN '
                f'IF (NEW."rowid" IS NULL) THEN '
                f'NEW."rowid" = NEXT VALUE FOR "{gen_name}"; '
                f'END')
            if not self._in_txn:
                self.conn.commit()
        except Exception:
            pass  # already exists
        finally:
            cur.close()

    def execute(self, sql: str, params: tuple = ()):
        if not self.conn:
            self.connect()
        sql = self._rewrite_sql(sql)
        upper = sql.strip().upper()

        for attempt in range(2):
            cur = self.conn.cursor()
            try:
                lastrowid = None
                if upper.startswith("CREATE TABLE"):
                    try:
                        cur.execute(sql, params)
                    except Exception as e:
                        err_str = str(e)
                        if "-607" in err_str:
                            import re
                            tm = re.search(r'"([^"]+)"', sql)
                            tname = tm.group(1) if tm else "unknown"
                            self._ensure_rowid_gen(tname)
                            cur.close()
                            return 0, None
                        if "-104" in err_str and self._use_identity:
                            self._use_identity = False
                            import re
                            tm = re.search(r'"([^"]+)"', sql)
                            tname = tm.group(1) if tm else "unknown"
                            fallback = sql.replace(
                                "GENERATED BY DEFAULT AS IDENTITY ", "")
                            cur.close()
                            cur = self.conn.cursor()
                            cur.execute(fallback, params)
                            if not self._in_txn:
                                self.conn.commit()
                            self._ensure_rowid_gen(tname)
                        else:
                            raise
                elif upper.startswith("INSERT") and "RETURNING" not in upper:
                    sql_ret = sql.rstrip().rstrip(";") + ' RETURNING "rowid"'
                    cur.execute(sql_ret, params)
                    row = cur.fetchone()
                    if row:
                        lastrowid = row[0]
                else:
                    cur.execute(sql, params)
                if not self._in_txn:
                    self.conn.commit()
                rc = cur.rowcount
                cur.close()
                return rc, lastrowid
            except Exception as e:
                try:
                    cur.close()
                except Exception:
                    pass
                if attempt == 0 and not self._in_txn and self._is_conn_dead(e):
                    self._reconnect()
                    continue
                raise
        return 0, None

    def execute_many(self, stmts):
        """Execute multiple statements in a single transaction."""
        if not self.conn:
            self.connect()
        was_in_txn = self._in_txn
        self._in_txn = True  # suppress per-statement commits
        try:
            for sql, params in stmts:
                self.execute(sql, params)
            if not was_in_txn:
                self.conn.commit()
        except Exception:
            if not was_in_txn:
                try:
                    self.conn.rollback()
                except Exception:
                    pass
            raise
        finally:
            self._in_txn = was_in_txn

    def begin(self):
        if not self.conn:
            self.connect()
        if not self._in_txn:
            self._in_txn = True
            # fdb auto-starts transactions; we just suppress per-execute commit

    def commit(self):
        if self.conn:
            self.conn.commit()
        self._in_txn = False

    def rollback(self):
        if self.conn:
            self.conn.rollback()
        self._in_txn = False

    def get_table_names(self) -> List[str]:
        rows = self.query(
            "SELECT TRIM(RDB$RELATION_NAME) AS name FROM RDB$RELATIONS "
            "WHERE RDB$SYSTEM_FLAG = 0 AND RDB$RELATION_TYPE = 0 "
            "AND RDB$RELATION_NAME NOT STARTING WITH '_' "
            "ORDER BY RDB$RELATION_NAME")
        return [r["name"] for r in rows]

    def discover_fields(self, table_name: str, limit: int = 50) -> List[str]:
        rows = self.query(
            f'SELECT FIRST {int(limit)} "data" FROM "{table_name}"')
        fields = set()
        for r in rows:
            try:
                raw = r.get("data", "")
                if hasattr(raw, "read"):
                    raw = raw.read()
                if isinstance(raw, bytes):
                    raw = raw.decode('utf-8', errors='replace')
                obj = json.loads(raw) if isinstance(raw, str) else raw
                if isinstance(obj, dict):
                    fields.update(obj.keys())
            except (json.JSONDecodeError, TypeError):
                pass
        return sorted(f for f in fields if not f.startswith("_"))


class FirebirdDocStoreAdapter:
    """Firebird document-store adapter wrapping :class:`docstore.DocStore`.

    Presents the same adapter interface as :class:`FirebirdAdapter`
    (``query``/``execute``/``begin``/``commit``/``rollback``/
    ``get_table_names``/``discover_fields``) but stores each document as one
    JSON row in ``NC_DOC`` with flattened scalar leaves in ``NC_IDX``.

    Intended for master/detail/sub-detail document entities (PO, GRN, invoice,
    ...) where deep nesting makes flat tables awkward.  All entities share the
    same two physical tables; ``ENTITY`` column separates document types.

    Constructor signature matches :class:`FirebirdAdapter` for drop-in use:

        adapter = FirebirdDocStoreAdapter(host="localhost", port=3050,
                                          db="mydb.fdb", user="sysdba",
                                          pwd="masterkey")
    """

    def __init__(self, host: str = "localhost", port: int = 3050,
                 db: str = "", user: str = "sysdba", pwd: str = "masterkey"):
        self.host = host
        self.port = port
        self.db = db
        self.db_path = db
        self.user = user
        self.pwd = pwd
        self._in_txn = False
        self._store = None
        self._dsn = self._build_dsn(host, port, db)

    @staticmethod
    def _build_dsn(host: str, port: int, db: str) -> str:
        """Build a firebird-driver DSN from host/port/db."""
        if not db:
            return db
        # Already a full DSN (contains ":/")
        if ":/ " in db or ":///" in db or ":" in db.split("/")[0]:
            return db
        host = host or "localhost"
        if port == 3050:
            return f"{host}:{db}"
        return f"{host}/{port}:{db}"

    # -- connection ---------------------------------------------------------

    def connect(self):
        from docstore import DocStore  # lazy import to avoid hard dependency
        self._store = DocStore(self._dsn, user=self.user, password=self.pwd)
        self._store.create_schema()  # idempotent — ensures NC_DOC/NC_IDX exist
        self._in_txn = False

    def disconnect(self):
        if self._store:
            try:
                self._store.close()
            except Exception:
                pass
            self._store = None
        self._in_txn = False

    def close(self):
        """Alias for disconnect() — called by server.py's finally block."""
        self.disconnect()

    @property
    def con(self):
        return self._store.con if self._store else None

    # -- SQL-ish helpers ----------------------------------------------------

    @staticmethod
    def _parse_table(sql: str) -> Optional[str]:
        import re
        m = re.search(r'"([^"]+)"', sql)
        return m.group(1) if m else None

    @staticmethod
    def _parse_rowid(sql: str, params: tuple) -> Optional[int]:
        """Extract the rowid value from ``WHERE rowid = ?``.

        Counts how many ``?`` placeholders precede the ``rowid = ?`` marker to
        pick the correct positional parameter (e.g. for UPDATE ... SET data = ?
        WHERE rowid = ?, the rowid is at index 1, not 0).
        """
        import re
        m = re.search(r'rowid\s*=\s*\?', sql, re.IGNORECASE)
        if m and params:
            # Count ? marks before the match position to find the right index.
            idx = sql[:m.start()].count("?")
            try:
                return int(params[idx])
            except (ValueError, TypeError, IndexError):
                pass
        return None

    # -- query --------------------------------------------------------------

    def query(self, sql: str, params: tuple = ()) -> List[Dict]:
        if not self._store:
            self.connect()
        upper = sql.strip().upper()
        table = self._parse_table(sql)
        if not table:
            return []

        if upper.startswith("SELECT"):
            # SELECT rowid, data FROM "table" [WHERE rowid = ?]
            if "WHERE" in upper and "ROWID" in upper:
                doc_id = self._parse_rowid(sql, params)
                if doc_id is None:
                    return []
                loaded = self._store.load(doc_id)
                if not loaded:
                    return []
                return [{"rowid": loaded["id"],
                         "data": json.dumps(loaded["data"])}]
            else:
                # All docs of this entity
                ids = self._store.find(table, [], limit=10000)
                result = []
                for doc_id in ids:
                    loaded = self._store.load(doc_id)
                    if loaded:
                        result.append({
                            "rowid": loaded["id"],
                            "data": json.dumps(loaded["data"]),
                        })
                return result
        return []

    # -- execute ------------------------------------------------------------

    def execute(self, sql: str, params: tuple = ()):
        if not self._store:
            self.connect()
        upper = sql.strip().upper()
        table = self._parse_table(sql)

        if upper.startswith("CREATE TABLE"):
            # DocStore uses shared NC_DOC/NC_IDX — nothing to create per table.
            if not self._in_txn:
                self._store.con.commit()
            return 0, None

        if upper.startswith("INSERT"):
            # INSERT INTO "table" (data) VALUES (?)
            doc = json.loads(params[0]) if params and params[0] else {}
            doc_id, ver = self._store.save(
                table, doc, commit=not self._in_txn)
            return 1, doc_id

        if upper.startswith("UPDATE"):
            # UPDATE "table" SET data = ? WHERE rowid = ?
            doc_id = self._parse_rowid(sql, params)
            data_str = params[0] if params and len(params) > 0 else "{}"
            doc = json.loads(data_str) if isinstance(data_str, str) else {}
            if doc_id is not None:
                loaded = self._store.load(doc_id)
                ver = loaded["ver"] if loaded else None
                try:
                    new_id, new_ver = self._store.save(
                        table, doc, doc_id=doc_id, ver=ver,
                        commit=not self._in_txn)
                    return 1, new_id
                except ConcurrencyError:
                    return 0, None
            return 0, None

        if upper.startswith("DELETE"):
            if "WHERE" in upper and "ROWID" in upper:
                doc_id = self._parse_rowid(sql, params)
                if doc_id is not None:
                    self._store.delete(doc_id, commit=not self._in_txn)
                    return 1, None
            return 0, None

        return 0, None

    # -- batch / transactions ----------------------------------------------

    def execute_many(self, stmts):
        if not self._store:
            self.connect()
        was_in_txn = self._in_txn
        self._in_txn = True
        try:
            for sql, params in stmts:
                self.execute(sql, params)
            if not was_in_txn:
                self._store.con.commit()
        except Exception:
            if not was_in_txn:
                try:
                    self._store.con.rollback()
                except Exception:
                    pass
            raise
        finally:
            self._in_txn = was_in_txn

    def begin(self):
        if not self._store:
            self.connect()
        self._in_txn = True

    def commit(self):
        if self._store:
            self._store.con.commit()
        self._in_txn = False

    def rollback(self):
        if self._store:
            self._store.con.rollback()
        self._in_txn = False

    # -- metadata -----------------------------------------------------------

    def get_table_names(self) -> List[str]:
        if not self._store:
            self.connect()
        # Distinct entities stored in NC_DOC
        try:
            cur = self._store.con.cursor()
            cur.execute("SELECT DISTINCT ENTITY FROM NC_DOC ORDER BY ENTITY")
            rows = cur.fetchall()
            cur.close()
            return [r[0] for r in rows]
        except Exception:
            return []

    def discover_fields(self, table_name: str, limit: int = 50) -> List[str]:
        if not self._store:
            self.connect()
        from docstore import REGISTRY
        paths = REGISTRY.get(table_name)
        if paths:
            return sorted(p for p in paths if p is not None)
        # Fallback: discover from sample documents
        try:
            ids = self._store.find(table_name, [], limit=limit)
            fields = set()
            for doc_id in ids:
                loaded = self._store.load(doc_id)
                if loaded and isinstance(loaded.get("data"), dict):
                    fields.update(loaded["data"].keys())
            return sorted(f for f in fields if not f.startswith("_"))
        except Exception:
            return []


class PostgreSQLAdapter:
    supports_json_like = True

    def __init__(self, host: str, port: int, db: str, user: str, pwd: str):
        self.host = host; self.port = port; self.db = db; self.user = user; self.pwd = pwd
        self.conn = None
        self._in_txn = False

    def connect(self):
        try: import psycopg2
        except ImportError: raise RuntimeError("psycopg2 required for PostgreSQL")
        self.conn = psycopg2.connect(host=self.host, port=self.port, dbname=self.db, user=self.user, password=self.pwd)

    def disconnect(self):
        if self.conn: self.conn.close()

    @staticmethod
    def _pg_sql(sql: str) -> str:
        """Translate dbnocode's ``?`` placeholders to psycopg2 ``%s``.

        Only placeholders outside single-quoted literals are rewritten, so a
        JSON document containing ``?`` is left alone.
        """
        out = []
        in_str = False
        i = 0
        while i < len(sql):
            ch = sql[i]
            if ch == "'":
                if in_str and i + 1 < len(sql) and sql[i + 1] == "'":
                    out.append("''")
                    i += 2
                    continue
                in_str = not in_str
                out.append(ch)
            elif ch == "?" and not in_str:
                out.append("%s")
            else:
                out.append(ch)
            i += 1
        return "".join(out)

    @staticmethod
    def _doc_ddl(sql: str) -> str:
        """Document tables need an auto-numbered ``rowid`` on PostgreSQL."""
        import re as _re
        m = _re.match(
            r'\s*CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?("[^"]+")'
            r'\s*\(\s*data\s+TEXT\s*\)\s*$', sql, _re.IGNORECASE)
        if m:
            return (f'CREATE TABLE IF NOT EXISTS {m.group(1)} '
                    '("rowid" BIGSERIAL PRIMARY KEY, "data" TEXT)')
        return sql

    def query(self, sql: str, params: tuple = ()) -> List[Dict]:
        if not self.conn: self.connect()
        cur = self.conn.cursor()
        try:
            cur.execute(self._pg_sql(sql), params)
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
        except Exception:
            # psycopg2 leaves the transaction aborted after ANY failed
            # statement; without this rollback every following query in the
            # same post ("current transaction is aborted") fails too.
            try:
                self.conn.rollback()
            except Exception:
                pass
            self._in_txn = False
            raise
        finally:
            cur.close()

    def execute(self, sql: str, params: tuple = ()):
        if not self.conn: self.connect()
        sql = self._doc_ddl(sql)
        translated = self._pg_sql(sql)
        lastid = None
        stripped = translated.lstrip().upper()
        insert_doc = (stripped.startswith("INSERT")
                      and "RETURNING" not in stripped)
        if insert_doc:
            translated = translated.rstrip().rstrip(";") + " RETURNING rowid"
        cur = self.conn.cursor()
        try:
            cur.execute(translated, params)
            if insert_doc:
                row = cur.fetchone()
                lastid = row[0] if row else None
            if not self._in_txn:
                self.conn.commit()
            return cur.rowcount, lastid
        except Exception:
            try:
                self.conn.rollback()
            except Exception:
                pass
            self._in_txn = False
            raise
        finally:
            cur.close()

    def begin(self):
        if not self.conn: self.connect()
        if not self._in_txn:
            self._in_txn = True
            # psycopg2 is implicitly in a transaction after connect; we
            # just suppress per-execute commit until commit()/rollback().

    def commit(self):
        if self.conn:
            self.conn.commit()
        self._in_txn = False

    def rollback(self):
        if self.conn:
            self.conn.rollback()
        self._in_txn = False

    def get_table_names(self) -> List[str]:
        rows = self.query(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' "
            "AND tablename NOT LIKE '\\_%' ORDER BY tablename")
        return [r["tablename"] for r in rows]

    def discover_fields(self, table_name: str, limit: int = 50) -> List[str]:
        rows = self.query(
            f'SELECT data FROM "{table_name}" LIMIT %s', (limit,))
        fields = set()
        for r in rows:
            try:
                obj = json.loads(r["data"]) if isinstance(r["data"], str) else r["data"]
                if isinstance(obj, dict):
                    fields.update(obj.keys())
            except (json.JSONDecodeError, TypeError):
                pass
        return sorted(f for f in fields if not f.startswith("_"))


# ---------------------------------------------------------------------------
# PyroDB (HTTP JSON document database)
# ---------------------------------------------------------------------------

class PyroDBError(RuntimeError):
    """A PyroDB HTTP request failed or returned an unexpected status."""


class PyroDBUnsupportedSQL(RuntimeError):
    """A SQL shape the PyroDB adapter does not translate (phase 1)."""


_PYRO_SAFE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_PYRO_META = "_pyro_tables"
_PYRO_RESERVED = ("id", "created", "updated")
# Restoring an explicit rowid works by burning the id gap with throwaway
# records; refuse absurd gaps instead of hammering the server.
_PYRO_MAX_ID_GAP = 20000


def _pyro_jsonable(value):
    """Make a bound parameter JSON-safe (dates become ISO strings)."""
    if isinstance(value, (datetime, date, dtime)):
        return value.isoformat()
    return value


class PyroDBAdapter:
    # PyroDB translates a small SQL subset; ``"data" LIKE ?`` is not in it.
    supports_json_like = False
    """Adapter for the PyroDB-Go HTTP API (a JSON document database).

    PyroDB has no SQL endpoint, so this adapter translates the narrow SQL
    surface dbnocode emits into REST calls:

      dbnocode table                  PyroDB
      ------------------------------  -----------------------------------
      table                           collection
      rowid                           record id
      doc table "data" column         {"doc": "<json text>"}
      column table row                record with those fields at top level

    A document is stored as a JSON *string* under ``doc`` on purpose: PyroDB's
    PATCH deep-merges objects, while a scalar assignment replaces the whole
    document (which is what ``UPDATE ... SET data = ?`` means), and it keeps
    user fields named ``id``/``created``/``updated`` from colliding with
    PyroDB metadata.

    Table names that PyroDB cannot use as identifiers (spaces, Thai, CJK...)
    are aliased to ``t_<sha1>`` and the mapping/mode/columns are kept in the
    ``_pyro_tables`` collection, so restarts and backups stay consistent.

    Transactions use PyroDB's database-wide transaction sessions: one SQLite
    transaction spans every collection in the database, so a multi-table
    posting is atomic and reads inside it see its own writes. ``begin()`` opens
    a session (``X-Pyro-Tx`` header on every following request), ``commit()``
    and ``rollback()`` finish it.

    Configuration:

      DATASOURCE "shop" ADAPTER "pyrodb"   + PYRODB_URL / PYRODB_DB env vars
      company profile: {"adapter": "pyrodb",
                        "db_url": "http://host:8080",
                        "db_name": "shop"}
    """

    _SELECT_RE = re.compile(
        r'^\s*SELECT\s+(?P<cols>.+?)\s+FROM\s+'
        r'(?P<table>"[^"]+"|[A-Za-z_][\w]*)(?P<rest>.*)$', re.I | re.S)
    _INSERT_RE = re.compile(
        r'^\s*INSERT\s+INTO\s+(?P<table>"[^"]+"|[A-Za-z_][\w]*)\s*'
        r'\((?P<cols>.*?)\)\s*VALUES\s*\((?P<vals>.*?)\)\s*$', re.I | re.S)
    _UPDATE_RE = re.compile(
        r'^\s*UPDATE\s+(?P<table>"[^"]+"|[A-Za-z_][\w]*)\s+SET\s+'
        r'(?P<sets>.*?)\s+WHERE\s+(?P<where>.*?)\s*$', re.I | re.S)
    _DELETE_RE = re.compile(
        r'^\s*DELETE\s+FROM\s+(?P<table>"[^"]+"|[A-Za-z_][\w]*)'
        r'(?:\s+WHERE\s+(?P<where>.*?))?\s*$', re.I | re.S)
    _CREATE_RE = re.compile(
        r'^\s*CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?'
        r'(?P<table>"[^"]+"|[A-Za-z_][\w]*)\s*\((?P<body>.*)\)\s*$',
        re.I | re.S)
    _DROP_RE = re.compile(
        r'^\s*DROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?'
        r'(?P<table>"[^"]+"|[A-Za-z_][\w]*)\s*$', re.I | re.S)

    def __init__(self, base_url: str = "http://127.0.0.1:8080",
                 db_name: str = "app", timeout: float = 30.0,
                 api_key: str = ""):
        self._config_error: Optional[Exception] = None
        raw = (base_url or "").strip()
        if raw.startswith("pyrodb://"):
            raw = "http://" + raw[len("pyrodb://"):]
        # dbnocode's remote companies are normally ws:// (Hrana). PyroDB speaks
        # plain HTTP REST on the same host:port, so accept a ws://-style URL as
        # an alias instead of failing for people used to the ws convention.
        if raw.startswith("ws://"):
            raw = "http://" + raw[len("ws://"):]
        elif raw.startswith("wss://"):
            raw = "https://" + raw[len("wss://"):]
        raw = raw.rstrip("/") or "http://127.0.0.1:8080"
        parsed = urllib.parse.urlparse(raw)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            self._config_error = ValueError(
                f"invalid PyroDB URL {base_url!r}: want http://host:port")
            parsed = urllib.parse.urlparse("http://127.0.0.1:8080")
        self.base_url = raw
        self._scheme = parsed.scheme
        self._host = parsed.hostname
        self._port = parsed.port or (443 if parsed.scheme == "https" else 80)
        self._prefix = parsed.path.rstrip("/")
        self._timeout = float(timeout)
        self._api_key = str(api_key or os.environ.get("PYRODB_API_KEY", ""))
        self.db_name = str(db_name or "app").strip()
        if not _PYRO_SAFE.match(self.db_name):
            self._config_error = self._config_error or ValueError(
                f"invalid PyroDB database name {self.db_name!r}: use letters, "
                "digits and underscore, not starting with a digit")
        self.db_path = f"{self.base_url}/{self.db_name}"
        self._conn: Optional[http.client.HTTPConnection] = None
        self._connected = False
        self._collections: set = set()
        self._meta: Dict[str, Dict[str, Any]] = {}      # alias -> meta
        self._by_name: Dict[str, Dict[str, Any]] = {}   # name  -> meta
        self._max_id: Dict[str, int] = {}
        self._in_txn = False
        self._tx_id: Optional[str] = None

    # -- display -----------------------------------------------------------
    @property
    def name(self) -> str:
        return self.db_path

    # -- connection --------------------------------------------------------
    def connect(self):
        if self._connected:
            return
        if self._config_error:
            raise self._config_error
        try:
            self._ensure_database()
            self._load_meta(force=True)
        except Exception:
            self._close_conn()
            raise
        self._connected = True

    def disconnect(self):
        self._finish_tx(commit=False, silent=True)
        self._close_conn()
        self._connected = False
        self._meta.clear()
        self._by_name.clear()
        self._collections.clear()
        self._max_id.clear()
        self._tx_id = None

    def close(self):
        """Alias for disconnect() — server.py's finally block calls this."""
        self.disconnect()

    def _close_conn(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def _ensure_connected(self):
        if not self._connected:
            self.connect()

    def _open_conn(self):
        cls = (http.client.HTTPSConnection if self._scheme == "https"
               else http.client.HTTPConnection)
        self._conn = cls(self._host, self._port, timeout=self._timeout)

    # -- HTTP --------------------------------------------------------------
    def _db_path(self, suffix: str = "") -> str:
        return f"{self._prefix}/api/databases/{urllib.parse.quote(self.db_name)}{suffix}"

    def _coll_path(self, alias: str) -> str:
        return self._db_path(f"/collections/{urllib.parse.quote(alias)}")

    def _request(self, method: str, path: str, body: Any = None):
        data = None
        headers = {"Accept": "application/json"}
        if self._api_key:
            headers["X-API-Key"] = self._api_key
        if self._tx_id:
            headers["X-Pyro-Tx"] = self._tx_id
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        last_exc = None
        for _ in (0, 1):
            try:
                if self._conn is None:
                    self._open_conn()
                assert self._conn is not None
                self._conn.request(method, path, body=data, headers=headers)
                resp = self._conn.getresponse()
                raw = resp.read()
                try:
                    payload = json.loads(raw.decode("utf-8")) if raw else None
                except (UnicodeDecodeError, json.JSONDecodeError):
                    payload = raw.decode("utf-8", errors="replace")
                return resp.status, payload
            except (http.client.HTTPException, OSError) as exc:
                last_exc = exc
                self._close_conn()
        raise PyroDBError(
            f"PyroDB request failed: {method} {path}: {last_exc}")

    @staticmethod
    def _error_message(payload: Any) -> str:
        if isinstance(payload, dict):
            err = payload.get("error")
            if isinstance(err, dict) and err.get("message"):
                return str(err["message"])
            return json.dumps(payload, ensure_ascii=False)
        return str(payload or "")

    def _fail(self, status: int, payload: Any, action: str):
        raise PyroDBError(
            f"{action} failed (HTTP {status}): {self._error_message(payload)}")

    def _ensure_database(self):
        status, payload = self._request(
            "POST", f"{self._prefix}/api/databases", {"name": self.db_name})
        if status not in (201, 409):
            self._fail(status, payload, f"create database {self.db_name!r}")

    # -- transactions ------------------------------------------------------
    def begin(self):
        """Open a database-wide transaction (one SQLite transaction spanning
        every collection). Nested begins are ignored, like the other adapters."""
        self._ensure_connected()
        if self._tx_id:
            self._in_txn = True
            return
        status, payload = self._request("POST", self._db_path("/tx"))
        if status != 201:
            self._fail(status, payload, "begin transaction")
        tx_id = (payload or {}).get("tx")
        if not tx_id:
            raise PyroDBError("begin transaction: response has no tx id")
        self._tx_id = str(tx_id)
        self._in_txn = True

    def commit(self):
        self._finish_tx(commit=True)

    def rollback(self):
        # Rollback is also called from error paths; never mask the original
        # exception if the session already expired or the server went away.
        self._finish_tx(commit=False, silent=True)

    def _finish_tx(self, commit: bool, silent: bool = False):
        tx_id = self._tx_id
        self._tx_id = None
        self._in_txn = False
        if not tx_id:
            return
        action = "commit" if commit else "rollback"
        try:
            status, payload = self._request(
                "POST", self._db_path(f"/tx/{tx_id}/{action}"))
            if status != 200 and not silent:
                self._fail(status, payload, f"{action} transaction")
            if not commit:
                # Rolled-back inserts/deletes invalidate the MAX(rowid) cache.
                self._max_id.clear()
        except Exception:
            self._max_id.clear()
            if not silent:
                raise

    # -- metadata (table alias / mode / columns) ---------------------------
    def _load_meta(self, force: bool = False):
        if self._connected and not force:
            return
        self._refresh_collections()
        if _PYRO_META not in self._collections:
            status, payload = self._request(
                "POST", self._db_path("/collections"), {"name": _PYRO_META})
            if status != 201:
                self._fail(status, payload, "create metadata collection")
            self._collections.add(_PYRO_META)
        self._meta.clear()
        self._by_name.clear()
        for rec in self._all_records(_PYRO_META):
            meta = self._strip(rec)
            alias = str(meta.get("alias") or "")
            if not alias:
                continue
            meta["alias"] = alias
            meta["mode"] = str(meta.get("mode") or "doc")
            meta["columns"] = list(meta.get("columns") or [])
            meta["_id"] = rec.get("id")
            self._meta[alias] = meta
            if meta.get("name"):
                self._by_name[str(meta["name"])] = meta

    def _refresh_collections(self):
        status, payload = self._request("GET", self._db_path("/collections"))
        if status != 200 or not isinstance(payload, list):
            self._fail(status, payload, "list collections")
        self._collections = {str(c.get("name")) for c in payload
                             if isinstance(c, dict) and c.get("name")}

    def _alias_for(self, name: str) -> str:
        meta = self._by_name.get(name)
        if meta:
            return str(meta["alias"])
        if _PYRO_SAFE.match(name) and name != _PYRO_META:
            return name
        digest = hashlib.sha1(name.encode("utf-8")).hexdigest()[:16]
        alias = f"t_{digest}"
        suffix = 2
        while alias in self._meta and self._meta[alias].get("name") != name:
            alias = f"t_{digest}_{suffix}"
            suffix += 1
        return alias

    def _register_meta(self, name: str, alias: str, mode: str,
                       columns: List[str]) -> Dict[str, Any]:
        meta = {"alias": alias, "name": name, "mode": mode,
                "columns": list(columns or [])}
        status, payload = self._request(
            "POST", self._coll_path(_PYRO_META) + "/records", meta)
        if status != 201:
            self._fail(status, payload, f"register table metadata {name!r}")
        meta["_id"] = payload.get("id")
        self._meta[alias] = meta
        self._by_name[name] = meta
        self._collections.add(alias)
        return meta

    def _ensure_table(self, name: str, mode: str,
                      columns: List[str]) -> Dict[str, Any]:
        self._load_meta()
        existing = self._by_name.get(name)
        if existing:
            return existing
        alias = self._alias_for(name)
        status, payload = self._request(
            "POST", self._db_path("/collections"), {"name": alias})
        if status != 201:
            self._fail(status, payload, f"create collection for table {name!r}")
        return self._register_meta(name, alias, mode, columns)

    def _resolve(self, name: str) -> Dict[str, Any]:
        self._load_meta()
        meta = self._by_name.get(name)
        if meta:
            return meta
        alias = self._alias_for(name)
        if alias not in self._collections:
            raise PyroDBError(f"no such table: {name}")
        # A collection created outside this adapter: infer doc/column mode.
        status, payload = self._request(
            "GET", self._coll_path(alias) + "/records?limit=1")
        if status != 200:
            self._fail(status, payload, f"inspect collection {alias}")
        recs = (payload or {}).get("records") or []
        if recs and "doc" not in recs[0]:
            columns = sorted(self._strip(recs[0]).keys())
            return self._register_meta(name, alias, "columns", columns)
        return self._register_meta(name, alias, "doc", [])

    def _drop_meta(self, name: str):
        meta = self._by_name.get(name)
        if not meta:
            return
        rid = meta.get("_id")
        if rid:
            self._request(
                "DELETE", self._coll_path(_PYRO_META) + f"/records/{rid}")
        self._meta.pop(meta["alias"], None)
        self._by_name.pop(name, None)

    # -- record helpers ----------------------------------------------------
    @staticmethod
    def _strip(rec: Dict[str, Any]) -> Dict[str, Any]:
        return {k: v for k, v in rec.items()
                if k not in ("id", "created", "updated")}

    @staticmethod
    def _doc_text(rec: Dict[str, Any]) -> str:
        value = rec.get("doc")
        if isinstance(value, str):
            return value
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False)
        if value is None:
            return "{}"
        return str(value)

    @staticmethod
    def _doc_dict(rec: Dict[str, Any]) -> Dict[str, Any]:
        try:
            obj = json.loads(PyroDBAdapter._doc_text(rec))
        except (TypeError, json.JSONDecodeError):
            return {}
        return obj if isinstance(obj, dict) else {}

    def _list_records(self, alias: str, limit: int = 1000, offset: int = 0):
        limit = max(1, min(int(limit), 1000))
        query = urllib.parse.urlencode({"limit": limit, "offset": int(offset)})
        status, payload = self._request(
            "GET", self._coll_path(alias) + f"/records?{query}")
        if status != 200:
            self._fail(status, payload, f"list collection {alias}")
        payload = payload or {}
        return list(payload.get("records") or []), int(payload.get("total", 0) or 0)

    def _all_records(self, alias: str) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        offset = 0
        while True:
            recs, total = self._list_records(alias, 1000, offset)
            out.extend(recs)
            offset += len(recs)
            if not recs or offset >= total:
                return out

    def _get_record(self, alias: str, rid: int) -> Optional[Dict[str, Any]]:
        status, payload = self._request(
            "GET", self._coll_path(alias) + f"/records/{int(rid)}")
        if status == 404:
            return None
        if status != 200:
            self._fail(status, payload, f"get {alias}/{rid}")
        return payload

    def _query_eq(self, alias: str, field: str, value: Any,
                  limit: int = 1000) -> List[Dict[str, Any]]:
        body = {"where": {field: _pyro_jsonable(value)},
                "limit": max(1, min(int(limit), 1000)), "offset": 0}
        status, payload = self._request(
            "POST", self._coll_path(alias) + "/query", body)
        if status != 200:
            self._fail(status, payload, f"query {alias} where {field}")
        return list((payload or {}).get("records") or [])

    def _delete_many(self, alias: str, ids: List[int]) -> int:
        if not ids:
            return 0
        status, payload = self._request(
            "POST", self._coll_path(alias) + "/delete_many",
            {"ids": [int(i) for i in ids]})
        if status != 200:
            self._fail(status, payload, f"delete rows from {alias}")
        self._max_id.pop(alias, None)
        return int((payload or {}).get("deleted", 0))

    def _max_rowid(self, alias: str) -> int:
        if alias in self._max_id:
            return self._max_id[alias]
        ids = [int(r["id"]) for r in self._all_records(alias)]
        mx = max(ids) if ids else 0
        self._max_id[alias] = mx
        return mx

    # -- SQL helpers -------------------------------------------------------
    @staticmethod
    def _split_top_level(text: str) -> List[str]:
        parts, buf = [], []
        depth = 0
        quote = ""
        i = 0
        while i < len(text):
            ch = text[i]
            if quote:
                buf.append(ch)
                if ch == quote:
                    if i + 1 < len(text) and text[i + 1] == quote:
                        buf.append(text[i + 1])
                        i += 1
                    else:
                        quote = ""
            elif ch in ("'", '"'):
                quote = ch
                buf.append(ch)
            elif ch == "(":
                depth += 1
                buf.append(ch)
            elif ch == ")":
                depth = max(0, depth - 1)
                buf.append(ch)
            elif ch == "," and depth == 0:
                parts.append("".join(buf).strip())
                buf = []
            else:
                buf.append(ch)
            i += 1
        if buf:
            parts.append("".join(buf).strip())
        return [p for p in parts if p]

    @staticmethod
    def _ident(token: str) -> str:
        token = token.strip()
        if len(token) >= 2 and token[0] == '"' and token[-1] == '"':
            return token[1:-1].replace('""', '"')
        return token

    @classmethod
    def _table_name(cls, token: str) -> str:
        return cls._ident(token)

    @classmethod
    def _parse_col_defs(cls, body: str) -> List[str]:
        columns = []
        for part in cls._split_top_level(body):
            head = part.strip()
            if not head:
                continue
            first = re.match(r'^("[^"]+"|[A-Za-z_][\w]*)', head)
            if not first:
                continue
            name = cls._ident(first.group(1))
            if name.upper() in ("PRIMARY", "UNIQUE", "FOREIGN", "CONSTRAINT",
                                "CHECK", "KEY", "INDEX"):
                continue
            columns.append(name)
        return columns

    @staticmethod
    def _normalize_where(where: str) -> str:
        return re.sub(r"\s+", " ", (where or "").strip())

    @staticmethod
    def _is_doc_cols(cols: List[str]) -> bool:
        low = [c.lower() for c in cols]
        # "data TEXT" is the normal form; business_settings declares the
        # rowid column explicitly ("rowid" INTEGER PRIMARY KEY, "data" TEXT),
        # which is still the same doc-table shape.
        return low == ["data"] or set(low) == {"rowid", "data"}

    # -- query -------------------------------------------------------------
    def query(self, sql: str, params: tuple = ()) -> List[Dict]:
        self._ensure_connected()
        if params is None:
            params = ()
        elif not isinstance(params, (tuple, list)):
            params = (params,)
        raw_sql = sql.strip().rstrip(";").strip()
        m = self._SELECT_RE.match(raw_sql)
        if not m:
            raise PyroDBUnsupportedSQL(f"unsupported SELECT: {sql}")
        table = self._table_name(m.group("table"))
        meta = self._resolve(table)
        alias, mode = meta["alias"], meta["mode"]

        cols = []
        for expr in self._split_top_level(m.group("cols")):
            alias_name = None
            am = re.match(r"^(.*?)\s+AS\s+([A-Za-z_][\w]*)$", expr, re.I | re.S)
            if am:
                expr, alias_name = am.group(1).strip(), am.group(2)
            cols.append((expr, alias_name))

        # A column table has no `data` column; the backup reader probes with
        # SELECT rowid, data first and must fall back to SELECT *.
        if mode == "columns" and any(
                e.strip().strip('"').lower() == "data" for e, _ in cols):
            raise PyroDBError(f"no such column: data (table {table})")

        rest = m.group("rest")
        wm = re.match(
            r'^\s*(?:WHERE\s+(?P<where>.*?))?'
            r'(?:\s+LIMIT\s+(?P<limit>\?|\d+))?\s*$', rest, re.I | re.S)
        if not wm:
            raise PyroDBUnsupportedSQL(f"unsupported SELECT tail: {sql}")
        where = self._normalize_where(wm.group("where") or "")
        limit_raw = wm.group("limit")

        # Split placeholders: WHERE first, then LIMIT.
        values = list(params)
        limit = None
        if limit_raw == "?":
            if not values:
                raise PyroDBUnsupportedSQL(f"missing LIMIT parameter: {sql}")
            limit = int(values.pop())
        elif limit_raw is not None:
            limit = int(limit_raw)

        # MAX(rowid) needs no row fetch.
        if len(cols) == 1 and re.match(
                r'^MAX\s*\(\s*"?rowid"?\s*\)$', cols[0][0], re.I):
            key = cols[0][1] or "mx"
            return [{key: self._max_rowid(alias)}]

        recs: List[Dict[str, Any]] = []
        ids: Optional[List[int]] = None

        if where in ("", None):
            if limit is not None:
                recs, _ = self._list_records(alias, min(limit, 1000), 0)
            else:
                recs = self._all_records(alias)
        elif where in ("1=0", "1 = 0"):
            return []
        else:
            rowid_eq = re.match(r'^"?rowid"?\s*=\s*\?$', where, re.I)
            rowid_in = re.match(
                r'^"?rowid"?\s+IN\s*\(([^)]*)\)$', where, re.I)
            json_eq = re.match(
                r"^json_extract\s*\(\s*\"?data\"?\s*,\s*['\"]\$\.([A-Za-z_][\w]*)['\"]\s*\)\s*=\s*\?$",
                where, re.I)
            col_eq = re.match(
                r'^(?:"([^"]+)"|([A-Za-z_][\w]*))\s*=\s*\?$', where)

            if rowid_eq:
                if len(values) != 1:
                    raise PyroDBUnsupportedSQL(
                        f"rowid filter needs one parameter: {sql}")
                rec = self._get_record(alias, int(values[0]))
                recs = [rec] if rec else []
            elif rowid_in:
                marks = rowid_in.group(1).count("?")
                if len(values) != marks:
                    raise PyroDBUnsupportedSQL(
                        f"rowid IN needs {marks} parameters: {sql}")
                ids = [int(v) for v in values]
                recs = [r for r in (self._get_record(alias, i) for i in ids) if r]
            elif json_eq:
                if len(values) != 1:
                    raise PyroDBUnsupportedSQL(
                        f"json_extract filter needs one parameter: {sql}")
                field, want = json_eq.group(1), values[0]
                ids = []
                for rec in self._all_records(alias):
                    if self._doc_dict(rec).get(field) == want:
                        ids.append(int(rec["id"]))
                recs = [self._get_record(alias, i) for i in ids]
                recs = [r for r in recs if r]
            elif col_eq:
                field = col_eq.group(1) or col_eq.group(2)
                if len(values) != 1:
                    raise PyroDBUnsupportedSQL(
                        f"column filter needs one parameter: {sql}")
                want = values[0]
                if mode == "columns":
                    recs = self._query_eq(alias, field, want, limit or 1000)
                else:
                    recs = [r for r in self._all_records(alias)
                            if self._doc_dict(r).get(field) == want]
            else:
                raise PyroDBUnsupportedSQL(
                    f"unsupported WHERE clause in PyroDB adapter: {sql}")

        if limit is not None:
            recs = recs[:limit]
            if ids is not None:
                ids = ids[:limit]

        return self._project(cols, recs, meta)

    def _project(self, cols, recs, meta) -> List[Dict]:
        mode = meta["mode"]
        flat_cols = [e.strip().strip('"') for e, _ in cols]
        out: List[Dict[str, Any]] = []

        if len(cols) == 1 and flat_cols[0] == "*":
            if mode == "doc":
                return [{"rowid": r["id"], "data": self._doc_text(r)}
                        for r in recs]
            names = list(meta.get("columns") or [])
            result = []
            for rec in recs:
                body = self._strip(rec)
                result.append({c: body.get(c) for c in names} if names
                              else body)
            return result

        if mode == "doc":
            if len(cols) == 2 and [c.lower() for c in flat_cols] == ["rowid", "data"]:
                return [{"rowid": r["id"], "data": self._doc_text(r)}
                        for r in recs]
            if len(cols) == 1 and flat_cols[0].lower() == "rowid":
                return [{"rowid": r["id"]} for r in recs]
            if len(cols) == 1 and flat_cols[0].lower() == "data":
                return [{"data": self._doc_text(r)} for r in recs]
            raise PyroDBUnsupportedSQL(
                f"unsupported document-table column list: {flat_cols}")

        # column table
        for rec in recs:
            body = self._strip(rec)
            row = {}
            for expr, alias_name in cols:
                key = expr.strip().strip('"')
                if key.lower() == "rowid":
                    row[alias_name or key] = rec["id"]
                else:
                    row[alias_name or key] = body.get(key)
            out.append(row)
        return out

    # -- execute -----------------------------------------------------------
    def execute(self, sql: str, params: tuple = ()):
        self._ensure_connected()
        if params is None:
            params = ()
        elif not isinstance(params, (tuple, list)):
            params = (params,)
        upper = sql.strip().upper()
        raw_sql = sql.strip().rstrip(";").strip()

        if upper.startswith("CREATE TABLE"):
            m = self._CREATE_RE.match(raw_sql)
            if not m:
                raise PyroDBUnsupportedSQL(f"unsupported CREATE TABLE: {sql}")
            name = self._table_name(m.group("table"))
            columns = self._parse_col_defs(m.group("body"))
            mode = "doc" if self._is_doc_cols(columns) else "columns"
            self._ensure_table(name, mode, [] if mode == "doc" else columns)
            return 0, None

        if upper.startswith("DROP TABLE"):
            m = self._DROP_RE.match(raw_sql)
            if not m:
                raise PyroDBUnsupportedSQL(f"unsupported DROP TABLE: {sql}")
            name = self._table_name(m.group("table"))
            meta = self._by_name.get(name)
            if meta:
                status, payload = self._request(
                    "DELETE", self._coll_path(meta["alias"]))
                if status not in (200, 404):
                    self._fail(status, payload, f"drop table {name}")
                self._drop_meta(name)
                self._collections.discard(meta["alias"])
                self._max_id.pop(meta["alias"], None)
            return 0, None

        if upper.startswith("INSERT"):
            return self._execute_insert(raw_sql, params)
        if upper.startswith("UPDATE"):
            return self._execute_update(raw_sql, params)
        if upper.startswith("DELETE"):
            return self._execute_delete(raw_sql, params)
        raise PyroDBUnsupportedSQL(f"unsupported statement: {sql}")

    def _execute_insert(self, sql: str, params: tuple):
        m = self._INSERT_RE.match(sql)
        if not m:
            raise PyroDBUnsupportedSQL(f"unsupported INSERT: {sql}")
        name = self._table_name(m.group("table"))
        meta = self._resolve(name)
        alias, mode = meta["alias"], meta["mode"]
        columns = [self._ident(c) for c in self._split_top_level(m.group("cols"))]
        values = self._split_top_level(m.group("vals"))
        if any(v != "?" for v in values):
            raise PyroDBUnsupportedSQL(
                f"INSERT with literal values is not supported: {sql}")
        if len(columns) != len(values) or len(values) != len(params):
            raise PyroDBUnsupportedSQL(
                f"INSERT parameter count mismatch: {sql}")
        rowid_idx = next((i for i, c in enumerate(columns)
                          if c.lower() == "rowid"), None)
        if rowid_idx is not None:
            return self._insert_with_rowid(name, alias, mode, columns, params,
                                           rowid_idx)

        if mode == "doc":
            if not self._is_doc_cols(columns):
                raise PyroDBError(
                    f"no such column: {columns} (table {name} is a document table)")
            doc = params[0]
            if isinstance(doc, (dict, list)):
                doc = json.dumps(doc, ensure_ascii=False)
            if doc is None:
                doc = "{}"
            body = {"doc": str(doc)}
        else:
            if self._is_doc_cols(columns):
                raise PyroDBError(f"no such column: data (table {name})")
            reserved = [c for c in columns if c.lower() in _PYRO_RESERVED]
            if reserved:
                raise PyroDBUnsupportedSQL(
                    f"column(s) {reserved} collide with PyroDB metadata")
            body = {c: _pyro_jsonable(v) for c, v in zip(columns, params)}

        status, payload = self._request(
            "POST", self._coll_path(alias) + "/records", body)
        if status != 201:
            self._fail(status, payload, f"insert into {name}")
        rid = int(payload.get("id"))
        self._max_id[alias] = max(self._max_id.get(alias, 0), rid)
        return 1, rid

    def _insert_with_rowid(self, name: str, alias: str, mode: str, columns,
                           params: tuple, rowid_idx: int):
        """``INSERT INTO t (rowid, data) VALUES (?, ?)`` — the restore path.

        PyroDB allocates the id itself, so an exact id is produced by filling
        the gap with throwaway records first (ids come in sequence) and
        deleting them afterwards. That keeps ``_parent_rowid`` links and
        ``<table>:<rowid>:<field>`` keys valid after a backup restore.
        Restoring an id that already exists replaces that record's document.
        """
        if mode != "doc" or {c.lower() for c in columns} != {"rowid", "data"}:
            raise PyroDBUnsupportedSQL(
                "INSERT with explicit rowid is only supported for (rowid, data)")
        try:
            target = int(params[rowid_idx])
        except (TypeError, ValueError):
            raise PyroDBError(
                f"explicit rowid must be an integer, got {params[rowid_idx]!r}")
        doc = params[1 - rowid_idx]
        if isinstance(doc, (dict, list)):
            doc = json.dumps(doc, ensure_ascii=False)
        body = {"doc": "" if doc is None else str(doc)}
        base = self._coll_path(alias)

        # Re-import over an existing row: replace the document, keep the id.
        status, _payload = self._request("GET", f"{base}/records/{target}")
        if status == 200:
            status, payload = self._request(
                "PATCH", f"{base}/records/{target}", body)
            if status not in (200, 204):
                self._fail(status, payload,
                           f"restore update {name} rowid {target}")
            return 1, target

        gap = target - self._max_rowid(alias) - 1
        if gap > _PYRO_MAX_ID_GAP:
            raise PyroDBError(
                f"cannot restore {name} rowid {target}: it is {gap} ids past the "
                f"current maximum (limit {_PYRO_MAX_ID_GAP}); restore into an "
                "empty database instead")
        burned = []
        for _ in range(max(0, gap)):
            st, pl = self._request("POST", base + "/records", {"doc": ""})
            if st != 201:
                self._fail(st, pl, f"restore filler {name}")
            burned.append(int(pl.get("id")))
            self._max_id[alias] = burned[-1]

        status, payload = self._request("POST", base + "/records", body)
        if status != 201:
            self._fail(status, payload, f"restore insert {name} rowid {target}")
        rid = int(payload.get("id"))
        self._max_id[alias] = max(self._max_id.get(alias, 0), rid)

        for filler_id in burned:
            self._request("DELETE", f"{base}/records/{filler_id}")
        if rid != target:
            # Never leave a row at the wrong id: its _parent_rowid links would
            # point at the wrong record.
            self._request("DELETE", f"{base}/records/{rid}")
            self._max_id.pop(alias, None)
            raise PyroDBError(
                f"cannot restore {name} rowid {target}: PyroDB allocated id "
                f"{rid} (another client wrote during the restore)")
        return 1, rid

    def _execute_update(self, sql: str, params: tuple):
        m = self._UPDATE_RE.match(sql)
        if not m:
            raise PyroDBUnsupportedSQL(f"unsupported UPDATE: {sql}")
        name = self._table_name(m.group("table"))
        meta = self._resolve(name)
        alias, mode = meta["alias"], meta["mode"]

        assigns = []
        for part in self._split_top_level(m.group("sets")):
            am = re.match(r'^(?:"([^"]+)"|([A-Za-z_][\w]*))\s*=\s*\?\s*$',
                          part.strip())
            if not am:
                raise PyroDBUnsupportedSQL(
                    f"unsupported SET clause in PyroDB adapter: {sql}")
            assigns.append(am.group(1) or am.group(2))
        where = self._normalize_where(m.group("where"))
        values = list(params)
        if len(values) != len(assigns) + 1:
            raise PyroDBUnsupportedSQL(
                f"UPDATE parameter count mismatch: {sql}")
        set_values = values[:len(assigns)]
        where_value = values[-1]

        if mode == "doc":
            if [a.lower() for a in assigns] != ["data"]:
                raise PyroDBError(
                    f"no such column: {assigns} (table {name} is a document table)")
            if not re.match(r'^"?rowid"?\s*=\s*\?$', where, re.I):
                raise PyroDBUnsupportedSQL(
                    f"document update needs WHERE rowid = ?: {sql}")
            doc = set_values[0]
            if isinstance(doc, (dict, list)):
                doc = json.dumps(doc, ensure_ascii=False)
            status, payload = self._request(
                "PATCH", self._coll_path(alias) + f"/records/{int(where_value)}",
                {"doc": "{}" if doc is None else str(doc)})
            if status == 404:
                return 0, None
            if status != 200:
                self._fail(status, payload, f"update {name}")
            return 1, int(where_value)

        # column table
        km = re.match(r'^(?:"([^"]+)"|([A-Za-z_][\w]*))\s*=\s*\?$', where)
        if not km:
            raise PyroDBUnsupportedSQL(
                f"column update needs WHERE <key> = ?: {sql}")
        key = km.group(1) or km.group(2)
        reserved = [a for a in assigns if a.lower() in _PYRO_RESERVED]
        if reserved:
            raise PyroDBUnsupportedSQL(
                f"column(s) {reserved} collide with PyroDB metadata")
        found = self._query_eq(alias, key, where_value, 1)
        if not found:
            return 0, None
        rid = int(found[0]["id"])
        body = {a: _pyro_jsonable(v) for a, v in zip(assigns, set_values)}
        status, payload = self._request(
            "PATCH", self._coll_path(alias) + f"/records/{rid}", body)
        if status == 404:
            return 0, None
        if status != 200:
            self._fail(status, payload, f"update {name}")
        return 1, None

    def _execute_delete(self, sql: str, params: tuple):
        m = self._DELETE_RE.match(sql)
        if not m:
            raise PyroDBUnsupportedSQL(f"unsupported DELETE: {sql}")
        name = self._table_name(m.group("table"))
        meta = self._resolve(name)
        alias, mode = meta["alias"], meta["mode"]
        where = self._normalize_where(m.group("where") or "")
        values = list(params)

        if where == "":
            ids = [int(r["id"]) for r in self._all_records(alias)]
            return self._delete_many(alias, ids), None

        rowid_eq = re.match(r'^"?rowid"?\s*=\s*\?$', where, re.I)
        if rowid_eq:
            if len(values) != 1:
                raise PyroDBUnsupportedSQL(f"DELETE parameter mismatch: {sql}")
            rid = int(values[0])
            status, payload = self._request(
                "DELETE", self._coll_path(alias) + f"/records/{rid}")
            if status == 404:
                return 0, None
            if status != 200:
                self._fail(status, payload, f"delete from {name}")
            if self._max_id.get(alias) == rid:
                self._max_id.pop(alias, None)
            return 1, None

        rowid_in = re.match(r'^"?rowid"?\s+IN\s*\(([^)]*)\)$', where, re.I)
        if rowid_in:
            marks = rowid_in.group(1).count("?")
            if len(values) != marks:
                raise PyroDBUnsupportedSQL(f"DELETE parameter mismatch: {sql}")
            return self._delete_many(alias, [int(v) for v in values]), None

        json_eq = re.match(
            r"^json_extract\s*\(\s*\"?data\"?\s*,\s*['\"]\$\.([A-Za-z_][\w]*)['\"]\s*\)\s*=\s*\?$",
            where, re.I)
        if json_eq:
            if len(values) != 1:
                raise PyroDBUnsupportedSQL(f"DELETE parameter mismatch: {sql}")
            field, want = json_eq.group(1), values[0]
            ids = [int(r["id"]) for r in self._all_records(alias)
                   if self._doc_dict(r).get(field) == want]
            return self._delete_many(alias, ids), None

        col_eq = re.match(
            r'^(?:"([^"]+)"|([A-Za-z_][\w]*))\s*=\s*\?$', where)
        if col_eq:
            if len(values) != 1:
                raise PyroDBUnsupportedSQL(f"DELETE parameter mismatch: {sql}")
            field = col_eq.group(1) or col_eq.group(2)
            want = values[0]
            if mode == "columns":
                found = self._query_eq(alias, field, want, 1000)
                return self._delete_many(alias, [int(r["id"]) for r in found]), None
            ids = [int(r["id"]) for r in self._all_records(alias)
                   if self._doc_dict(r).get(field) == want]
            return self._delete_many(alias, ids), None

        raise PyroDBUnsupportedSQL(f"unsupported WHERE clause in DELETE: {sql}")

    # -- batch / metadata --------------------------------------------------
    def execute_many(self, stmts):
        for sql, params in stmts:
            self.execute(sql, params)

    def query_many(self, queries: List[tuple]) -> List[List[Dict]]:
        return [self.query(sql, params) for sql, params in queries]

    def get_table_names(self) -> List[str]:
        self._ensure_connected()
        self._refresh_collections()
        names = []
        for alias in self._collections:
            if alias == _PYRO_META:
                continue
            meta = self._meta.get(alias)
            names.append(str(meta["name"]) if meta else alias)
        return sorted(names)

    def discover_fields(self, table_name: str, limit: int = 50) -> List[str]:
        self._ensure_connected()
        meta = self._resolve(table_name)
        if meta["mode"] == "columns":
            return sorted(str(c) for c in (meta.get("columns") or []))
        fields = set()
        recs, _ = self._list_records(meta["alias"], limit, 0)
        for rec in recs:
            fields.update(self._doc_dict(rec).keys())
        return sorted(f for f in fields if not f.startswith("_"))

    # Transactions are implemented above with PyroDB's native SQLite session
    # endpoints (begin -> X-Pyro-Tx header -> commit/rollback). There is no
    # client-side buffering: reads inside the session see its own writes.


# ---------------------------------------------------------------------------
# PyroDB MongoDB Wire Protocol Adapter
# ---------------------------------------------------------------------------

try:
    import pymongo  # type: ignore
    _HAS_PYMONGO = True
except ImportError:
    _HAS_PYMONGO = False


class PyroDBMongoAdapter(PyroDBAdapter):
    """Adapter that talks to PyroDB-Go via the MongoDB wire protocol (port 27017).

    Inherits *all* SQL parsing, metadata management, projection, and rowid
    logic from :class:`PyroDBAdapter`.  Only the transport layer is replaced:
    HTTP calls become PyMongo operations against the same PyroDB server.

    Configuration::

        DATASOURCE "shop" ADAPTER "pyrodb_mongo"

        company profile:
            {"adapter": "pyrodb_mongo",
             "db_url": "mongodb://host:27017",
             "db_name": "shop"}

    Environment variables::

        PYRODB_MONGO_URL   (default mongodb://127.0.0.1:27017)
        PYRODB_DB          (database name, default "app")
    """

    def __init__(self, base_url: str = "mongodb://127.0.0.1:27017",
                 db_name: str = "app", timeout: float = 30.0,
                 api_key: str = ""):
        if not _HAS_PYMONGO:
            raise ImportError(
                "pymongo is required for the pyrodb_mongo adapter. "
                "Install it with: pip install pymongo")
        # Normalize URL.
        raw = (base_url or "").strip().rstrip("/")
        if not raw:
            raw = "mongodb://127.0.0.1:27017"
        # Accept http:// URLs and convert to mongodb://.
        if raw.startswith("http://"):
            raw = "mongodb://" + raw[len("http://"):]
        elif raw.startswith("https://"):
            raw = "mongodb://" + raw[len("https://"):]
        elif not raw.startswith("mongodb://"):
            raw = "mongodb://" + raw

        self._mongo_api_key = str(
            api_key or os.environ.get("PYRODB_API_KEY", ""))
        # Inject SASL PLAIN credentials into the MongoDB URI when an API key
        # is set.  PyroDB's wire protocol uses password = api_key.
        if self._mongo_api_key and "@" not in raw:
            scheme, rest = raw.split("://", 1)
            raw = f"{scheme}://pyrodb:{urllib.parse.quote(self._mongo_api_key)}@{rest}"
        # PyroDB implements SASL PLAIN only. When pymongo sees credentials it
        # defaults to SCRAM-SHA-1, which dies while parsing PyroDB's reply
        # ("dictionary update sequence element #0 has length 1; 2 is
        # required"), so pin the mechanism explicitly.
        if "@" in raw and "authmechanism" not in raw.lower():
            raw += ("&" if "?" in raw else "?") + "authMechanism=PLAIN"

        self._mongo_url = raw
        self._mongo_client = None
        self._mongo_db = None

        # Initialize parent with a dummy HTTP URL — we won't use the HTTP
        # transport, but the parent __init__ sets up all the metadata
        # structures, regex patterns, and caches we need.
        # We pass a valid-looking URL to avoid config errors.
        parsed = pymongo.uri_parser.parse_uri(raw)
        host = parsed.get("nodelist", [("127.0.0.1", 27017)])[0]
        dummy_http = f"http://{host[0]}:{host[1]}"

        # Bypass parent __init__'s HTTP URL validation by calling it with
        # the dummy URL, then override what we need.
        super().__init__(dummy_http, db_name, timeout, api_key)

        # Override the display name.
        self.base_url = raw
        self.db_path = f"{raw}/{db_name}"
        self._config_error = None  # Reset any parent config error.
        if not _PYRO_SAFE.match(self.db_name):
            self._config_error = ValueError(
                f"invalid PyroDB database name {self.db_name!r}: use letters, "
                "digits and underscore, not starting with a digit")

    @property
    def name(self) -> str:
        return self.db_path

    # -- connection --------------------------------------------------------

    def connect(self):
        if self._connected:
            return
        if self._config_error:
            raise self._config_error
        try:
            self._mongo_client = pymongo.MongoClient(
                self._mongo_url,
                serverSelectionTimeoutMS=int(self._timeout * 1000),
                connectTimeoutMS=int(self._timeout * 1000),
                socketTimeoutMS=int(self._timeout * 1000))
            # Ping to verify connectivity.
            try:
                self._mongo_client.admin.command("ping")
            except Exception as exc:
                raise PyroDBError(
                    "PyroDB MongoDB wire connect failed: "
                    f"{exc}. Check that the PyroDB server is running with "
                    "PYRODB_MONGO_ADDR set (default mongodb://127.0.0.1:27017) "
                    "and that api_key matches PYRODB_API_KEY (SASL PLAIN)."
                ) from exc
            self._mongo_db = self._mongo_client[self.db_name]
            self._ensure_database()
            self._load_meta(force=True)
        except Exception:
            self._close_conn()
            raise
        self._connected = True

    def disconnect(self):
        self._finish_tx(commit=False, silent=True)
        self._close_conn()
        self._connected = False
        self._meta.clear()
        self._by_name.clear()
        self._collections.clear()
        self._max_id.clear()
        self._tx_id = None

    def close(self):
        self.disconnect()

    def _close_conn(self):
        if self._mongo_client is not None:
            try:
                self._mongo_client.close()
            except Exception:
                pass
            self._mongo_client = None
            self._mongo_db = None

    def _ensure_connected(self):
        if not self._connected:
            self.connect()

    # -- MongoDB transport (replaces HTTP _request) ------------------------

    def _coll(self, alias: str):
        """Return the PyMongo Collection object for a PyroDB collection alias."""
        return self._mongo_db[alias]

    def _insert_doc(self, alias: str, body: dict) -> int:
        """Insert a document and return the PyroDB-assigned integer _id.

        Uses ``db.command("insert", ...)`` to read the ``insertedIds``
        extension that PyroDB adds to the insert response.  Falls back
        to ``find_one(sort=[("_id", -1)])`` if the field is absent.
        """
        resp = self._mongo_db.command(
            "insert", alias, documents=[body])
        ids = resp.get("insertedIds")
        if ids and len(ids) > 0:
            return int(ids[0])
        # Fallback: fetch the latest document.
        doc = self._coll(alias).find_one(sort=[("_id", pymongo.DESCENDING)])
        if doc:
            return int(doc["_id"])
        raise PyroDBError(f"insert into {alias} returned no id")

    def _ensure_database(self):
        """Ensure the database exists by issuing a 'create' command for the
        metadata collection.  PyroDB (unlike real MongoDB) requires the
        database file to exist before listCollections will succeed."""
        try:
            self._mongo_db.command("create", _PYRO_META)
        except pymongo.errors.OperationFailure as exc:
            # Code 48 = NamespaceExists — collection already exists, fine.
            if exc.code != 48:
                raise

    # -- transactions (not supported over wire protocol yet) ---------------

    def begin(self):
        """PyroDB wire protocol doesn't support transactions yet.
        Track state to maintain the same interface but ops are not atomic."""
        self._ensure_connected()
        self._in_txn = True
        # Wire protocol has no transaction sessions — operations are
        # auto-committed individually. This matches MongoDB's default
        # behaviour for standalone servers.

    def commit(self):
        self._in_txn = False

    def rollback(self):
        self._in_txn = False
        self._max_id.clear()

    def _finish_tx(self, commit: bool, silent: bool = False):
        self._tx_id = None
        self._in_txn = False
        if not commit:
            self._max_id.clear()

    # -- metadata (table alias / mode / columns) ---------------------------

    def _load_meta(self, force: bool = False):
        if self._connected and not force:
            return
        self._refresh_collections()
        if _PYRO_META not in self._collections:
            # Collection auto-created on first insert in MongoDB.
            self._collections.add(_PYRO_META)
        self._meta.clear()
        self._by_name.clear()
        for rec in self._all_records(_PYRO_META):
            meta = self._strip(rec)
            alias = str(meta.get("alias") or "")
            if not alias:
                continue
            meta["alias"] = alias
            meta["mode"] = str(meta.get("mode") or "doc")
            meta["columns"] = list(meta.get("columns") or [])
            meta["_id"] = rec.get("id")
            self._meta[alias] = meta
            if meta.get("name"):
                self._by_name[str(meta["name"])] = meta

    def _refresh_collections(self):
        try:
            names = self._mongo_db.list_collection_names()
            self._collections = set(names)
        except Exception as exc:
            raise PyroDBError(f"list collections failed: {exc}")

    def _register_meta(self, name: str, alias: str, mode: str,
                       columns: List[str]) -> Dict[str, Any]:
        meta = {"alias": alias, "name": name, "mode": mode,
                "columns": list(columns or [])}
        try:
            meta["_id"] = self._insert_doc(_PYRO_META, meta.copy())
        except Exception as exc:
            raise PyroDBError(f"register table metadata {name!r} failed: {exc}")
        self._meta[alias] = meta
        self._by_name[name] = meta
        self._collections.add(alias)
        return meta

    def _ensure_table(self, name: str, mode: str,
                      columns: List[str]) -> Dict[str, Any]:
        self._load_meta()
        existing = self._by_name.get(name)
        if existing:
            return existing
        alias = self._alias_for(name)
        # MongoDB auto-creates collections on first insert, but we can
        # explicitly create to match PyroDB's behaviour.
        if alias not in self._collections:
            try:
                self._mongo_db.create_collection(alias)
            except Exception:
                pass  # Already exists or auto-created.
            self._collections.add(alias)
        return self._register_meta(name, alias, mode, columns)

    def _resolve(self, name: str) -> Dict[str, Any]:
        self._load_meta()
        meta = self._by_name.get(name)
        if meta:
            return meta
        alias = self._alias_for(name)
        if alias not in self._collections:
            raise PyroDBError(f"no such table: {name}")
        # Infer doc/column mode from first record.
        doc = self._coll(alias).find_one()
        if doc and "doc" not in doc:
            stripped = {k: v for k, v in doc.items()
                        if k not in ("_id", "id", "created", "updated")}
            columns = sorted(stripped.keys())
            return self._register_meta(name, alias, "columns", columns)
        return self._register_meta(name, alias, "doc", [])

    def _drop_meta(self, name: str):
        meta = self._by_name.get(name)
        if not meta:
            return
        rid = meta.get("_id")
        if rid is not None:
            try:
                self._coll(_PYRO_META).delete_one({"_id": rid})
            except Exception:
                pass
        self._meta.pop(meta["alias"], None)
        self._by_name.pop(name, None)

    # -- record helpers (MongoDB transport) --------------------------------

    @staticmethod
    def _mongo_to_pyro(doc: dict) -> Dict[str, Any]:
        """Convert a MongoDB document (with _id) to PyroDB-style record (with id)."""
        if doc is None:
            return None
        rec = {}
        for k, v in doc.items():
            if k == "_id":
                rec["id"] = v
            else:
                rec[k] = v
        return rec

    def _list_records(self, alias: str, limit: int = 1000, offset: int = 0):
        limit = max(1, min(int(limit), 1000))
        try:
            total = self._coll(alias).count_documents({})
            cursor = self._coll(alias).find().skip(int(offset)).limit(limit)
            recs = [self._mongo_to_pyro(doc) for doc in cursor]
            return recs, total
        except Exception as exc:
            raise PyroDBError(f"list collection {alias} failed: {exc}")

    def _all_records(self, alias: str) -> List[Dict[str, Any]]:
        try:
            return [self._mongo_to_pyro(doc)
                    for doc in self._coll(alias).find()]
        except Exception as exc:
            raise PyroDBError(f"list all from {alias} failed: {exc}")

    def _get_record(self, alias: str, rid: int) -> Optional[Dict[str, Any]]:
        try:
            doc = self._coll(alias).find_one({"_id": int(rid)})
            return self._mongo_to_pyro(doc) if doc else None
        except Exception as exc:
            raise PyroDBError(f"get {alias}/{rid} failed: {exc}")

    def _query_eq(self, alias: str, field: str, value: Any,
                  limit: int = 1000) -> List[Dict[str, Any]]:
        try:
            cursor = self._coll(alias).find(
                {field: _pyro_jsonable(value)}).limit(max(1, min(int(limit), 1000)))
            return [self._mongo_to_pyro(doc) for doc in cursor]
        except Exception as exc:
            raise PyroDBError(f"query {alias} where {field} failed: {exc}")

    def _delete_many(self, alias: str, ids: List[int]) -> int:
        if not ids:
            return 0
        try:
            result = self._coll(alias).delete_many(
                {"_id": {"$in": [int(i) for i in ids]}})
            self._max_id.pop(alias, None)
            return result.deleted_count
        except Exception as exc:
            raise PyroDBError(f"delete rows from {alias} failed: {exc}")

    def _max_rowid(self, alias: str) -> int:
        if alias in self._max_id:
            return self._max_id[alias]
        try:
            ids = [int(doc["_id"]) for doc in
                   self._coll(alias).find({}, {"_id": 1})]
            mx = max(ids) if ids else 0
            self._max_id[alias] = mx
            return mx
        except Exception as exc:
            raise PyroDBError(f"max rowid from {alias} failed: {exc}")

    # -- execute overrides (use MongoDB instead of HTTP) -------------------

    def _execute_insert(self, sql: str, params: tuple):
        m = self._INSERT_RE.match(sql)
        if not m:
            raise PyroDBUnsupportedSQL(f"unsupported INSERT: {sql}")
        name = self._table_name(m.group("table"))
        meta = self._resolve(name)
        alias, mode = meta["alias"], meta["mode"]
        columns = [self._ident(c) for c in self._split_top_level(m.group("cols"))]
        values = self._split_top_level(m.group("vals"))
        if any(v != "?" for v in values):
            raise PyroDBUnsupportedSQL(
                f"INSERT with literal values is not supported: {sql}")
        if len(columns) != len(values) or len(values) != len(params):
            raise PyroDBUnsupportedSQL(
                f"INSERT parameter count mismatch: {sql}")
        rowid_idx = next((i for i, c in enumerate(columns)
                          if c.lower() == "rowid"), None)
        if rowid_idx is not None:
            return self._insert_with_rowid(name, alias, mode, columns, params,
                                           rowid_idx)

        if mode == "doc":
            if not self._is_doc_cols(columns):
                raise PyroDBError(
                    f"no such column: {columns} (table {name} is a document table)")
            doc = params[0]
            if isinstance(doc, (dict, list)):
                doc = json.dumps(doc, ensure_ascii=False)
            if doc is None:
                doc = "{}"
            body = {"doc": str(doc)}
        else:
            if self._is_doc_cols(columns):
                raise PyroDBError(f"no such column: data (table {name})")
            reserved = [c for c in columns if c.lower() in _PYRO_RESERVED]
            if reserved:
                raise PyroDBUnsupportedSQL(
                    f"column(s) {reserved} collide with PyroDB metadata")
            body = {c: _pyro_jsonable(v) for c, v in zip(columns, params)}

        try:
            rid = self._insert_doc(alias, body)
            self._max_id[alias] = max(self._max_id.get(alias, 0), rid)
            return 1, rid
        except Exception as exc:
            raise PyroDBError(f"insert into {name} failed: {exc}")

    def _insert_with_rowid(self, name: str, alias: str, mode: str, columns,
                           params: tuple, rowid_idx: int):
        """Explicit rowid insert for backup restore (see parent docstring)."""
        if mode != "doc" or {c.lower() for c in columns} != {"rowid", "data"}:
            raise PyroDBUnsupportedSQL(
                "INSERT with explicit rowid is only supported for (rowid, data)")
        try:
            target = int(params[rowid_idx])
        except (TypeError, ValueError):
            raise PyroDBError(
                f"explicit rowid must be an integer, got {params[rowid_idx]!r}")
        doc_val = params[1 - rowid_idx]
        if isinstance(doc_val, (dict, list)):
            doc_val = json.dumps(doc_val, ensure_ascii=False)
        body = {"doc": "" if doc_val is None else str(doc_val)}
        coll = self._coll(alias)

        # Re-import over an existing row: replace the document.
        existing = coll.find_one({"_id": target})
        if existing:
            try:
                coll.update_one({"_id": target}, {"$set": body})
                return 1, target
            except Exception as exc:
                raise PyroDBError(
                    f"restore update {name} rowid {target} failed: {exc}")

        gap = target - self._max_rowid(alias) - 1
        if gap > _PYRO_MAX_ID_GAP:
            raise PyroDBError(
                f"cannot restore {name} rowid {target}: it is {gap} ids past the "
                f"current maximum (limit {_PYRO_MAX_ID_GAP}); restore into an "
                "empty database instead")
        burned = []
        for _ in range(max(0, gap)):
            try:
                rid = self._insert_doc(alias, {"doc": ""})
                burned.append(rid)
                self._max_id[alias] = rid
            except Exception as exc:
                raise PyroDBError(f"restore filler {name} failed: {exc}")

        try:
            rid = self._insert_doc(alias, body)
            self._max_id[alias] = max(self._max_id.get(alias, 0), rid)
        except Exception as exc:
            raise PyroDBError(
                f"restore insert {name} rowid {target} failed: {exc}")

        for filler_id in burned:
            try:
                coll.delete_one({"_id": filler_id})
            except Exception:
                pass
        if rid != target:
            try:
                coll.delete_one({"_id": rid})
            except Exception:
                pass
            self._max_id.pop(alias, None)
            raise PyroDBError(
                f"cannot restore {name} rowid {target}: PyroDB allocated id "
                f"{rid} (another client wrote during the restore)")
        return 1, rid

    def _execute_update(self, sql: str, params: tuple):
        m = self._UPDATE_RE.match(sql)
        if not m:
            raise PyroDBUnsupportedSQL(f"unsupported UPDATE: {sql}")
        name = self._table_name(m.group("table"))
        meta = self._resolve(name)
        alias, mode = meta["alias"], meta["mode"]

        assigns = []
        for part in self._split_top_level(m.group("sets")):
            am = re.match(r'^(?:"([^"]+)"|([A-Za-z_][\w]*))\s*=\s*\?\s*$',
                          part.strip())
            if not am:
                raise PyroDBUnsupportedSQL(
                    f"unsupported SET clause in PyroDB adapter: {sql}")
            assigns.append(am.group(1) or am.group(2))
        where = self._normalize_where(m.group("where"))
        values = list(params)
        if len(values) != len(assigns) + 1:
            raise PyroDBUnsupportedSQL(
                f"UPDATE parameter count mismatch: {sql}")
        set_values = values[:len(assigns)]
        where_value = values[-1]

        if mode == "doc":
            if [a.lower() for a in assigns] != ["data"]:
                raise PyroDBError(
                    f"no such column: {assigns} (table {name} is a document table)")
            if not re.match(r'^"?rowid"?\s*=\s*\?$', where, re.I):
                raise PyroDBUnsupportedSQL(
                    f"document update needs WHERE rowid = ?: {sql}")
            doc_val = set_values[0]
            if isinstance(doc_val, (dict, list)):
                doc_val = json.dumps(doc_val, ensure_ascii=False)
            rid = int(where_value)
            try:
                result = self._coll(alias).update_one(
                    {"_id": rid},
                    {"$set": {"doc": "{}" if doc_val is None else str(doc_val)}})
                if result.matched_count == 0:
                    return 0, None
                return 1, rid
            except Exception as exc:
                raise PyroDBError(f"update {name} failed: {exc}")

        # column table
        km = re.match(r'^(?:"([^"]+)"|([A-Za-z_][\w]*))\s*=\s*\?$', where)
        if not km:
            raise PyroDBUnsupportedSQL(
                f"column update needs WHERE <key> = ?: {sql}")
        key = km.group(1) or km.group(2)
        reserved = [a for a in assigns if a.lower() in _PYRO_RESERVED]
        if reserved:
            raise PyroDBUnsupportedSQL(
                f"column(s) {reserved} collide with PyroDB metadata")
        found = self._query_eq(alias, key, where_value, 1)
        if not found:
            return 0, None
        rid = int(found[0]["id"])
        body = {a: _pyro_jsonable(v) for a, v in zip(assigns, set_values)}
        try:
            self._coll(alias).update_one({"_id": rid}, {"$set": body})
            return 1, None
        except Exception as exc:
            raise PyroDBError(f"update {name} failed: {exc}")

    def _execute_delete(self, sql: str, params: tuple):
        m = self._DELETE_RE.match(sql)
        if not m:
            raise PyroDBUnsupportedSQL(f"unsupported DELETE: {sql}")
        name = self._table_name(m.group("table"))
        meta = self._resolve(name)
        alias, mode = meta["alias"], meta["mode"]
        where = self._normalize_where(m.group("where") or "")
        values = list(params)

        if where == "":
            ids = [int(doc["_id"]) for doc in
                   self._coll(alias).find({}, {"_id": 1})]
            return self._delete_many(alias, ids), None

        rowid_eq = re.match(r'^"?rowid"?\s*=\s*\?$', where, re.I)
        if rowid_eq:
            if len(values) != 1:
                raise PyroDBUnsupportedSQL(f"DELETE parameter mismatch: {sql}")
            rid = int(values[0])
            try:
                result = self._coll(alias).delete_one({"_id": rid})
                if result.deleted_count == 0:
                    return 0, None
                if self._max_id.get(alias) == rid:
                    self._max_id.pop(alias, None)
                return 1, None
            except Exception as exc:
                raise PyroDBError(f"delete from {name} failed: {exc}")

        rowid_in = re.match(r'^"?rowid"?\s+IN\s*\(([^)]*)\)$', where, re.I)
        if rowid_in:
            marks = rowid_in.group(1).count("?")
            if len(values) != marks:
                raise PyroDBUnsupportedSQL(f"DELETE parameter mismatch: {sql}")
            return self._delete_many(alias, [int(v) for v in values]), None

        json_eq = re.match(
            r"^json_extract\s*\(\s*\"?data\"?\s*,\s*['\"]\$\.([A-Za-z_][\w]*)['\"]\s*\)\s*=\s*\?$",
            where, re.I)
        if json_eq:
            if len(values) != 1:
                raise PyroDBUnsupportedSQL(f"DELETE parameter mismatch: {sql}")
            field, want = json_eq.group(1), values[0]
            ids = [int(r["id"]) for r in self._all_records(alias)
                   if self._doc_dict(r).get(field) == want]
            return self._delete_many(alias, ids), None

        col_eq = re.match(
            r'^(?:"([^"]+)"|([A-Za-z_][\w]*))\s*=\s*\?$', where)
        if col_eq:
            if len(values) != 1:
                raise PyroDBUnsupportedSQL(f"DELETE parameter mismatch: {sql}")
            field = col_eq.group(1) or col_eq.group(2)
            want = values[0]
            if mode == "columns":
                found = self._query_eq(alias, field, want, 1000)
                return self._delete_many(
                    alias, [int(r["id"]) for r in found]), None
            ids = [int(r["id"]) for r in self._all_records(alias)
                   if self._doc_dict(r).get(field) == want]
            return self._delete_many(alias, ids), None

        raise PyroDBUnsupportedSQL(
            f"unsupported WHERE clause in DELETE: {sql}")

    def execute(self, sql: str, params: tuple = ()):
        self._ensure_connected()
        if params is None:
            params = ()
        elif not isinstance(params, (tuple, list)):
            params = (params,)
        upper = sql.strip().upper()
        raw_sql = sql.strip().rstrip(";").strip()

        if upper.startswith("CREATE TABLE"):
            m = self._CREATE_RE.match(raw_sql)
            if not m:
                raise PyroDBUnsupportedSQL(f"unsupported CREATE TABLE: {sql}")
            name = self._table_name(m.group("table"))
            columns = self._parse_col_defs(m.group("body"))
            mode = "doc" if self._is_doc_cols(columns) else "columns"
            self._ensure_table(name, mode, [] if mode == "doc" else columns)
            return 0, None

        if upper.startswith("DROP TABLE"):
            m = self._DROP_RE.match(raw_sql)
            if not m:
                raise PyroDBUnsupportedSQL(f"unsupported DROP TABLE: {sql}")
            name = self._table_name(m.group("table"))
            meta = self._by_name.get(name)
            if meta:
                try:
                    self._mongo_db.drop_collection(meta["alias"])
                except Exception:
                    pass
                self._drop_meta(name)
                self._collections.discard(meta["alias"])
                self._max_id.pop(meta["alias"], None)
            return 0, None

        if upper.startswith("INSERT"):
            return self._execute_insert(raw_sql, params)
        if upper.startswith("UPDATE"):
            return self._execute_update(raw_sql, params)
        if upper.startswith("DELETE"):
            return self._execute_delete(raw_sql, params)
        raise PyroDBUnsupportedSQL(f"unsupported statement: {sql}")

    def get_table_names(self) -> List[str]:
        self._ensure_connected()
        self._refresh_collections()
        names = []
        for alias in self._collections:
            if alias == _PYRO_META:
                continue
            meta = self._meta.get(alias)
            names.append(str(meta["name"]) if meta else alias)
        return sorted(names)
