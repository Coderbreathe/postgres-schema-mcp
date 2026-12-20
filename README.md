# postgres-schema-mcp

A clean, minimal Python **Model Context Protocol (MCP)** server for read-only PostgreSQL schema introspection, schema diffing, and safe `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` query diagnostics.

## Architecture

```mermaid
flowchart LR
    IDE["IDE Client (Cursor / Claude / Windsurf)"] -->|stdio MCP| MCP["MCP Server (src/server.py)"]
    MCP -->|Read-Only Transaction| PG["Read-Only PostgreSQL 16"]
```

## MCP Tools

| Tool | Description | Key Parameters |
| --- | --- | --- |
| `list_schemas` | Lists non-system schemas, or introspects tables, columns, indexes, and foreign keys when `schema` is specified. | `database_url` (optional), `schema` (optional) |
| `diff_schemas` | Compares two schemas (within one database or across two databases) and returns added, removed, and modified tables, columns, indexes, and foreign keys. | `source_schema`, `target_schema`, `source_database_url` (optional), `target_database_url` (optional) |
| `explain_query` | Validates that SQL is strictly read-only (blocking DDL/DML, multi-statements, and row locks) and runs `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` inside a `READ ONLY` transaction with `statement_timeout`. | `sql`, `database_url` (optional), `timeout_ms` (optional) |

## Project Structure

```text
postgres-schema-mcp/
├── src/
│   ├── server.py         # FastMCP server entrypoint (list_schemas, diff_schemas, explain_query)
│   ├── introspection.py  # asyncpg schema introspection and diffing
│   └── explain.py        # Read-only SQL validator & EXPLAIN ANALYZE wrapper
├── tests/
│   └── test_explain.py   # Unit tests for DDL/DML rejection & read-only execution
├── docker-compose.yml    # MCP server + sample PostgreSQL 16 container
├── Dockerfile
├── pyproject.toml
├── .env.example
└── README.md
```

## Docker Quick Start

1. Copy the example environment file:

   ```bash
   cp .env.example .env
   ```

2. Build and start the sample PostgreSQL 16 database and MCP server:

   ```bash
   docker compose up --build -d
   ```

3. Attach an MCP-compatible IDE client over `stdio`:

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

## Local Development & Testing

```bash
python -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate
pip install -e ".[dev]"

# Run unit tests
python -m unittest discover -s tests -v
```
