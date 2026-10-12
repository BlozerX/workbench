import hashlib

from psycopg.types.json import Jsonb

from environment.store import encode


class IdempotencyConflict(Exception):
    pass


def execute(db, operation, key, request, mutate):
    digest = hashlib.sha256(encode(request).encode()).hexdigest()
    reserved = db.execute(
        """INSERT INTO idempotency_keys (operation, key, request_hash)
           VALUES (%s, %s, %s) ON CONFLICT (operation, key) DO NOTHING RETURNING key""",
        (operation, key, digest),
    ).fetchone()
    if reserved is None:
        previous = db.execute(
            "SELECT request_hash, response FROM idempotency_keys WHERE operation = %s AND key = %s",
            (operation, key),
        ).fetchone()
        if previous["request_hash"] != digest:
            raise IdempotencyConflict("This idempotency key belongs to a different refund request.")
        return previous["response"]
    response = mutate()
    db.execute("UPDATE idempotency_keys SET response = %s WHERE operation = %s AND key = %s",
               (Jsonb(response), operation, key))
    return response
