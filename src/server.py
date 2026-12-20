"""MCP server entrypoint for read-only PostgreSQL schema introspection and query diagnostics."""

from __future__ import annotations

import os
from typing import Any

from mcp.server.fastmcp import FastMCP

from src.explain import run_explain
from src.introspection import (
    compute_schema_diff,
    fetch_schema_snapshot,
    list_available_schemas,
)

mcp = FastMCP("postgres-schema-mcp")


def _resolve_dsn(database_url: str | None, env_var: str = "DATABASE_URL") -> str:
    """Resolve a PostgreSQL connection string from tool input or environment."""
    dsn = (database_url or os.getenv(env_var, "")).strip()
    if not dsn:
        raise ValueError(
            f"No database connection string provided. Pass database_url or set {env_var}."
        )
    return dsn


@mcp.tool()
async def list_schemas(
    database_url: str | None = None,
    schema: str | None = None,
) -> dict[str, Any]:
    """List non-system PostgreSQL schemas or introspect tables, columns, indexes, and foreign keys.

    Args:
        database_url: Optional PostgreSQL DSN (defaults to DATABASE_URL env var).
        schema: Optional schema name (e.g. 'public'). When provided, returns full table metadata.
    """
    dsn = _resolve_dsn(database_url)
    if schema:
        snapshot = await fetch_schema_snapshot(dsn, schema=schema)
        return snapshot.to_dict()

    schemas = await list_available_schemas(dsn)
    return {"schemas": schemas}


@mcp.tool()
async def diff_schemas(
    source_schema: str = "public",
    target_schema: str = "public",
    source_database_url: str | None = None,
    target_database_url: str | None = None,
) -> dict[str, Any]:
    """Compare two PostgreSQL schemas and return added, removed, and modified objects.

    Args:
        source_schema: Source schema name (default: 'public').
        target_schema: Target schema name (default: 'public').
        source_database_url: Optional source PostgreSQL DSN (defaults to DATABASE_URL).
        target_database_url: Optional target PostgreSQL DSN (defaults to TARGET_DATABASE_URL or DATABASE_URL).
    """
    source_dsn = _resolve_dsn(source_database_url, "DATABASE_URL")
    target_dsn = (
        target_database_url
        or os.getenv("TARGET_DATABASE_URL", "")
        or source_dsn
    ).strip()

    source_snapshot = await fetch_schema_snapshot(source_dsn, schema=source_schema)
    target_snapshot = await fetch_schema_snapshot(target_dsn, schema=target_schema)
    return compute_schema_diff(source_snapshot, target_snapshot)


@mcp.tool()
async def explain_query(
    sql: str,
    database_url: str | None = None,
    timeout_ms: int | None = None,
) -> dict[str, Any]:
    """Run EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) for a read-only SELECT/WITH query.

    Args:
        sql: Read-only SQL query to analyze. DDL, DML, and multi-statement queries are rejected.
        database_url: Optional PostgreSQL DSN (defaults to DATABASE_URL env var).
        timeout_ms: Optional statement timeout in milliseconds (defaults to QUERY_TIMEOUT_MS or 5000).
    """
    dsn = _resolve_dsn(database_url)
    effective_timeout = (
        timeout_ms
        if timeout_ms is not None
        else int(os.getenv("QUERY_TIMEOUT_MS", "5000"))
    )
    return await run_explain(dsn=dsn, sql=sql, timeout_ms=effective_timeout)


def main() -> None:
    """Start the MCP server over stdio transport."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
