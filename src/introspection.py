"""Read-only PostgreSQL schema introspection and schema diffing utilities."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import asyncpg


@dataclass(frozen=True, slots=True)
class ColumnInfo:
    """Metadata describing a table column."""

    name: str
    data_type: str
    is_nullable: bool
    default: str | None
    ordinal_position: int


@dataclass(frozen=True, slots=True)
class IndexInfo:
    """Metadata describing a table index."""

    name: str
    definition: str
    is_unique: bool
    is_primary: bool


@dataclass(frozen=True, slots=True)
class ForeignKeyInfo:
    """Metadata describing a foreign key constraint."""

    name: str
    column: str
    referenced_schema: str
    referenced_table: str
    referenced_column: str
    on_update: str
    on_delete: str


@dataclass(slots=True)
class TableSchema:
    """Complete introspected metadata for a single database table."""

    schema: str
    name: str
    columns: list[ColumnInfo] = field(default_factory=list)
    indexes: list[IndexInfo] = field(default_factory=list)
    foreign_keys: list[ForeignKeyInfo] = field(default_factory=list)


@dataclass(slots=True)
class SchemaSnapshot:
    """Snapshot of all base tables in a PostgreSQL schema."""

    schema: str
    tables: dict[str, TableSchema] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize the schema snapshot to a JSON-compatible dictionary."""
        return {
            "schema": self.schema,
            "tables": {
                table_name: asdict(table)
                for table_name, table in sorted(self.tables.items())
            },
        }


async def _connect_readonly(dsn: str) -> asyncpg.Connection:
    """Create an asyncpg connection."""
    import asyncpg

    return await asyncpg.connect(dsn)


async def list_available_schemas(dsn: str) -> list[str]:
    """Return all non-system schema names in the target PostgreSQL database."""
    conn = await _connect_readonly(dsn)
    try:
        async with conn.transaction(readonly=True):
            rows = await conn.fetch(
                """
                SELECT schema_name
                FROM information_schema.schemata
                WHERE schema_name NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
                  AND schema_name NOT LIKE 'pg_temp_%'
                  AND schema_name NOT LIKE 'pg_toast_temp_%'
                ORDER BY schema_name
                """
            )
            return [row["schema_name"] for row in rows]
    finally:
        await conn.close()


async def fetch_schema_snapshot(dsn: str, schema: str = "public") -> SchemaSnapshot:
    """Introspect tables, columns, indexes, and foreign keys for a schema."""
    conn = await _connect_readonly(dsn)
    try:
        async with conn.transaction(readonly=True):
            table_rows = await conn.fetch(
                """
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = $1
                  AND table_type = 'BASE TABLE'
                ORDER BY table_name
                """,
                schema,
            )

            tables: dict[str, TableSchema] = {
                row["table_name"]: TableSchema(schema=schema, name=row["table_name"])
                for row in table_rows
            }

            if not tables:
                return SchemaSnapshot(schema=schema, tables=tables)

            column_rows = await conn.fetch(
                """
                SELECT
                    table_name,
                    column_name,
                    udt_name,
                    data_type,
                    is_nullable,
                    column_default,
                    ordinal_position
                FROM information_schema.columns
                WHERE table_schema = $1
                ORDER BY table_name, ordinal_position
                """,
                schema,
            )

            for row in column_rows:
                table = tables.get(row["table_name"])
                if table is None:
                    continue
                resolved_type = (
                    row["udt_name"]
                    if row["data_type"] == "USER-DEFINED"
                    else row["data_type"]
                )
                table.columns.append(
                    ColumnInfo(
                        name=row["column_name"],
                        data_type=resolved_type,
                        is_nullable=row["is_nullable"] == "YES",
                        default=row["column_default"],
                        ordinal_position=row["ordinal_position"],
                    )
                )

            index_rows = await conn.fetch(
                """
                SELECT
                    t.relname AS table_name,
                    i.relname AS index_name,
                    pg_get_indexdef(ix.indexrelid) AS index_def,
                    ix.indisunique AS is_unique,
                    ix.indisprimary AS is_primary
                FROM pg_index ix
                JOIN pg_class t ON t.oid = ix.indrelid
                JOIN pg_class i ON i.oid = ix.indexrelid
                JOIN pg_namespace n ON n.oid = t.relnamespace
                WHERE n.nspname = $1
                  AND t.relkind = 'r'
                ORDER BY t.relname, i.relname
                """,
                schema,
            )

            for row in index_rows:
                table = tables.get(row["table_name"])
                if table is None:
                    continue
                table.indexes.append(
                    IndexInfo(
                        name=row["index_name"],
                        definition=row["index_def"],
                        is_unique=bool(row["is_unique"]),
                        is_primary=bool(row["is_primary"]),
                    )
                )

            fk_rows = await conn.fetch(
                """
                SELECT
                    con.conname AS constraint_name,
                    src_cls.relname AS table_name,
                    src_att.attname AS column_name,
                    ref_ns.nspname AS referenced_schema,
                    ref_cls.relname AS referenced_table,
                    ref_att.attname AS referenced_column,
                    con.confupdtype AS confupdtype,
                    con.confdeltype AS confdeltype
                FROM pg_constraint con
                JOIN pg_class src_cls ON src_cls.oid = con.conrelid
                JOIN pg_namespace src_ns ON src_ns.oid = src_cls.relnamespace
                JOIN pg_class ref_cls ON ref_cls.oid = con.confrelid
                JOIN pg_namespace ref_ns ON ref_ns.oid = ref_cls.relnamespace
                JOIN unnest(con.conkey, con.confkey) WITH ORDINALITY AS cols(src_attnum, ref_attnum, ord)
                    ON TRUE
                JOIN pg_attribute src_att
                    ON src_att.attrelid = src_cls.oid AND src_att.attnum = cols.src_attnum
                JOIN pg_attribute ref_att
                    ON ref_att.attrelid = ref_cls.oid AND ref_att.attnum = cols.ref_attnum
                WHERE con.contype = 'f'
                  AND src_ns.nspname = $1
                ORDER BY src_cls.relname, con.conname, cols.ord
                """,
                schema,
            )

            action_map = {
                "a": "NO ACTION",
                "r": "RESTRICT",
                "c": "CASCADE",
                "n": "SET NULL",
                "d": "SET DEFAULT",
            }

            for row in fk_rows:
                table = tables.get(row["table_name"])
                if table is None:
                    continue
                table.foreign_keys.append(
                    ForeignKeyInfo(
                        name=row["constraint_name"],
                        column=row["column_name"],
                        referenced_schema=row["referenced_schema"],
                        referenced_table=row["referenced_table"],
                        referenced_column=row["referenced_column"],
                        on_update=action_map.get(row["confupdtype"], "NO ACTION"),
                        on_delete=action_map.get(row["confdeltype"], "NO ACTION"),
                    )
                )

            return SchemaSnapshot(schema=schema, tables=tables)
    finally:
        await conn.close()


def _diff_named_items(
    source_items: dict[str, Any],
    target_items: dict[str, Any],
    compare_fields: tuple[str, ...],
) -> dict[str, Any]:
    """Compare two maps of named dataclass objects and return added/removed/modified diffs."""
    source_names = set(source_items)
    target_names = set(target_items)

    added = [asdict(target_items[name]) for name in sorted(target_names - source_names)]
    removed = [asdict(source_items[name]) for name in sorted(source_names - target_names)]

    modified: list[dict[str, Any]] = []
    for name in sorted(source_names & target_names):
        src = source_items[name]
        tgt = target_items[name]
        changes: dict[str, dict[str, Any]] = {}
        for field_name in compare_fields:
            src_val = getattr(src, field_name)
            tgt_val = getattr(tgt, field_name)
            if src_val != tgt_val:
                changes[field_name] = {"from": src_val, "to": tgt_val}
        if changes:
            modified.append({"name": name, "changes": changes})

    return {
        "added": added,
        "removed": removed,
        "modified": modified,
    }


def compute_schema_diff(
    source: SchemaSnapshot,
    target: SchemaSnapshot,
) -> dict[str, Any]:
    """Compute a structured diff between two SchemaSnapshot instances."""
    source_names = set(source.tables)
    target_names = set(target.tables)

    added_tables = sorted(target_names - source_names)
    removed_tables = sorted(source_names - target_names)
    modified_tables: dict[str, Any] = {}

    for table_name in sorted(source_names & target_names):
        src_table = source.tables[table_name]
        tgt_table = target.tables[table_name]

        col_diff = _diff_named_items(
            {c.name: c for c in src_table.columns},
            {c.name: c for c in tgt_table.columns},
            ("data_type", "is_nullable", "default"),
        )
        idx_diff = _diff_named_items(
            {i.name: i for i in src_table.indexes},
            {i.name: i for i in tgt_table.indexes},
            ("definition", "is_unique", "is_primary"),
        )
        fk_diff = _diff_named_items(
            {f"{fk.name}:{fk.column}": fk for fk in src_table.foreign_keys},
            {f"{fk.name}:{fk.column}": fk for fk in tgt_table.foreign_keys},
            (
                "referenced_schema",
                "referenced_table",
                "referenced_column",
                "on_update",
                "on_delete",
            ),
        )

        if any(
            diff["added"] or diff["removed"] or diff["modified"]
            for diff in (col_diff, idx_diff, fk_diff)
        ):
            modified_tables[table_name] = {
                "columns": col_diff,
                "indexes": idx_diff,
                "foreign_keys": fk_diff,
            }

    has_changes = bool(added_tables or removed_tables or modified_tables)
    return {
        "source_schema": source.schema,
        "target_schema": target.schema,
        "has_changes": has_changes,
        "added_tables": added_tables,
        "removed_tables": removed_tables,
        "modified_tables": modified_tables,
    }
