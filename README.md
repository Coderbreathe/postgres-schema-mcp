# postgres-schema-mcp

A read-only **Model Context Protocol (MCP)** server that gives AI coding assistants safe, live PostgreSQL schema introspection, cross-environment schema diffing, and bounded `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` query diagnostics without risking data mutation or runaway queries.

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![MCP](https://img.shields.io/badge/MCP-FastMCP_stdio-111827)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![asyncpg](https://img.shields.io/badge/Driver-asyncpg-0EA5E9)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)

[Why This Exists](#why-this-project-exists) · [Architecture](#system-architecture) · [Features & Stack](#key-engineering-features--tech-stack) · [Sample Output](#concrete-proof-sample-output) · [Trade-Offs](#architectural-decisions--trade-offs) · [Quick Start](#project-structure--frictionless-quick-start) · [Roadmap](#roadmap)

---

## Why This Project Exists

AI coding assistants routinely hallucinate column names, miss foreign-key constraints, or propose unindexed queries when working blind from application code alone. Granting an LLM unrestricted SQL access solves the context gap but introduces unacceptable risk: destructive DDL/DML (`DROP`, `DELETE`, `UPDATE`), data-modifying CTEs (`WITH ... DELETE`), row locks (`FOR UPDATE`), or unindexed full-table scans that stall production databases.

`postgres-schema-mcp` bridges that gap over `stdio` MCP by exposing three tightly scoped read-only tools—`list_schemas`, `diff_schemas`, and `explain_query`—enforced by both pre-execution lexical SQL validation and PostgreSQL `READ ONLY` transactions with bounded `statement_timeout`.

---

## System Architecture

```mermaid
flowchart LR
    IDE["IDE / MCP Client<br/>(stdio JSON-RPC)"] --> Server["FastMCP Server<br/>(src/server.py)"]

    Server -->|"list_schemas / diff_schemas"| Introspect["Schema Introspector<br/>(src/introspection.py)"]
    Introspect -->|"READ ONLY tx"| Catalog["pg_catalog &amp;<br/>information_schema"]

    Server -->|"explain_query"| Guard{"validate_readonly_sql<br/>(src/explain.py)"}
    Guard -->|"UnsafeSQLError<br/>(DDL/DML/Lock/Multi-stmt)"| Reject["Rejected Before<br/>DB Connection"]
    Guard -->|"Valid SELECT/WITH/VALUES/TABLE"| Explain["READ ONLY tx +<br/>SET LOCAL statement_timeout"]
    Explain -->|"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)"| PG["PostgreSQL 16"]
```

---

## Key Engineering Features & Tech Stack

- **Dual-Layer SQL Safety Guard (`src/explain.py`)**: `_strip_comments_and_literals` strips `--` line comments, nested `/* ... */` block comments, single-quoted strings, and `$$...$$` / `$tag$...$tag$` dollar-quoted literals before scanning tokens—rejecting DDL/DML, data-modifying CTEs, `SELECT ... INTO`, `FOR UPDATE`/`FOR SHARE` locks, and stacked statements (`;`) while allowing safe string literals.
- **Database-Enforced Read-Only & Timeout Bounds**: Both `introspection.py` and `explain.py` execute inside `asyncpg`'s `conn.transaction(readonly=True)` with `SET LOCAL statement_timeout` clamped to `100–60,000` ms and deterministic `conn.close()` cleanup.
- **Catalog-Level Introspection & Pure Diffing (`src/introspection.py`)**: Combines `information_schema` with `pg_index`, `pg_constraint`, `pg_class`, and `pg_attribute` to capture tables, resolved `USER-DEFINED` column types, index definitions (`pg_get_indexdef`), and foreign-key `ON UPDATE`/`ON DELETE` actions, then computes diffs via pure `compute_schema_diff`.
- **Typed Models & Early-Rejection Tests**: Uses `frozen=True, slots=True` dataclasses (`ColumnInfo`, `IndexInfo`, `ForeignKeyInfo`) and `unittest` suites (`tests/test_explain.py`) with mocked `asyncpg` connections confirming unsafe SQL is rejected before `asyncpg.connect` is ever called.
- **Non-Root Container Stack**: `docker-compose.yml` pairs a health-checked `postgres:16-alpine` service with a `python:3.12-slim` MCP container running as non-root `appuser`.

| Layer | Technology | Purpose |
| --- | --- | --- |
| **MCP Protocol** | `mcp` (`FastMCP`) | Exposes `list_schemas`, `diff_schemas`, and `explain_query` over `stdio` |
| **Database Driver** | `asyncpg` | Async PostgreSQL connection, `readonly=True` transactions, and catalog queries |
| **Validation & Models** | Python `3.11+`, `dataclasses`, `pydantic` | Typed schema snapshots and lexical SQL safety validation |
| **Containerization** | Docker, Docker Compose, PostgreSQL 16 | Reproducible local `postgres:16-alpine` + non-root MCP server stack |
| **Testing** | `unittest` / `pytest` | Offline unit tests for DDL/DML rejection and mocked `run_explain` execution |

---

## Concrete Proof (Sample Output)

**1. `explain_query` tool response** (`sql: "SELECT * FROM users;"`, `timeout_ms: 2500`):

```json
{
  "query": "SELECT * FROM users",
  "timeout_ms": 2500,
  "plan": [
    {
      "Plan": {
        "Node Type": "Seq Scan",
        "Relation Name": "users",
        "Actual Startup Time": 0.014,
        "Actual Total Time": 0.082,
        "Shared Hit Blocks": 4
      }
    }
  ]
}
```

**2. `diff_schemas` tool response** (`source_schema: "public"`, `target_schema: "staging"`):

```json
{
  "source_schema": "public",
  "target_schema": "staging",
  "has_changes": true,
  "added_tables": ["audit_events"],
  "removed_tables": [],
  "modified_tables": {
    "users": {
      "columns": {
        "added": [
          {
            "name": "last_login_at",
            "data_type": "timestamp with time zone",
            "is_nullable": true,
            "default": null,
            "ordinal_position": 4
          }
        ],
        "removed": [],
        "modified": []
      },
      "indexes": { "added": [], "removed": [], "modified": [] },
      "foreign_keys": { "added": [], "removed": [], "modified": [] }
    }
  }
}
```

---

## Architectural Decisions & Trade-Offs

- **Lexical Guard + `READ ONLY` Transaction vs. Full C-Extension SQL Parser**: Paired a zero-dependency lexical scanner (`_strip_comments_and_literals` + keyword allowlist/blocklist) with PostgreSQL `transaction(readonly=True)` instead of bundling a heavy AST parser (`pglast`). This keeps image builds fast and self-contained while catching obfuscated DML/CTEs before opening a socket.
- **Direct `pg_catalog` Joins vs. `information_schema`-Only Queries**: `fetch_schema_snapshot` queries `pg_index` and `pg_constraint` alongside `information_schema` because `information_schema` omits `pg_get_indexdef` expressions, `indisprimary`/`indisunique` flags, and underlying `udt_name` values for `USER-DEFINED` types.
- **Per-Call Connections vs. Persistent Connection Pool**: `_connect_readonly` and `run_explain` open and close connections per invocation so callers can pass distinct `database_url` / `target_database_url` overrides on any tool call (e.g., diffing staging vs. production) without managing multi-tenant pool lifecycles.

---

## Project Structure & Frictionless Quick Start

```text
postgres-schema-mcp/
├── src/
│   ├── server.py         # FastMCP entrypoint (list_schemas, diff_schemas, explain_query)
│   ├── introspection.py  # asyncpg catalog introspection & compute_schema_diff
│   └── explain.py        # Lexical read-only SQL guard & EXPLAIN ANALYZE runner
├── tests/
│   └── test_explain.py   # DDL/DML rejection & mocked read-only transaction tests
├── docker-compose.yml    # Health-checked postgres:16-alpine + mcp-server stack
├── Dockerfile            # python:3.12-slim non-root container
├── pyproject.toml        # Package metadata, dependencies, and pytest config
└── .env.example          # DATABASE_URL, TARGET_DATABASE_URL, QUERY_TIMEOUT_MS
```

### Docker Quick Start

```bash
cp .env.example .env
docker compose up --build -d
```

Attach your MCP-compatible IDE client over `stdio`:

```json
{
  "mcpServers": {
    "postgres-schema-mcp": {
      "command": "docker",
      "args": ["compose", "run", "--rm", "-T", "mcp-server"]
    }
  }
}
```

### Local Development & Tests

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

# Run unit tests (no live PostgreSQL instance required)
python -m unittest discover -s tests -v
```

---

## Roadmap

- [ ] Add introspection support for views, materialized views, and PostgreSQL enums in `src/introspection.py`.
- [ ] Add unit tests for `compute_schema_diff` covering column type changes, index diffs, and foreign-key action diffs.
- [ ] Support optional `EXPLAIN (FORMAT JSON)` mode (plan-only without `ANALYZE`) for large queries where execution is undesirable.
- [ ] Add SSE / Streamable HTTP transport option alongside `stdio` for remote MCP deployments.
