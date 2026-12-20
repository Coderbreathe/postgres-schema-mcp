"""Unit tests for read-only SQL validation and EXPLAIN ANALYZE execution."""

from __future__ import annotations

import sys
import types
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from src.explain import UnsafeSQLError, run_explain, validate_readonly_sql


class ValidateReadonlySQLTests(unittest.TestCase):
    """Verify that destructive or mutating SQL statements are rejected."""

    def test_rejects_drop_delete_update_insert_and_ddl(self) -> None:
        destructive_queries = [
            "DROP TABLE users;",
            "drop schema public cascade",
            "DELETE FROM users WHERE id = 1;",
            "UPDATE users SET is_admin = true WHERE id = 1;",
            "INSERT INTO users (email) VALUES ('a@b.com');",
            "TRUNCATE TABLE audit_logs;",
            "ALTER TABLE users ADD COLUMN role text;",
            "CREATE TABLE shadow (id int);",
            "GRANT ALL PRIVILEGES ON users TO public;",
            "REVOKE SELECT ON users FROM readonly_user;",
            "VACUUM FULL users;",
            "CALL some_proc();",
        ]
        for sql in destructive_queries:
            with self.subTest(sql=sql):
                with self.assertRaises(UnsafeSQLError):
                    validate_readonly_sql(sql)

    def test_rejects_sneaky_bypass_patterns(self) -> None:
        bypass_queries = [
            # Data-modifying CTE
            "WITH deleted AS (DELETE FROM users RETURNING id) SELECT * FROM deleted;",
            "WITH upd AS (UPDATE accounts SET balance = 0 RETURNING *) SELECT * FROM upd;",
            # Stacked / multi-statement queries
            "SELECT 1; DROP TABLE users;",
            "SELECT * FROM users; DELETE FROM users;",
            # Comment-prefixed destructive SQL
            "/* harmless */ DELETE FROM users;",
            "-- leading comment\nDROP TABLE users;",
            # SELECT INTO creates a table
            "SELECT * INTO backup_users FROM users;",
            # Row-level locking
            "SELECT * FROM users WHERE id = 1 FOR UPDATE;",
            "SELECT * FROM users FOR SHARE;",
            # Empty or comment-only
            "",
            "   ",
            "-- just a comment",
            "/* only block comment */",
        ]
        for sql in bypass_queries:
            with self.subTest(sql=sql):
                with self.assertRaises(UnsafeSQLError):
                    validate_readonly_sql(sql)

    def test_allows_safe_readonly_queries(self) -> None:
        safe_queries = [
            "SELECT id, email FROM users WHERE active = true;",
            "WITH recent AS (SELECT id FROM orders) SELECT * FROM recent",
            "SELECT 'DROP TABLE users; DELETE FROM orders;' AS literal_text;",
            'SELECT "update", "delete" FROM audit_columns;',
            "SELECT $$INSERT INTO foo VALUES (1)$$ AS dollar_quoted;",
            "VALUES (1, 'ok');",
        ]
        for sql in safe_queries:
            with self.subTest(sql=sql):
                cleaned = validate_readonly_sql(sql)
                self.assertTrue(len(cleaned) > 0)
                self.assertFalse(cleaned.endswith(";"))


def _run_async(coro):
    """Drive an async coroutine to completion without creating OS event-loop sockets."""
    try:
        while True:
            coro.send(None)
    except StopIteration as exc:
        return exc.value


class RunExplainTests(unittest.TestCase):
    """Verify run_explain enforces read-only transactions and rejects unsafe SQL early."""

    def test_run_explain_rejects_destructive_sql_before_connecting(self) -> None:
        mock_asyncpg = types.SimpleNamespace(connect=AsyncMock())
        with patch.dict(sys.modules, {"asyncpg": mock_asyncpg}):
            with self.assertRaises(UnsafeSQLError):
                _run_async(run_explain("postgresql://localhost/db", "DELETE FROM users"))

        mock_asyncpg.connect.assert_not_awaited()

    def test_run_explain_executes_in_readonly_transaction(self) -> None:
        mock_tx = MagicMock()
        mock_tx.__aenter__ = AsyncMock(return_value=None)
        mock_tx.__aexit__ = AsyncMock(return_value=None)

        mock_conn = MagicMock()
        mock_conn.transaction = MagicMock(return_value=mock_tx)
        mock_conn.execute = AsyncMock(return_value="SET")
        mock_conn.fetchval = AsyncMock(return_value='[{"Plan": {"Node Type": "Seq Scan"}}]')
        mock_conn.close = AsyncMock(return_value=None)

        mock_asyncpg = types.SimpleNamespace(connect=AsyncMock(return_value=mock_conn))

        with patch.dict(sys.modules, {"asyncpg": mock_asyncpg}):
            result = _run_async(
                run_explain(
                    "postgresql://localhost/db",
                    "SELECT * FROM users;",
                    timeout_ms=2500,
                )
            )

        mock_conn.transaction.assert_called_once_with(readonly=True)
        mock_conn.execute.assert_awaited_once_with("SET LOCAL statement_timeout = 2500")
        mock_conn.fetchval.assert_awaited_once_with(
            "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) SELECT * FROM users"
        )
        mock_conn.close.assert_awaited_once()
        self.assertEqual(result["query"], "SELECT * FROM users")
        self.assertEqual(result["timeout_ms"], 2500)
        self.assertEqual(result["plan"], [{"Plan": {"Node Type": "Seq Scan"}}])


if __name__ == "__main__":
    unittest.main()
