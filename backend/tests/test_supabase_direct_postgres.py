from uuid import UUID

from backend.app.db.supabase import SupabaseREST


def test_direct_postgres_filter_coerces_uuid_and_timestamp():
    adapter = object.__new__(SupabaseREST)
    args = []
    sql = adapter._comparison(
        "hermes_jobs",
        "id",
        "eq.550e8400-e29b-41d4-a716-446655440000",
        {"id": "uuid"},
        args,
    )
    assert sql == '"id" = $1'
    assert args == [UUID("550e8400-e29b-41d4-a716-446655440000")]


def test_direct_postgres_nested_or_filter_builds_parameterized_sql():
    adapter = object.__new__(SupabaseREST)
    args = []
    expression = (
        "(and(status.eq.pending,updated_at.lt.2026-12-28T18:19:12+00:00),"
        "and(status.eq.retrying,updated_at.lt.2026-12-28T18:19:12+00:00))"
    )
    sql = adapter._logic(
        "hermes_jobs",
        expression,
        {"status": "text", "updated_at": "timestamp with time zone"},
        args,
    )
    assert sql.count(" OR ") == 1
    assert sql.count(" AND ") == 2
    assert sql.count("$") == 4
    assert len(args) == 4
    assert args[0] == "pending"
    assert args[1].isoformat().startswith("2026-12-28T18:19:12")
    assert args[2] == "retrying"


def test_direct_postgres_in_filter_and_null_filter():
    adapter = object.__new__(SupabaseREST)
    args = []
    in_sql = adapter._comparison(
        "hermes_jobs", "status", "in.(pending,running)", {"status": "text"}, args
    )
    null_sql = adapter._comparison(
        "hermes_jobs", "error_message", "is.null", {"error_message": "text"}, args
    )
    assert in_sql == '"status" IN ($1, $2)'
    assert null_sql == '"error_message" IS NULL'
    assert args == ["pending", "running"]


def test_direct_postgres_top_level_and_filter_uses_and():
    adapter = object.__new__(SupabaseREST)
    args = []
    sql = adapter._logic(
        "hermes_jobs",
        "(status.eq.pending,attempts.lt.3)",
        {"status": "text", "attempts": "integer"},
        args,
        "AND",
    )
    assert " AND " in sql
    assert " OR " not in sql
    assert args == ["pending", 3]
