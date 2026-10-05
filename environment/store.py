import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent
KEYS = {
    "customers": "id",
    "inventory": "sku",
    "orders": "id",
    "payments": "id",
    "tickets": "id",
    "refunds": "payment_id",
    "notifications": "id",
    "findings": "field",
}


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def connect(path):
    db = sqlite3.connect(path, isolation_level=None, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


@contextmanager
def transaction(db, mode="IMMEDIATE"):
    db.execute(f"BEGIN {mode}")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def reset(path, fixture):
    """Rebuild all tables atomically. The fixture is trusted repository input."""
    statements = (ROOT / "schema.sql").read_text(encoding="utf-8").split(";")
    db = connect(path)
    try:
        with transaction(db):
            for table in ("audit", *reversed(KEYS)):
                db.execute(f"DROP TABLE IF EXISTS {table}")
            for statement in statements:
                if statement.strip():
                    db.execute(statement)
            for table, key in KEYS.items():
                for row in fixture.get(table, []):
                    insert_seed(db, table, key, row)
    finally:
        db.close()


def insert_seed(db, table, key, row):
    columns = {info["name"] for info in db.execute(f"PRAGMA table_info({table})")}
    if key not in row or not row.keys() <= columns:
        raise ValueError(f"Invalid seed columns for {table}: {sorted(row)}")
    names = ", ".join(row)
    placeholders = ", ".join("?" for _ in row)
    db.execute(f"INSERT INTO {table} ({names}) VALUES ({placeholders})", tuple(row.values()))


def snapshot(db, tables=KEYS):
    return {
        table: {row[KEYS[table]]: dict(row) for row in db.execute(f"SELECT * FROM {table}")}
        for table in tables
    }


def changes(before, after):
    for table in before:
        for key in sorted(before[table].keys() | after[table].keys()):
            old, new = before[table].get(key), after[table].get(key)
            if old == new:
                continue
            fields = sorted(
                field for field in (old or {}).keys() | (new or {}).keys()
                if (old or {}).get(field) != (new or {}).get(field)
            )
            operation = "insert" if old is None else "delete" if new is None else "update"
            yield {"table": table, "key": key, "operation": operation, "fields": fields}


def load_audit(db):
    return [
        {"seq": row["seq"], "tool": row["tool"],
         **{key: json.loads(row[key]) for key in ("arguments", "result", "effects")}}
        for row in db.execute("SELECT * FROM audit ORDER BY seq")
    ]
