"""Safe read-only EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) execution."""

from __future__ import annotations

import json
import re
from typing import Any


class UnsafeSQLError(ValueError):
    """Raised when a SQL statement fails read-only validation."""


_ALLOWED_START_KEYWORDS = frozenset({"SELECT", "WITH", "VALUES", "TABLE"})

_FORBIDDEN_KEYWORDS = frozenset(
    {
        # DML / data mutation
        "INSERT",
        "UPDATE",
        "DELETE",
        "MERGE",
        "UPSERT",
        "COPY",
        # DDL / schema mutation
        "CREATE",
        "ALTER",
        "DROP",
        "TRUNCATE",
        "RENAME",
        "COMMENT",
        "INTO",
        # Privileges
        "GRANT",
        "REVOKE",
        # Transaction, session, and server control
        "BEGIN",
        "COMMIT",
        "ROLLBACK",
        "SAVEPOINT",
        "RELEASE",
        "SET",
        "RESET",
        "DISCARD",
        "LOCK",
        "VACUUM",
        "ANALYZE",
        "CLUSTER",
        "REINDEX",
        "REFRESH",
        "CHECKPOINT",
        "CALL",
        "DO",
        "EXECUTE",
        "PREPARE",
        "DEALLOCATE",
        "LISTEN",
        "NOTIFY",
        "UNLISTEN",
        "LOAD",
        "IMPORT",
        "EXPLAIN",
    }
)

_FORBIDDEN_LOCK_PATTERN = re.compile(
    r"\bFOR\s+(?:NO\s+KEY\s+UPDATE|KEY\s+SHARE|UPDATE|SHARE)\b",
    re.IGNORECASE,
)

_DOLLAR_TAG_PATTERN = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$")


def _strip_comments_and_literals(sql: str) -> str:
    """Replace SQL comments and string literals with spaces for safe keyword scanning."""
    out: list[str] = []
    i = 0
    n = len(sql)

    while i < n:
        ch = sql[i]

        # Line comment: -- ...
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            out.append(" ")
            continue

        # Block comment: /* ... */ (supports nesting)
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            depth = 1
            i += 2
            while i < n and depth > 0:
                if sql[i] == "/" and i + 1 < n and sql[i + 1] == "*":
                    depth += 1
                    i += 2
                elif sql[i] == "*" and i + 1 < n and sql[i + 1] == "/":
                    depth -= 1
                    i += 2
                else:
                    i += 1
            out.append(" ")
            continue

        # Single-quoted string literal: '...'
        if ch == "'":
            i += 1
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            out.append(" ")
            continue

        # Double-quoted identifier: "..."
        if ch == '"':
            i += 1
            while i < n:
                if sql[i] == '"':
                    if i + 1 < n and sql[i + 1] == '"':
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            out.append(" ident ")
            continue

        # Dollar-quoted string literal: $$...$$ or $tag$...$tag$
        if ch == "$":
            match = _DOLLAR_TAG_PATTERN.match(sql, i)
            if match:
                tag = match.group(0)
                end = sql.find(tag, match.end())
                if end == -1:
                    i = n
                else:
                    i = end + len(tag)
                out.append(" ")
                continue

        out.append(ch)
        i += 1

    return "".join(out)


def validate_readonly_sql(sql: str) -> str:
    """Validate that a SQL string is a single read-only query.

    Returns the trimmed SQL without a trailing semicolon, or raises UnsafeSQLError.
    """
    if not isinstance(sql, str) or not sql.strip():
        raise UnsafeSQLError("SQL query must be a non-empty string.")

    cleaned = _strip_comments_and_literals(sql).strip()
    if not cleaned:
        raise UnsafeSQLError("SQL query contains only comments or whitespace.")

    # Allow at most one trailing semicolon; reject multiple statements.
    if ";" in cleaned:
        parts = [part.strip() for part in cleaned.split(";")]
        non_empty = [part for part in parts if part]
        if len(non_empty) > 1 or (len(parts) > 2):
            raise UnsafeSQLError("Multiple SQL statements are not allowed.")

    normalized_sql = sql.strip().rstrip(";").strip()
    tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", cleaned)
    if not tokens:
        raise UnsafeSQLError("SQL query does not contain a valid SQL keyword.")

    first_keyword = tokens[0].upper()
    if first_keyword not in _ALLOWED_START_KEYWORDS:
        raise UnsafeSQLError(
            f"Only read-only SELECT/WITH/VALUES/TABLE queries are allowed (got {first_keyword})."
        )

    for token in tokens:
        upper = token.upper()
        if upper in _FORBIDDEN_KEYWORDS:
            raise UnsafeSQLError(
                f"Forbidden SQL keyword detected: {upper}. Only read-only queries are permitted."
            )

    if _FORBIDDEN_LOCK_PATTERN.search(cleaned):
        raise UnsafeSQLError("Row-locking clauses (FOR UPDATE / FOR SHARE) are not allowed.")

    return normalized_sql


async def run_explain(
    dsn: str,
    sql: str,
    timeout_ms: int = 5000,
) -> dict[str, Any]:
    """Execute EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) inside a read-only transaction."""
    import asyncpg

    safe_sql = validate_readonly_sql(sql)
    bounded_timeout = max(100, min(int(timeout_ms), 60_000))

    conn = await asyncpg.connect(dsn)
    try:
        async with conn.transaction(readonly=True):
            await conn.execute(f"SET LOCAL statement_timeout = {bounded_timeout}")
            raw_plan = await conn.fetchval(
                f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {safe_sql}"
            )
            plan = json.loads(raw_plan) if isinstance(raw_plan, str) else raw_plan
            return {
                "query": safe_sql,
                "timeout_ms": bounded_timeout,
                "plan": plan,
            }
    finally:
        await conn.close()
