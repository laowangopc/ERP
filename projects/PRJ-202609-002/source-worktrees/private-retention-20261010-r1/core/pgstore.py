"""PostgreSQL backend for the business stores (single tenant).

Enabled by ``ERP_DATABASE_URL`` (``postgresql://...``). Without it every store
keeps using its SQLite file exactly as before.

Design
------
* Each SQLite store file becomes one PostgreSQL schema in a single database.
  ``ATTACH path AS alias`` maps the alias onto that schema, so a cross-domain
  business change becomes one ordinary PostgreSQL transaction instead of a
  SQLite super-journal across files.
* ``Store.connect()`` keeps its serialized-writer semantics: the transaction
  takes a transaction-scoped advisory lock per schema it writes or attaches
  (the equivalent of ``BEGIN IMMEDIATE``). Reads run on MVCC snapshots and
  never wait for writers.
* The connection object implements the subset of the ``sqlite3`` API the
  code base uses (``execute``, ``row_factory``, ``commit``, ``Row`` access,
  ``PRAGMA database_list`` ...), and translates the SQLite SQL dialect in use
  (``?`` parameters, ``json_extract``/``json_type``/``json_each``/``json_tree``,
  ``GLOB``, ``rowid``, ``CAST(... AS BLOB)``) to PostgreSQL. SQLite-compatible
  JSON helpers live in the ``public`` schema (``sq_*`` functions).
* Parameters are sent untyped (PostgreSQL infers them from context), which
  mirrors SQLite's loose comparisons between JSON values and Python values.
* Driver errors are re-raised as ``sqlite3`` exceptions so existing handlers
  (unique-key dedupe, lock-timeout -> 503) keep working.
"""
import atexit
import json
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import os
from pathlib import Path
import re
import sqlite3
import threading

import psycopg
from psycopg import sql as pgsql
from psycopg_pool import ConnectionPool

MARKERS = ("SYNTHETIC_ONLY", "REAL_DATA")
HIDDEN = ("rowid", "data_j")
_lock = threading.RLock()
_pool = None
_registry = {}          # absolute sqlite path -> schema
_bootstrapped = set()   # schemas whose helper views exist
# Set for GET/HEAD requests to a _RequestSnapshot: every store access in the
# request shares ONE read-only REPEATABLE READ transaction, so all stores are
# read at the same instant and no writer lock is taken (writes are rejected).
read_only_request = ContextVar("erp_read_only_request", default=None)


class _RequestSnapshot:
    def __init__(self):
        self.conn = None
        self._context = None
        self.schema = None
        self.lock = threading.RLock()

    def connection(self):
        with self.lock:
            if self.conn is None:
                self._context = pool().connection()
                try:
                    self.conn = self._context.__enter__()
                except Exception as error:
                    self._context = None
                    raise sqlite3.OperationalError("database is locked") from error
                timeout = os.environ.get("ERP_PG_LOCK_TIMEOUT", "10s")
                self.conn.execute(pgsql.SQL("SET lock_timeout = {}").format(pgsql.Literal(timeout)))
                self.restart()
            return self.conn

    def restart(self):
        if self.conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
            self.conn.execute("ROLLBACK")
        self.conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        self.schema = None

    def use(self, schema):
        if self.schema != schema:
            self.conn.execute(pgsql.SQL("SET LOCAL search_path TO {}, public").format(pgsql.Identifier(schema)))
            self.schema = schema

    def close(self):
        with self.lock:
            if self.conn is not None:
                try:
                    if self.conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
                        self.conn.execute("ROLLBACK")
                finally:
                    self._context.__exit__(None, None, None)
                    self.conn = self._context = None


def enabled():
    return bool(os.environ.get("ERP_DATABASE_URL", "").strip())


def _url():
    url = os.environ["ERP_DATABASE_URL"].strip()
    if not url.startswith(("postgresql://", "postgres://")):
        raise ValueError("ERP_DATABASE_URL must be a postgresql:// URL")
    return url


# ---------------------------------------------------------------- functions
FUNCTIONS = r"""
CREATE OR REPLACE FUNCTION public.sq_path(p text) RETURNS text[] LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $f$
  SELECT coalesce(array_agg(coalesce(m[1], m[2], m[3]) ORDER BY ord), '{}'::text[])
  FROM regexp_matches(p, '\.(?:"([^"]*)"|([^.\[]+))|\[(\d+)\]', 'g') WITH ORDINALITY AS t(m, ord)
$f$;
CREATE OR REPLACE FUNCTION public.sq_j(t text) RETURNS jsonb LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $f$
  SELECT CASE WHEN t IS NULL THEN NULL ELSE t::jsonb END
$f$;
-- SQLite json_extract() rendered as text (comparison contexts).
CREATE OR REPLACE FUNCTION public.sq_jx(j jsonb, p text) RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $f$
  SELECT CASE jsonb_typeof(v) WHEN 'string' THEN v #>> '{}' WHEN 'number' THEN v #>> '{}'
           WHEN 'boolean' THEN CASE WHEN v = 'true'::jsonb THEN '1' ELSE '0' END
           WHEN 'null' THEN NULL ELSE v::text END
  FROM (SELECT j #> public.sq_path(p) AS v) s
$f$;
-- SQLite json_extract() as a typed value (select-list contexts); booleans become 1/0,
-- objects/arrays become their JSON text, like SQLite.
CREATE OR REPLACE FUNCTION public.sq_jv(j jsonb, p text) RETURNS jsonb LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $f$
  SELECT CASE jsonb_typeof(v) WHEN 'boolean' THEN CASE WHEN v = 'true'::jsonb THEN '1'::jsonb ELSE '0'::jsonb END
           WHEN 'null' THEN NULL ELSE v END
  FROM (SELECT j #> public.sq_path(p) AS v) s
$f$;
-- Single-expression helpers: PostgreSQL inlines these, so no per-row call cost.
CREATE OR REPLACE FUNCTION public.sq_txt(v jsonb) RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $f$
  SELECT CASE jsonb_typeof(v) WHEN 'string' THEN v #>> '{}' WHEN 'number' THEN v #>> '{}'
           WHEN 'boolean' THEN CASE WHEN v = 'true'::jsonb THEN '1' ELSE '0' END
           WHEN 'null' THEN NULL ELSE v::text END
$f$;
CREATE OR REPLACE FUNCTION public.sq_val(v jsonb) RETURNS jsonb LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $f$
  SELECT CASE jsonb_typeof(v) WHEN 'boolean' THEN CASE WHEN v = 'true'::jsonb THEN '1'::jsonb ELSE '0'::jsonb END
           WHEN 'null' THEN NULL ELSE v END
$f$;
CREATE OR REPLACE FUNCTION public.sq_type_of(v jsonb) RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $f$
  SELECT CASE jsonb_typeof(v) WHEN 'string' THEN 'text'
           WHEN 'number' THEN CASE WHEN (v #>> '{}') ~ '^-?\d+$' THEN 'integer' ELSE 'real' END
           WHEN 'boolean' THEN CASE WHEN v = 'true'::jsonb THEN 'true' ELSE 'false' END
           ELSE jsonb_typeof(v) END
$f$;
CREATE OR REPLACE FUNCTION public.sq_jtype(j jsonb, p text DEFAULT '$') RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $f$
  SELECT public.sq_type_of(j #> public.sq_path(p))
$f$;
CREATE OR REPLACE FUNCTION public.sq_jlen(j jsonb, p text DEFAULT '$') RETURNS bigint LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $f$
  SELECT CASE WHEN v IS NULL THEN NULL WHEN jsonb_typeof(v) = 'array' THEN jsonb_array_length(v) ELSE 0 END
  FROM (SELECT j #> public.sq_path(p) AS v) s
$f$;
CREATE OR REPLACE FUNCTION public.sq_atom(v jsonb) RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $f$
  SELECT CASE jsonb_typeof(v) WHEN 'string' THEN v #>> '{}' WHEN 'number' THEN v #>> '{}'
           WHEN 'boolean' THEN CASE WHEN v = 'true'::jsonb THEN '1' ELSE '0' END
           WHEN 'null' THEN NULL ELSE v::text END
$f$;
CREATE OR REPLACE FUNCTION public.sq_json_each(j jsonb, p text DEFAULT '$')
  RETURNS TABLE(key text, value text, type text, atom text, fullkey text) LANGUAGE sql IMMUTABLE AS $f$
  WITH c AS (SELECT j #> public.sq_path(p) AS v)
  SELECT (e.ordinality - 1)::text, public.sq_atom(e.value), public.sq_type_of(e.value),
         CASE WHEN jsonb_typeof(e.value) IN ('object','array') THEN NULL ELSE public.sq_atom(e.value) END,
         p || '[' || (e.ordinality - 1) || ']'
  FROM c, jsonb_array_elements(CASE WHEN jsonb_typeof(c.v) = 'array' THEN c.v ELSE '[]'::jsonb END) WITH ORDINALITY AS e(value, ordinality)
  UNION ALL
  SELECT o.key, public.sq_atom(o.value), public.sq_type_of(o.value),
         CASE WHEN jsonb_typeof(o.value) IN ('object','array') THEN NULL ELSE public.sq_atom(o.value) END,
         p || '.' || o.key
  FROM c, jsonb_each(CASE WHEN jsonb_typeof(c.v) = 'object' THEN c.v ELSE '{}'::jsonb END) AS o
$f$;
CREATE OR REPLACE FUNCTION public.sq_json_tree(j jsonb)
  RETURNS TABLE(key text, value text, type text, atom text) LANGUAGE sql IMMUTABLE AS $f$
  WITH RECURSIVE t(k, v) AS (
    SELECT NULL::text, j
    UNION ALL
    SELECT x.k, x.v FROM t, LATERAL (
      SELECT o.key AS k, o.value AS v FROM jsonb_each(CASE WHEN jsonb_typeof(t.v) = 'object' THEN t.v ELSE '{}'::jsonb END) o
      UNION ALL
      SELECT (a.n - 1)::text, a.value FROM jsonb_array_elements(CASE WHEN jsonb_typeof(t.v) = 'array' THEN t.v ELSE '[]'::jsonb END) WITH ORDINALITY a(value, n)
    ) x)
  SELECT k, public.sq_atom(v), public.sq_type_of(v),
         CASE WHEN jsonb_typeof(v) IN ('object','array') THEN NULL ELSE public.sq_atom(v) END FROM t
$f$;
CREATE OR REPLACE FUNCTION public.sq_glob(pattern text, value text) RETURNS boolean LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $f$
  SELECT value ~ ('^' || replace(replace(replace(regexp_replace(pattern, '([.+(){}|^$\\])', '\\\1', 'g'), '*', '.*'), '?', '.'), '[^', '[^') || '$')
$f$;
-- SQLite json_set/json_remove on JSON text (string values, like a bound str parameter).
CREATE OR REPLACE FUNCTION public.json_set(t text, p text, v text) RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $f$
  SELECT jsonb_set(t::jsonb, public.sq_path(p), to_jsonb(v), true)::text
$f$;
CREATE OR REPLACE FUNCTION public.json_remove(t text, VARIADIC paths text[]) RETURNS text LANGUAGE plpgsql IMMUTABLE AS $f$
DECLARE result jsonb := t::jsonb; item text;
BEGIN
  FOREACH item IN ARRAY paths LOOP result := result #- public.sq_path(item); END LOOP;
  RETURN result::text;
END $f$;
CREATE OR REPLACE FUNCTION public.instr(haystack text, needle text) RETURNS integer LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $f$
  SELECT strpos(haystack, needle)
$f$;
CREATE OR REPLACE FUNCTION public.ifnull(a anycompatible, b anycompatible) RETURNS anycompatible LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $f$
  SELECT coalesce(a, b)
$f$;
CREATE OR REPLACE FUNCTION public.iif(c boolean, a anycompatible, b anycompatible) RETURNS anycompatible LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $f$
  SELECT CASE WHEN c THEN a ELSE b END
$f$;
CREATE OR REPLACE FUNCTION public.sq_fill_pk() RETURNS trigger LANGUAGE plpgsql AS $f$
DECLARE next_value bigint; column_name text := TG_ARGV[0];
BEGIN
  IF (to_jsonb(NEW) ->> column_name) IS NULL THEN
    EXECUTE format('SELECT coalesce(max(%I), 0) + 1 FROM %I.%I', column_name, TG_TABLE_SCHEMA, TG_TABLE_NAME) INTO next_value;
    NEW := jsonb_populate_record(NEW, jsonb_build_object(column_name, next_value));
  END IF;
  RETURN NEW;
END $f$;
"""


def _configure(conn):
    conn.autocommit = True


def _reset(conn):
    if conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
        conn.rollback()
    conn.execute("RESET ALL")


def pool():
    global _pool
    with _lock:
        if _pool is None:
            size = int(os.environ.get("ERP_PG_POOL_MAX", "64"))
            _pool = ConnectionPool(_url(), min_size=2, max_size=size, timeout=float(os.environ.get("ERP_PG_POOL_TIMEOUT", "10")),
                                   configure=_configure, reset=_reset, open=True, name="erp-stores",
                                   # Validate on checkout: after a database restart, stale
                                   # connections are replaced instead of failing user requests.
                                   check=ConnectionPool.check_connection)
            atexit.register(close_pool)
            with _pool.connection() as conn:
                conn.execute("SELECT pg_advisory_lock(424242)")
                try:
                    conn.execute(FUNCTIONS)
                finally:
                    conn.execute("SELECT pg_advisory_unlock(424242)")
        return _pool


def close_pool():
    global _pool
    with _lock:
        if _pool is not None:
            _pool.close()
            _pool = None


# ---------------------------------------------------------------- naming
def _data_root(path):
    for parent in Path(path).absolute().parents:
        if any((parent / marker).is_file() for marker in MARKERS):
            return parent
    return Path(path).absolute().parent


def schema_for(path):
    path = Path(path).absolute()
    with _lock:
        if str(path) in _registry:
            return _registry[str(path)]
    root = _data_root(path)
    namespace = os.environ.get("ERP_PG_NAMESPACE", "").strip() or ("t" + sha256(str(root).encode()).hexdigest()[:10])
    try:
        relative = path.parent.relative_to(root).as_posix()
    except ValueError:
        relative = path.parent.name
    suffix = "_prod" if path.name.startswith("records") else ""
    name = re.sub(r"[^a-z0-9_]+", "_", (namespace + "_" + relative.replace("/", "_") + suffix).lower()).strip("_")[:63]
    with _lock:
        _registry[str(path)] = name
    return name


def registered(path):
    with _lock:
        return str(Path(path).absolute()) in _registry


def schema_exists(path):
    schema = schema_for(path)
    with pool().connection() as conn:
        return conn.execute("SELECT 1 FROM information_schema.tables WHERE table_schema = %s AND table_name = 'identity'",
                            (schema,)).fetchone() is not None


def lock_key(schema):
    return int.from_bytes(sha256(("erp-store:" + schema).encode()).digest()[:8], "big", signed=True)


# ---------------------------------------------------------------- SQL translation
_STRING = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"")
_CACHE = {}
_FUNCS = {"json_type": "public.sq_jtype", "json_array_length": "public.sq_jlen",
          "json_each": "public.sq_json_each", "json_tree": "public.sq_json_tree"}


def _split(sql):
    """Yield (is_literal, text) segments."""
    position = 0
    for match in _STRING.finditer(sql):
        if match.start() > position:
            yield False, sql[position:match.start()]
        yield True, match.group(0)
        position = match.end()
    if position < len(sql):
        yield False, sql[position:]


def _close(text, start):
    """Index of the parenthesis closing the one at ``start``."""
    depth = 0
    index = start
    in_literal = None
    while index < len(text):
        char = text[index]
        if in_literal:
            if char == in_literal:
                if index + 1 < len(text) and text[index + 1] == in_literal:
                    index += 1
                else:
                    in_literal = None
        elif char in "'\"":
            in_literal = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    raise ValueError("unbalanced SQL parentheses")


def _first_arg(args):
    depth = 0
    for index, char in enumerate(args):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            return args[:index], args[index:]
    return args, ""


def _json_arg(expression):
    expression = expression.strip()
    if re.fullmatch(r"(?:\w+\.)?data", expression):
        return expression + "_j"
    return "public.sq_j(" + expression + ")"


def _depth(text):
    depth = 0
    for literal, piece in _split(text):
        if not literal:
            depth += piece.count("(") - piece.count(")")
    return depth


def _pg_path(argument):
    """'$.a."b.c"[2]' -> "'{a,b.c,2}'" ; None when not a plain literal path."""
    argument = argument.strip()
    match = re.fullmatch(r"'((?:[^']|'')*)'", argument)
    if not match:
        return None
    path = match.group(1).replace("''", "'")
    if not path.startswith("$"):
        return None
    parts, rest = [], path[1:]
    while rest:
        step = re.match(r'\.(?:"([^"]*)"|([^.\[]+))|\[(\d+)\]', rest)
        if not step:
            return None
        parts.append(next(g for g in step.groups() if g is not None))
        rest = rest[step.end():]
    def element(text):
        return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return "'{" + ",".join(element(x) for x in parts).replace("'", "''") + "}'"


def _clause(before):
    """Last top-level clause keyword before a position (literals ignored)."""
    text = "".join(piece if not literal else "''" for literal, piece in _split(before))
    depth, last = 0, None
    for match in re.finditer(r"\(|\)|\b(SELECT|FROM|WHERE|GROUP\s+BY|ORDER\s+BY|HAVING|LIMIT|UNION)\b", text, re.I):
        token = match.group(0)
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
        elif depth == 0:
            last = re.sub(r"\s+", " ", token.upper())
    return last


def _rewrite_functions(sql, top=True):
    out = []
    index = 0
    pattern = re.compile(r"\b(json_extract|json_type|json_array_length|json_each|json_tree)\s*\(", re.I)
    while True:
        match = pattern.search(sql, index)
        if not match:
            out.append(sql[index:])
            return "".join(out)
        open_at = match.end() - 1
        close_at = _close(sql, open_at)
        name = match.group(1).lower()
        inner = _rewrite_functions(sql[open_at + 1:close_at], top=False)
        first, rest = _first_arg(inner)
        before = sql[:match.start()].rstrip()
        after = sql[close_at + 1:]
        if name == "json_extract":
            clause = _clause(before) if top and _depth(before) == 0 else None
            whole_item = ((clause == "SELECT"
                           and re.search(r"(?:\bSELECT|\bDISTINCT|,)$", before, re.I) is not None
                           and re.match(r"\s*(?:AS\b|,|FROM\b)", after, re.I) is not None)
                          or (clause == "GROUP BY"
                              and re.search(r"(?:\bGROUP\s+BY|,)$", before, re.I) is not None
                              and re.match(r"\s*(?:,|\)|HAVING\b|ORDER\b|LIMIT\b|$)", after, re.I) is not None))
            literal_path = _pg_path(rest[1:]) if rest.startswith(",") else None
            if literal_path is not None:
                replacement = ("public.sq_val(" if whole_item else "public.sq_txt(") + _json_arg(first) + " #> " + literal_path + ")"
            else:
                function = "public.sq_jv" if whole_item else "public.sq_jx"
                replacement = function + "(" + _json_arg(first) + rest + ")"
            if not whole_item:
                # Numeric literal compared with a text JSON value: compare as text, like SQLite's affinity.
                literal = re.match(r"(\s*(?:=|==|!=|<>|<=|>=|<|>)\s*)(-?\d+(?:\.\d+)?)\b", after)
                if literal:
                    replacement += literal.group(1) + "'" + literal.group(2) + "'"
                    close_at += literal.end()
        elif name == "json_type" and rest.startswith(",") and _pg_path(rest[1:]) is not None:
            replacement = "public.sq_type_of(" + _json_arg(first) + " #> " + _pg_path(rest[1:]) + ")"
        elif name == "json_type" and not rest.strip():
            replacement = "public.sq_type_of(" + _json_arg(first) + ")"
        else:
            replacement = _FUNCS[name] + "(" + _json_arg(first) + rest + ")"
        out.append(sql[index:match.start()] + replacement)
        index = close_at + 1


def _ddl(sql):
    statement = sql.strip()
    match = re.match(r"CREATE TABLE IF NOT EXISTS\s+(\w+)\s*\(", statement, re.I)
    if not match:
        return statement, None
    table = match.group(1)
    body_start = match.end() - 1
    body_end = _close(statement, body_start)
    body = statement[body_start + 1:body_end]
    pk_column = None
    pk = re.search(r"(\w+)\s+INTEGER\s+PRIMARY\s+KEY", body, re.I)
    if pk:
        pk_column = pk.group(1)
        body = body[:pk.start()] + pk_column + " BIGINT PRIMARY KEY" + body[pk.end():]
        body = re.sub(r"\s+AUTOINCREMENT\b", "", body, flags=re.I)
    body = re.sub(r"\bINTEGER\b", "BIGINT", body, flags=re.I)
    body = re.sub(r"\bBLOB\b", "BYTEA", body, flags=re.I)
    body = re.sub(r"\bREAL\b", "DOUBLE PRECISION", body, flags=re.I)
    extra = ", rowid BIGSERIAL"
    if table == "records" and re.search(r"\bdata\s+TEXT\b", body, re.I):
        extra += ", data_j JSONB GENERATED ALWAYS AS (data::jsonb) STORED"
    statement = statement[:body_start + 1] + body + extra + statement[body_end:]
    indexes = [f"CREATE INDEX IF NOT EXISTS {table}_rowid_idx ON {table}(rowid)"]
    if table == "records":
        indexes.append("CREATE INDEX IF NOT EXISTS records_kind_rowid_idx ON records(kind, rowid)")
    return statement, (table, pk_column, indexes)


def translate(sql):
    cached = _CACHE.get(sql)
    if cached is not None:
        return cached
    pieces = []
    for literal, text in _split(sql):
        if literal:
            pieces.append(text.replace("%", "%%"))
            continue
        text = text.replace("%", "%%").replace("?", "%s")
        text = re.sub(r"\bLIKE\b", "ILIKE", text, flags=re.I)
        # An untyped parameter tested for NULL needs a type in PostgreSQL.
        text = re.sub(r"%s(\s+IS\s+(?:NOT\s+)?NULL\b)", r"%s::text\1", text, flags=re.I)
        text = re.sub(r"\bIS NOT\s+%s", "IS DISTINCT FROM %s", text, flags=re.I)
        text = re.sub(r"\bIS\s+%s", "IS NOT DISTINCT FROM %s", text, flags=re.I)
        text = re.sub(r"\bAS\s+REAL\b", "AS DOUBLE PRECISION", text, flags=re.I)
        pieces.append(text)
    result = "".join(pieces)
    result = re.sub(r"CAST\(\s*((?:\w+\.)?\w+)\s+AS\s+BLOB\s*\)", r"convert_to(\1, 'UTF8')", result, flags=re.I)
    result = re.sub(r"((?:\w+\.)?\w+)\s+(NOT\s+)?GLOB\s+('(?:[^']|'')*')",
                    lambda m: ("NOT " if m.group(2) else "") + "public.sq_glob(" + m.group(3) + ", " + m.group(1) + ")", result, flags=re.I)
    result = _rewrite_functions(result)
    _CACHE[sql] = result
    return result


# ---------------------------------------------------------------- errors
def _sqlite_error(error):
    if isinstance(error, (psycopg.errors.UniqueViolation, psycopg.errors.IntegrityError)):
        return sqlite3.IntegrityError(str(error).split("\n")[0])
    if isinstance(error, (psycopg.errors.LockNotAvailable, psycopg.errors.DeadlockDetected,
                          psycopg.errors.QueryCanceled, psycopg.errors.SerializationFailure)):
        return sqlite3.OperationalError("database is locked")
    if isinstance(error, psycopg.errors.ReadOnlySqlTransaction):
        return sqlite3.OperationalError("attempt to write a readonly database")
    return sqlite3.OperationalError(str(error).split("\n")[0])


# ---------------------------------------------------------------- rows / cursors
class Row:
    __slots__ = ("_names", "_values", "_index")

    def __init__(self, names, values):
        self._names, self._values = names, values
        self._index = {name: position for position, name in enumerate(names)}

    def __getitem__(self, key):
        if isinstance(key, (int, slice)):
            return self._values[key]
        try:
            return self._values[self._index[key]]
        except KeyError:
            lowered = {name.lower(): position for position, name in enumerate(self._names)}
            if str(key).lower() in lowered:
                return self._values[lowered[str(key).lower()]]
            raise IndexError("No item with that key") from None

    def keys(self):
        return list(self._names)

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def __eq__(self, other):
        return isinstance(other, Row) and self._names == other._names and self._values == other._values

    def __hash__(self):
        return hash((tuple(self._names), tuple(self._values)))

    def __repr__(self):
        return "Row(" + repr(dict(zip(self._names, self._values))) + ")"


def _json_text(value):
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return value


def _convert(value):
    if value is None or isinstance(value, (bytes, bytearray, memoryview)):
        return value
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value)


class Cursor:
    def __init__(self, connection, cursor, hidden):
        self.connection, self._cursor, self._hidden = connection, cursor, hidden
        self.rowcount = cursor.rowcount
        description = cursor.description or []
        self._keep = [i for i, column in enumerate(description) if column.name not in hidden]
        self._names = [description[i].name for i in self._keep]
        self.description = tuple((name, None, None, None, None, None, None) for name in self._names) if description else None

    def _make(self, raw):
        if raw is None:
            return None
        # A JSON object/array selected through json_extract() arrives decoded; SQLite
        # returns its compact text. Store data is written sorted and compact, so this
        # rendering matches the stored text exactly.
        values = tuple(_json_text(raw[i]) for i in self._keep)
        factory = self.connection.row_factory
        if factory is sqlite3.Row or factory is Row:
            return Row(self._names, values)
        if factory is not None:
            return factory(self, values)
        return values

    def fetchone(self):
        try:
            return self._make(self._cursor.fetchone()) if self._cursor.description else None
        except psycopg.Error as error:
            raise _sqlite_error(error) from error

    def fetchall(self):
        try:
            return [self._make(raw) for raw in self._cursor.fetchall()] if self._cursor.description else []
        except psycopg.Error as error:
            raise _sqlite_error(error) from error

    def fetchmany(self, size=None):
        return [self._make(raw) for raw in self._cursor.fetchmany(size or 1)] if self._cursor.description else []

    def __iter__(self):
        while True:
            row = self.fetchone()
            if row is None:
                return
            yield row

    def close(self):
        self._cursor.close()


class _Static:
    def __init__(self, names, rows, connection):
        self.connection, self._rows = connection, list(rows)
        self._names = names
        self.rowcount = -1
        self.description = tuple((name, None, None, None, None, None, None) for name in names)

    def _make(self, values):
        factory = self.connection.row_factory
        return Row(self._names, tuple(values)) if factory in (sqlite3.Row, Row) else tuple(values)

    def fetchone(self):
        return self._make(self._rows.pop(0)) if self._rows else None

    def fetchall(self):
        rows, self._rows = self._rows, []
        return [self._make(r) for r in rows]

    def __iter__(self):
        while self._rows:
            yield self.fetchone()


# ---------------------------------------------------------------- connection
class Connection:
    """sqlite3.Connection look-alike over a pooled PostgreSQL connection."""

    def __init__(self, path, *, writer, readonly=False, snapshot=None):
        self.path = Path(path).absolute()
        self.schema = schema_for(self.path)
        self.writer, self.readonly = writer, readonly
        self.row_factory = None
        self.aliases = {"main": (self.schema, self.path)}
        self._locked = set()
        self._snapshot = snapshot
        self._closed = False
        if snapshot is not None:
            self.writer, self.readonly = False, True
            self._conn = snapshot.connection()
            return
        self._context = pool().connection()
        try:
            self._conn = self._context.__enter__()
        except Exception as error:
            raise sqlite3.OperationalError("database is locked") from error
        self._closed = False
        timeout = os.environ.get("ERP_PG_LOCK_TIMEOUT", "10s")
        self._conn.execute(pgsql.SQL("SET lock_timeout = {}").format(pgsql.Literal(timeout)))
        self._conn.execute(pgsql.SQL("SET search_path TO {}, public").format(pgsql.Identifier(self.schema)))
        if readonly:
            # Like SQLite mode=ro: no statement on this connection may write.
            self._conn.execute("SET default_transaction_read_only = on")
        else:
            self._ensure_schema(self.schema)

    # -- schema helpers
    def _ensure_schema(self, schema):
        if schema in _bootstrapped:
            return
        self._conn.execute(pgsql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(pgsql.Identifier(schema)))
        self._conn.execute(pgsql.SQL(
            "CREATE OR REPLACE VIEW {}.sqlite_master AS SELECT CASE table_type WHEN 'VIEW' THEN 'view' ELSE 'table' END::text AS type, "
            "table_name::text AS name, table_name::text AS tbl_name FROM information_schema.tables "
            "WHERE table_schema = {} AND table_name <> 'sqlite_master'").format(pgsql.Identifier(schema), pgsql.Literal(schema)))
        with _lock:
            _bootstrapped.add(schema)

    def _take_lock(self, schema):
        if schema not in self._locked and self.in_transaction:
            self._conn.execute("SELECT pg_advisory_xact_lock(%s)", (lock_key(schema),))
            self._locked.add(schema)

    @property
    def in_transaction(self):
        if self._snapshot is not None:
            return True
        return self._conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE

    # -- transaction control
    def begin(self, immediate=False):
        if self._snapshot is not None or self.in_transaction:
            return
        if self.readonly or not self.writer and not immediate:
            self._conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        else:
            self._conn.execute("BEGIN ISOLATION LEVEL READ COMMITTED")
            self._locked = set()
            self._take_lock(self.schema)

    def commit(self):
        if self._snapshot is not None:
            return
        if self.in_transaction:
            try:
                self._conn.execute("COMMIT")
            except psycopg.Error as error:
                raise _sqlite_error(error) from error
        self._locked = set()

    def rollback(self):
        if self._snapshot is not None:
            return
        if self.in_transaction:
            self._conn.execute("ROLLBACK")
        self._locked = set()

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._snapshot is not None:
            return
        try:
            if self.in_transaction:
                self._conn.execute("ROLLBACK")
        finally:
            self._context.__exit__(None, None, None)

    def __enter__(self):
        return self

    def __exit__(self, kind, value, traceback):
        if kind is None:
            self.commit()
        else:
            self.rollback()
        return False

    # -- special statements
    def _special(self, sql, params):
        statement = sql.strip().rstrip(";").strip()
        upper = statement.upper()
        if upper.startswith("BEGIN"):
            self.begin(immediate="IMMEDIATE" in upper or "EXCLUSIVE" in upper)
            return _Static([], [], self)
        if upper in {"COMMIT", "END", "END TRANSACTION", "COMMIT TRANSACTION"}:
            self.commit()
            return _Static([], [], self)
        if upper in {"ROLLBACK", "ROLLBACK TRANSACTION"}:
            self.rollback()
            return _Static([], [], self)
        if upper.startswith("PRAGMA"):
            body = statement[6:].strip()
            name = body.split("=")[0].strip()
            base = name.split(".")[-1].lower()
            if base == "database_list":
                rows = [(i, alias, str(path)) for i, (alias, (_, path)) in enumerate(self.aliases.items())]
                return _Static(["seq", "name", "file"], rows, self)
            if base == "journal_mode":
                return _Static(["journal_mode"], [("delete",)], self)
            if base == "synchronous":
                return _Static(["synchronous"], [(2,)], self)
            if base == "query_only":
                if "=" not in body:
                    return _Static(["query_only"], [(1 if self.readonly else 0,)], self)
                if body.split("=")[1].strip().upper() in {"ON", "1", "TRUE"}:
                    self.readonly = True
                return _Static([], [], self)
            return _Static([], [], self)
        match = re.match(r"ATTACH(?:\s+DATABASE)?\s+\?\s+AS\s+(\w+)$", statement, re.I)
        if match:
            target = Path(params[0]).absolute()
            schema = schema_for(target)
            if not self.readonly:
                self._ensure_schema(schema)
            self.aliases[match.group(1)] = (schema, target)
            if self.writer and not self.readonly:
                self._take_lock(schema)
            return _Static([], [], self)
        match = re.match(r"DETACH(?:\s+DATABASE)?\s+(\w+)$", statement, re.I)
        if match:
            self.aliases.pop(match.group(1), None)
            return _Static([], [], self)
        return None

    def _qualify(self, sql):
        for alias, (schema, _) in self.aliases.items():
            if alias == "main":
                sql = re.sub(r"\bmain\.(?=\w)", '"' + schema + '".', sql)
            else:
                sql = re.sub(r"\b" + re.escape(alias) + r"\.(?=\w)", '"' + schema + '".', sql)
        return sql

    def execute(self, sql, params=()):
        if self._closed:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        params = tuple(params or ())
        special = self._special(sql, params)
        if special is not None:
            return special
        if not self.in_transaction and not self.readonly and self.writer:
            self.begin(immediate=True)
        ddl, pk = _ddl(sql) if re.match(r"\s*CREATE\s", sql, re.I) else (None, None)
        statement = translate(ddl if ddl is not None else sql)
        if len(self.aliases) > 1 or "main." in statement:
            statement = self._qualify(statement)
        select_list = re.split(r"\bFROM\b", statement, maxsplit=1, flags=re.I)[0]
        hidden = tuple(name for name in HIDDEN if not re.search(r"\b" + name + r"\b", select_list))
        if self._snapshot is not None:
            with self._snapshot.lock:
                self._snapshot.use(self.schema)
                try:
                    cursor = self._conn.cursor()
                    cursor.execute(statement, tuple(_convert(p) for p in params) if params else None)
                except psycopg.Error as error:
                    # The shared snapshot is aborted by any error; start a fresh one.
                    self._snapshot.restart()
                    raise _sqlite_error(error) from error
            return Cursor(self, cursor, hidden)
        try:
            cursor = self._conn.cursor()
            cursor.execute(statement, tuple(_convert(p) for p in params) if params else None)
            for index in (pk[2] if pk else ()):
                self._conn.execute(index)
            if pk and pk[1]:
                self._conn.execute(pgsql.SQL(
                    "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = {} AND tgrelid = {}::regclass) THEN "
                    "CREATE TRIGGER {} BEFORE INSERT ON {} FOR EACH ROW EXECUTE FUNCTION public.sq_fill_pk({}); END IF; END $$").format(
                        pgsql.Literal(pk[0] + "_fill_pk"), pgsql.Literal(self.schema + "." + pk[0]),
                        pgsql.Identifier(pk[0] + "_fill_pk"), pgsql.Identifier(self.schema, pk[0]), pgsql.Literal(pk[1])))
        except psycopg.Error as error:
            if self.readonly and self.in_transaction:
                # SQLite keeps a read transaction usable after a failed
                # statement; PostgreSQL aborts it. Continue on a new snapshot.
                self._conn.execute("ROLLBACK")
                self._conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            raise _sqlite_error(error) from error
        return Cursor(self, cursor, hidden)

    def executescript(self, script):
        for statement in [s for s in script.split(";") if s.strip()]:
            self.execute(statement)

    def cursor(self):
        return _CursorProxy(self)


class _CursorProxy:
    def __init__(self, connection):
        self.connection, self._last = connection, None

    def execute(self, sql, params=()):
        self._last = self.connection.execute(sql, params)
        return self

    def fetchone(self):
        return self._last.fetchone() if self._last else None

    def fetchall(self):
        return self._last.fetchall() if self._last else []

    @property
    def rowcount(self):
        return self._last.rowcount if self._last else -1

    def close(self):
        pass


# ---------------------------------------------------------------- store entry points
@contextmanager
def connect(path):
    """Writer transaction with the same contract as Store.connect()."""
    snapshot = read_only_request.get()
    if snapshot is not None:
        db = Connection(path, writer=False, snapshot=snapshot)
        db.row_factory = sqlite3.Row
        yield db
        return
    db = Connection(path, writer=True)
    db.row_factory = sqlite3.Row
    try:
        db.begin(immediate=True)
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


@contextmanager
def readonly(path):
    snapshot = read_only_request.get()
    db = Connection(path, writer=False, readonly=True, snapshot=snapshot)
    db.row_factory = sqlite3.Row
    try:
        yield db
    finally:
        db.close()


class ReadOnlyGetMiddleware:
    """ASGI middleware: run GET/HEAD requests on read-only snapshots."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and scope.get("method") in {"GET", "HEAD"} \
                and os.environ.get("ERP_PG_READONLY_GET", "1") != "0":
            snapshot = _RequestSnapshot()
            token = read_only_request.set(snapshot)
            try:
                await self.app(scope, receive, send)
            finally:
                read_only_request.reset(token)
                snapshot.close()
            return
        await self.app(scope, receive, send)


def open_readonly(path):
    """Replacement for sqlite3.connect(path?mode=ro): caller closes it."""
    return Connection(path, writer=False, readonly=True, snapshot=read_only_request.get())
