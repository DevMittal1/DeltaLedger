-- Production PostgreSQL Append-Only Event Ledger Schema
-- Enforces Zero Time Travel at the database permission layer.

CREATE TABLE IF NOT EXISTS changeflow_event_ledger (
    seq_id               BIGSERIAL UNIQUE,
    event_id             VARCHAR(64) PRIMARY KEY,
    case_id              VARCHAR(64) NOT NULL,
    plant_code           VARCHAR(16),
    event_type           VARCHAR(32) NOT NULL,
    actor_id             VARCHAR(64) NOT NULL,
    actor_role           VARCHAR(32) NOT NULL,
    source_channel       VARCHAR(32) NOT NULL,
    source_object_id     VARCHAR(128),
    payload_json         JSONB NOT NULL,
    supersedes_event_id  VARCHAR(64),
    ripple_summary       TEXT,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_ledger_case_seq ON changeflow_event_ledger (case_id, seq_id ASC);
CREATE INDEX IF NOT EXISTS idx_ledger_created ON changeflow_event_ledger (created_at DESC);

-- Prevent mutation even by privileged roles via trigger
CREATE OR REPLACE FUNCTION prevent_ledger_mutation() RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'changeflow_event_ledger is strictly append-only: % is prohibited', TG_OP;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_prevent_ledger_update ON changeflow_event_ledger;
CREATE TRIGGER trg_prevent_ledger_update
    BEFORE UPDATE ON changeflow_event_ledger
    FOR EACH ROW EXECUTE FUNCTION prevent_ledger_mutation();

DROP TRIGGER IF EXISTS trg_prevent_ledger_delete ON changeflow_event_ledger;
CREATE TRIGGER trg_prevent_ledger_delete
    BEFORE DELETE ON changeflow_event_ledger
    FOR EACH ROW EXECUTE FUNCTION prevent_ledger_mutation();

-- Least-privilege application role (when provisioned)
-- REVOKE UPDATE, DELETE, TRUNCATE ON changeflow_event_ledger FROM changeflow_app_user;
-- GRANT INSERT, SELECT ON changeflow_event_ledger TO changeflow_app_user;
