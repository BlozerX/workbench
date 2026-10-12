ALTER TABLE payments ADD COLUMN refunded_cents BIGINT NOT NULL DEFAULT 0
    CHECK (refunded_cents BETWEEN 0 AND amount_cents);

CREATE INDEX payments_order_idx ON payments(order_id);

CREATE TABLE refunds (
    id TEXT PRIMARY KEY,
    payment_id TEXT NOT NULL REFERENCES payments(id),
    amount_cents BIGINT NOT NULL CHECK (amount_cents > 0),
    reason TEXT NOT NULL CHECK (reason IN ('return_received', 'duplicate_charge')),
    status TEXT NOT NULL DEFAULT 'succeeded' CHECK (status = 'succeeded'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (id, payment_id)
);
CREATE INDEX refunds_payment_idx ON refunds(payment_id);

CREATE TABLE idempotency_keys (
    operation TEXT NOT NULL,
    key TEXT NOT NULL,
    id TEXT GENERATED ALWAYS AS (operation || ':' || key) STORED,
    request_hash TEXT NOT NULL,
    response JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (operation, key)
);

CREATE TABLE accounts (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL
);
INSERT INTO accounts VALUES ('cash_clearing', 'Cash clearing'), ('merchant_payable', 'Merchant payable');

CREATE TABLE journal_transactions (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('capture', 'refund')),
    payment_id TEXT NOT NULL REFERENCES payments(id),
    refund_id TEXT UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (refund_id, payment_id) REFERENCES refunds(id, payment_id),
    CHECK ((kind = 'refund') = (refund_id IS NOT NULL))
);
CREATE UNIQUE INDEX journal_capture_idx ON journal_transactions(payment_id) WHERE kind = 'capture';
CREATE INDEX journals_payment_idx ON journal_transactions(payment_id);

CREATE TABLE ledger_entries (
    id TEXT PRIMARY KEY,
    journal_id TEXT NOT NULL REFERENCES journal_transactions(id),
    account_id TEXT NOT NULL REFERENCES accounts(id),
    side TEXT NOT NULL CHECK (side IN ('debit', 'credit')),
    amount_cents BIGINT NOT NULL CHECK (amount_cents > 0),
    UNIQUE (journal_id, side),
    UNIQUE (journal_id, account_id)
);

CREATE FUNCTION check_journal_balance() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    journal TEXT;
    entry_count BIGINT;
    net NUMERIC;
BEGIN
    IF TG_TABLE_NAME = 'journal_transactions' THEN
        journal := NEW.id;
    ELSE
        journal := NEW.journal_id;
    END IF;
    SELECT count(*), sum(CASE side WHEN 'debit' THEN amount_cents ELSE -amount_cents END)
      INTO entry_count, net FROM ledger_entries WHERE journal_id = journal;
    IF entry_count <> 2 OR net <> 0 THEN
        RAISE EXCEPTION 'Journal % must have one equal debit and credit', journal USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER balanced_journal AFTER INSERT ON journal_transactions
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_journal_balance();
CREATE CONSTRAINT TRIGGER balanced_entries AFTER INSERT ON ledger_entries
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_journal_balance();

CREATE FUNCTION reject_ledger_rewrite() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Posted journals and ledger entries are append-only' USING ERRCODE = '23514';
END $$;
CREATE TRIGGER immutable_journal BEFORE UPDATE OR DELETE ON journal_transactions
    FOR EACH ROW EXECUTE FUNCTION reject_ledger_rewrite();
CREATE TRIGGER immutable_entry BEFORE UPDATE OR DELETE ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION reject_ledger_rewrite();
