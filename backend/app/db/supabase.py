from __future__ import annotations

import asyncio
import json
import logging
import re
import ssl
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import unquote, urlsplit
from uuid import UUID

import httpx

from ..core.config import Settings, get_supabase_server_key


class SupabaseError(RuntimeError):
    pass


logger = logging.getLogger("hermes.db")

_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")


def _identifier(value: str) -> str:
    if not _IDENTIFIER.fullmatch(value):
        raise SupabaseError("Invalid database identifier")
    return f'"{value}"'


def _split_top_level(value: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    quoted = False
    escaped = False
    start = 0
    for index, char in enumerate(value):
        if escaped:
            escaped = False
            continue
        if char == "\\" and quoted:
            escaped = True
            continue
        if char == '"':
            quoted = not quoted
            continue
        if not quoted:
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            elif char == "," and depth == 0:
                parts.append(value[start:index].strip())
                start = index + 1
    tail = value[start:].strip()
    if tail:
        parts.append(tail)
    return parts


class SupabaseREST:
    """Supabase-compatible data adapter with a direct Postgres path for private backends."""

    def __init__(self, settings: Settings) -> None:
        supabase_url = (settings.supabase_url or "").rstrip("/")
        self.database_url = (settings.database_url or "").strip()
        self.secret_key = get_supabase_server_key(settings)
        self.bridge_secret = settings.supabase_bridge_secret or ""
        self.publishable_key = settings.supabase_publishable_key or ""
        self._pool = None
        self._pool_lock = asyncio.Lock()
        self._columns_cache: dict[str, dict[str, str]] = {}

        if self.database_url:
            self.backend = "postgres"
            self.base_url = ""
            self.headers: dict[str, str] = {}
        elif self.secret_key:
            self.backend = "rest"
            self.base_url = f"{supabase_url}/rest/v1"
            self.headers = {"apikey": self.secret_key, "Content-Type": "application/json"}
            if self.secret_key.startswith("eyJ"):
                self.headers["Authorization"] = f"Bearer {self.secret_key}"
        else:
            self.backend = "bridge"
            self.base_url = f"{supabase_url}/functions/v1/hermes-db-bridge"
            self.headers = {
                "apikey": self.publishable_key,
                "x-hermes-bridge-key": self.bridge_secret,
                "Content-Type": "application/json",
            }

    def _ensure_configured(self) -> None:
        if self.backend == "postgres":
            if not self.database_url.startswith(("postgres://", "postgresql://")):
                raise SupabaseError("DATABASE_URL must be a PostgreSQL connection string")
            return
        if not self.base_url.startswith("http"):
            raise SupabaseError("SUPABASE_URL is required")
        if self.backend == "bridge" and (not self.bridge_secret or not self.publishable_key):
            raise SupabaseError("Configure a Supabase server credential or the secured Edge Function bridge.")

    async def _get_pool(self):
        self._ensure_configured()
        if self._pool is not None:
            return self._pool
        async with self._pool_lock:
            if self._pool is not None:
                return self._pool
            try:
                import asyncpg

                parts = urlsplit(self.database_url)
                query = dict(item.split("=", 1) for item in parts.query.split("&") if "=" in item)
                ssl_mode = query.get("sslmode", "require").lower()
                if ssl_mode not in {"require", "verify-ca", "verify-full"}:
                    raise SupabaseError("DATABASE_URL must require TLS with sslmode=require or stronger")
                ssl_value: Any = ssl_mode
                if ssl_mode in {"verify-ca", "verify-full"}:
                    ssl_value = ssl.create_default_context()
                async def init_connection(connection):
                    await connection.set_type_codec("json", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")
                    await connection.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")

                self._pool = await asyncpg.create_pool(
                    init=init_connection,
                    host=parts.hostname,
                    port=parts.port or 5432,
                    user=unquote(parts.username or ""),
                    password=unquote(parts.password or ""),
                    database=(parts.path or "/postgres").lstrip("/") or "postgres",
                    ssl=ssl_value,
                    min_size=1,
                    max_size=2,
                    command_timeout=25,
                    statement_cache_size=0,
                    server_settings={"application_name": "hermes-pro-api"},
                )
                async with self._pool.acquire() as connection:
                    await connection.execute("SELECT 1")
                return self._pool
            except SupabaseError:
                raise
            except Exception as exc:
                raise SupabaseError(
                    f"Direct Postgres connection failed: {type(exc).__name__}: {str(exc)[:240]}"
                ) from exc

    async def _columns(self, table: str) -> dict[str, str]:
        _identifier(table)
        cached = self._columns_cache.get(table)
        if cached is not None:
            return cached
        pool = await self._get_pool()
        async with pool.acquire() as connection:
            rows = await connection.fetch(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = $1",
                table,
            )
        result = {str(row["column_name"]): str(row["data_type"]) for row in rows}
        if not result:
            raise SupabaseError(f"Table public.{table} does not exist or is not visible")
        self._columns_cache[table] = result
        return result

    @staticmethod
    def _coerce(value: Any, data_type: str) -> Any:
        if value is None:
            return None
        try:
            if data_type == "uuid" and isinstance(value, str):
                return UUID(value)
            if data_type in {"timestamp with time zone", "timestamp without time zone"} and isinstance(value, str):
                return datetime.fromisoformat(value.replace("Z", "+00:00"))
            if data_type == "date" and isinstance(value, str):
                return date.fromisoformat(value[:10])
            if data_type in {"smallint", "integer", "bigint"} and isinstance(value, str):
                return int(value)
            if data_type in {"numeric", "real", "double precision"} and isinstance(value, (str, float, int)) and not isinstance(value, bool):
                return Decimal(str(value))
            if data_type == "boolean" and isinstance(value, str):
                return value.lower() in {"true", "t", "1"}
        except (ValueError, TypeError):
            return value
        return value

    async def _coerce_mapping(self, table: str, values: dict[str, Any]) -> dict[str, Any]:
        columns = await self._columns(table)
        output: dict[str, Any] = {}
        for key, value in values.items():
            _identifier(key)
            if key not in columns:
                raise SupabaseError(f"Unknown column {table}.{key}")
            output[key] = self._coerce(value, columns[key])
        return output

    def _comparison(self, table: str, column: str, expression: str, columns: dict[str, str], args: list[Any]) -> str:
        _identifier(column)
        if column not in columns:
            raise SupabaseError(f"Unknown filter column {table}.{column}")
        parts = expression.split(".", 2)
        negate = False
        if parts[0] == "not":
            negate = True
            parts = parts[1:]
            if not parts:
                raise SupabaseError("Invalid negated filter")
        operator = parts[0]
        value = parts[1] if len(parts) > 1 else ""
        data_type = columns[column]

        if operator == "is":
            if value.lower() == "null":
                return f'"{column}" IS {"NOT " if negate else ""}NULL'
            if value.lower() in {"true", "false"}:
                args.append(self._coerce(value.lower(), "boolean"))
                return '"' + column + '" ' + ("IS DISTINCT FROM" if negate else "IS NOT DISTINCT FROM") + " $" + str(len(args))
            raise SupabaseError("Unsupported IS filter")
        if operator == "in":
            if not (value.startswith("(") and value.endswith(")")):
                raise SupabaseError("Invalid IN filter")
            values = [item.strip().strip('"') for item in _split_top_level(value[1:-1])]
            if not values:
                return "FALSE" if not negate else "TRUE"
            placeholders = []
            for item in values:
                args.append(self._coerce(item, data_type))
                placeholders.append("$" + str(len(args)))
            return '"' + column + '" ' + ("NOT IN" if negate else "IN") + " (" + ", ".join(placeholders) + ")"

        operators = {
            "eq": "=",
            "neq": "<>",
            "gt": ">",
            "gte": ">=",
            "lt": "<",
            "lte": "<=",
            "like": "LIKE",
            "ilike": "ILIKE",
        }
        sql_operator = operators.get(operator)
        if sql_operator is None:
            raise SupabaseError(f"Unsupported filter operator: {operator}")
        args.append(self._coerce(value, data_type))
        if negate:
            sql_operator = {"=": "<>", "<>": "=", "LIKE": "NOT LIKE", "ILIKE": "NOT ILIKE"}.get(sql_operator, sql_operator)
        return '"' + column + '" ' + sql_operator + " $" + str(len(args))

    def _logic(self, table: str, expression: str, columns: dict[str, str], args: list[Any], default_operator: str = "OR") -> str:
        value = expression.strip()
        if value.startswith("(") and value.endswith(")"):
            value = value[1:-1].strip()
            items = _split_top_level(value)
            if len(items) > 1:
                return "(" + f" {default_operator} ".join(self._logic(table, item, columns, args) for item in items) + ")"
        for name, sql_operator in (("and", "AND"), ("or", "OR")):
            prefix = name + "("
            if value.startswith(prefix) and value.endswith(")"):
                items = _split_top_level(value[len(prefix):-1])
                if not items:
                    return "TRUE" if sql_operator == "AND" else "FALSE"
                return "(" + f" {sql_operator} ".join(self._logic(table, item, columns, args) for item in items) + ")"
        parts = value.split(".", 2)
        if len(parts) < 2:
            raise SupabaseError("Invalid logical filter expression")
        return self._comparison(table, parts[0], ".".join(parts[1:]), columns, args)

    async def _where(self, table: str, filters: dict[str, str] | None, args: list[Any]) -> str:
        if not filters:
            return ""
        columns = await self._columns(table)
        clauses: list[str] = []
        for key, raw_value in filters.items():
            if key in {"select", "order", "limit", "offset"}:
                continue
            if key in {"or", "and"}:
                clauses.append(self._logic(table, raw_value, columns, args, "OR" if key == "or" else "AND"))
            else:
                clauses.append(self._comparison(table, key, raw_value, columns, args))
        return " WHERE " + " AND ".join(clauses) if clauses else ""

    async def request(self, method: str, table: str, *, params: dict[str, str] | None = None, json: Any = None, prefer: str | None = None) -> Any:
        self._ensure_configured()
        if self.backend == "postgres":
            raise SupabaseError("Use typed select/insert/update/upsert methods with DATABASE_URL")
        headers = dict(self.headers)
        if prefer:
            headers["Prefer"] = prefer
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.request(method, f"{self.base_url}/{table}", headers=headers, params=params, json=json)
        if response.is_error:
            raise SupabaseError(f"Supabase {method} {table} failed: {response.status_code} {response.text[:500]}")
        if not response.content:
            return None
        return response.json()

    async def select(self, table: str, *, params: dict[str, str] | None = None) -> list[dict[str, Any]]:
        if self.backend != "postgres":
            result = await self.request("GET", table, params=params or {})
            return result or []
        _identifier(table)
        params = params or {}
        columns = await self._columns(table)
        selected = params.get("select", "*")
        if selected == "*":
            projection = "*"
        else:
            requested = [item.strip() for item in selected.split(",")]
            if not requested or any(item not in columns for item in requested):
                raise SupabaseError(f"Unsupported select projection for {table}")
            projection = ", ".join(_identifier(item) for item in requested)
        args: list[Any] = []
        where_sql = await self._where(table, params, args)
        order_sql = ""
        if params.get("order"):
            order_items = []
            for item in params["order"].split(","):
                bits = item.strip().split(".")
                column = bits[0]
                _identifier(column)
                if column not in columns:
                    raise SupabaseError(f"Unknown order column {table}.{column}")
                direction = bits[1].upper() if len(bits) > 1 else "ASC"
                if direction not in {"ASC", "DESC"}:
                    raise SupabaseError("Invalid order direction")
                nulls = ""
                if len(bits) > 2:
                    if bits[2].lower() not in {"nullsfirst", "nullslast"}:
                        raise SupabaseError("Invalid NULL ordering")
                    nulls = " NULLS " + ("FIRST" if bits[2].lower() == "nullsfirst" else "LAST")
                order_items.append(f'{_identifier(column)} {direction}{nulls}')
            order_sql = " ORDER BY " + ", ".join(order_items)
        limit_sql = ""
        if params.get("limit") is not None:
            limit = int(params["limit"])
            if limit < 0 or limit > 10000:
                raise SupabaseError("Invalid query limit")
            args.append(limit)
            limit_sql = " LIMIT $" + str(len(args))
        offset_sql = ""
        if params.get("offset") is not None:
            offset = int(params["offset"])
            if offset < 0:
                raise SupabaseError("Invalid query offset")
            args.append(offset)
            offset_sql = " OFFSET $" + str(len(args))
        sql = f"SELECT {projection} FROM public.{_identifier(table)}{where_sql}{order_sql}{limit_sql}{offset_sql}"
        pool = await self._get_pool()
        async with pool.acquire() as connection:
            rows = await connection.fetch(sql, *args)
        return [dict(row) for row in rows]

    async def insert(self, table: str, values: dict[str, Any]) -> dict[str, Any]:
        if self.backend != "postgres":
            result = await self.request("POST", table, json=values, prefer="return=representation")
            if not result:
                raise SupabaseError(f"Supabase insert {table} returned no row")
            return result[0]
        _identifier(table)
        values = await self._coerce_mapping(table, values)
        if not values:
            raise SupabaseError("Insert values cannot be empty")
        keys = list(values)
        columns = ", ".join(_identifier(key) for key in keys)
        placeholders = ", ".join("$" + str(index) for index in range(1, len(keys) + 1))
        sql = f"INSERT INTO public.{_identifier(table)} ({columns}) VALUES ({placeholders}) RETURNING *"
        pool = await self._get_pool()
        async with pool.acquire() as connection:
            row = await connection.fetchrow(sql, *(values[key] for key in keys))
        if row is None:
            raise SupabaseError(f"Postgres insert {table} returned no row")
        return dict(row)

    async def update(self, table: str, values: dict[str, Any], *, where: dict[str, str]) -> dict[str, Any]:
        if self.backend != "postgres":
            result = await self.request("PATCH", table, params=where, json=values, prefer="return=representation")
            if not result:
                raise SupabaseError(f"Supabase update {table} matched no rows")
            return result[0]
        _identifier(table)
        values = await self._coerce_mapping(table, values)
        if not values:
            raise SupabaseError("Update values cannot be empty")
        args: list[Any] = []
        assignments = []
        for key, value in values.items():
            assignments.append(_identifier(key) + " = $" + str(len(args) + 1))
            args.append(value)
        where_sql = await self._where(table, where, args)
        if not where_sql:
            raise SupabaseError("Refusing an UPDATE without a WHERE clause")
        sql = f"UPDATE public.{_identifier(table)} SET {', '.join(assignments)}{where_sql} RETURNING *"
        pool = await self._get_pool()
        async with pool.acquire() as connection:
            row = await connection.fetchrow(sql, *args)
        if row is None:
            raise SupabaseError(f"Postgres update {table} matched no rows")
        return dict(row)

    async def upsert(self, table: str, values: dict[str, Any], *, conflict: str) -> dict[str, Any]:
        if self.backend != "postgres":
            result = await self.request(
                "POST", table, params={"on_conflict": conflict}, json=values,
                prefer="resolution=merge-duplicates,return=representation",
            )
            if not result:
                raise SupabaseError(f"Supabase upsert {table} returned no row")
            return result[0]
        _identifier(table)
        values = await self._coerce_mapping(table, values)
        keys = list(values)
        conflicts = [item.strip() for item in conflict.split(",")]
        for item in conflicts:
            _identifier(item)
        if not keys or not conflicts:
            raise SupabaseError("Upsert values and conflict columns are required")
        columns = ", ".join(_identifier(key) for key in keys)
        placeholders = ", ".join("$" + str(index) for index in range(1, len(keys) + 1))
        updates = [key for key in keys if key not in conflicts]
        action = (
            "DO UPDATE SET " + ", ".join(f"{_identifier(key)} = EXCLUDED.{_identifier(key)}" for key in updates)
            if updates else "DO NOTHING"
        )
        sql = (
            f"INSERT INTO public.{_identifier(table)} ({columns}) VALUES ({placeholders}) "
            f"ON CONFLICT ({', '.join(_identifier(key) for key in conflicts)}) {action} RETURNING *"
        )
        pool = await self._get_pool()
        async with pool.acquire() as connection:
            row = await connection.fetchrow(sql, *(values[key] for key in keys))
        if row is None:
            raise SupabaseError(f"Postgres upsert {table} returned no row")
        return dict(row)

    async def health(self) -> bool:
        try:
            if self.backend == "postgres":
                pool = await self._get_pool()
                async with pool.acquire() as connection:
                    await connection.fetchval("SELECT 1")
                return True
            await self.select("hermes_products", params={"select": "id", "limit": "1"})
            return True
        except Exception as exc:
            logger.error("database health probe failed backend=%s error=%s: %s", self.backend, type(exc).__name__, str(exc)[:300])
            return False

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None
