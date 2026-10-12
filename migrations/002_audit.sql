CREATE TABLE audit (
    seq BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tool TEXT NOT NULL,
    arguments JSONB NOT NULL,
    result JSONB NOT NULL,
    observation JSONB NOT NULL,
    effects JSONB NOT NULL DEFAULT '[]',
    fault TEXT,
    delivery INTEGER NOT NULL CHECK (delivery > 0)
);

CREATE FUNCTION audit_row_effect() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    audit_seq TEXT := current_setting('workbench.audit_seq', true);
    prior JSONB := '{}';
    current_row JSONB := '{}';
    subject JSONB;
    changed JSONB;
    action TEXT := lower(TG_OP);
    payment TEXT;
BEGIN
    IF audit_seq IS NULL OR audit_seq = '' THEN
        RETURN NULL;
    END IF;
    IF TG_OP <> 'INSERT' THEN
        prior := to_jsonb(OLD);
    END IF;
    IF TG_OP <> 'DELETE' THEN
        current_row := to_jsonb(NEW);
    END IF;
    IF TG_TABLE_NAME = 'idempotency_keys' AND TG_OP <> 'DELETE' THEN
        IF current_row->>'response' IS NULL THEN
            RETURN NULL;
        END IF;
        IF prior->>'response' IS NULL THEN
            prior := '{}';
            action := 'insert';
        END IF;
    END IF;
    subject := CASE WHEN TG_OP = 'DELETE' THEN prior ELSE current_row END;
    SELECT jsonb_agg(field ORDER BY field) INTO changed
      FROM jsonb_object_keys(prior || current_row) AS fields(field)
      WHERE prior -> field IS DISTINCT FROM current_row -> field;
    IF changed IS NULL THEN
        RETURN NULL;
    END IF;
    payment := subject->>'payment_id';
    IF TG_TABLE_NAME = 'ledger_entries' THEN
        SELECT payment_id INTO payment FROM journal_transactions WHERE id = subject->>'journal_id';
    ELSIF TG_TABLE_NAME = 'idempotency_keys' THEN
        payment := subject->'response'->>'payment_id';
    END IF;
    UPDATE audit SET effects = effects || jsonb_build_array(jsonb_strip_nulls(jsonb_build_object(
        'table', TG_TABLE_NAME, 'key', subject->TG_ARGV[0], 'operation', action,
        'fields', changed, 'payment_id', payment
    ))) WHERE seq = audit_seq::bigint;
    RETURN NULL;
END $$;
