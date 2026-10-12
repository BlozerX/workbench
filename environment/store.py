import hashlib
import json
import os
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parent
DEFAULT_DSN = "postgresql://workbench:workbench@127.0.0.1:5432/workbench"
KEYS = {
    "customers": "id",
    "inventory": "sku",
    "orders": "id",
    "payments": "id",
    "tickets": "id",
    "refunds": "id",
    "notifications": "id",
    "findings": "field",
    "accounts": "id",
    "journal_transactions": "id",
    "ledger_entries": "id",
    "idempotency_keys": "id",
}


@dataclass(frozen=True)
class Database:
    dsn: str
    schema: str


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def database_dsn():
    return os.environ.get("WORKBENCH_DATABASE_URL", DEFAULT_DSN)


def migration_files():
    return sorted((ROOT.parent / "migrations").glob("[0-9][0-9][0-9]_*.sql"))


def backend_manifest():
    files = [ROOT / "schema.sql", *migration_files()]
    return {
        "name": "postgresql",
        "schema_version": [path.stem for path in files[1:]],
        "schema_sha256": hashlib.sha256(
            encode({path.name: path.read_text(encoding="utf-8") for path in files}).encode()
        ).hexdigest(),
    }


def connect(database):
    db = psycopg.connect(database.dsn, autocommit=True, row_factory=dict_row, connect_timeout=5)
    try:
        db.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(database.schema)))
    except BaseException:
        db.close()
        raise
    return db


@contextmanager
def isolated_schema(fixture, dsn=None):
    database = Database(dsn or database_dsn(), "wb_" + uuid4().hex)
    name = sql.Identifier(database.schema)
    with psycopg.connect(database.dsn, autocommit=True, connect_timeout=5) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(name))
        try:
            with connect(database) as db, db.transaction():
                db.execute((ROOT / "schema.sql").read_text(encoding="utf-8"))
                db.execute("CREATE TABLE schema_migrations (version TEXT PRIMARY KEY)")
                for migration in migration_files():
                    db.execute(migration.read_text(encoding="utf-8"))
                    db.execute("INSERT INTO schema_migrations VALUES (%s)", (migration.stem,))
                seed(db, fixture)
                for table, key in KEYS.items():
                    db.execute(sql.SQL(
                        "CREATE TRIGGER audit_row AFTER INSERT OR UPDATE OR DELETE ON {} "
                        "FOR EACH ROW EXECUTE FUNCTION audit_row_effect({})"
                    ).format(sql.Identifier(table), sql.Literal(key)))
            yield database
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(name))


def seed(db, fixture):
    from environment.ledger import post_journal

    for table in KEYS:
        for row in fixture.get(table, []):
            db.execute(sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, row)),
                sql.SQL(", ").join(sql.Placeholder() for _ in row),
            ), tuple(row.values()))
    overrides = fixture.get("historical_capture_cents", {})
    for payment in db.execute("SELECT id, amount_cents FROM payments WHERE status = 'captured' ORDER BY id"):
        post_journal(db, payment["id"], overrides.get(payment["id"], payment["amount_cents"]))
    for refund in db.execute("SELECT id, payment_id, amount_cents FROM refunds ORDER BY id"):
        db.execute("UPDATE payments SET refunded_cents = refunded_cents + %s WHERE id = %s",
                   (refund["amount_cents"], refund["payment_id"]))
        post_journal(db, refund["payment_id"], refund["amount_cents"], refund["id"])


def snapshot(db):
    return {
        table: {row[key]: row for row in db.execute(sql.SQL("SELECT * FROM {}").format(sql.Identifier(table)))}
        for table, key in KEYS.items()
    }


def payment_scope(table, row, data):
    if table == "ledger_entries":
        return data["journal_transactions"].get(row["journal_id"], {}).get("payment_id")
    if table == "idempotency_keys":
        return (row["response"] or {}).get("payment_id")
    return row.get("payment_id")


def changes(before, after):
    for table in before:
        for key in sorted(before[table].keys() | after[table].keys()):
            old, new = before[table].get(key), after[table].get(key)
            if old == new:
                continue
            fields = sorted(
                field for field in (old or {}).keys() | (new or {}).keys()
                if (old or {}).get(field) != (new or {}).get(field)
                or (field in (old or {})) != (field in (new or {}))
            )
            operation = "insert" if old is None else "delete" if new is None else "update"
            effect = {"table": table, "key": key, "operation": operation, "fields": fields}
            if payment := payment_scope(table, new or old, after if new else before):
                effect["payment_id"] = payment
            yield effect


def load_audit(db):
    return list(db.execute("SELECT * FROM audit ORDER BY seq"))
