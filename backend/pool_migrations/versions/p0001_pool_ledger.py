"""Independent, additive server-dialer ledger. No legacy data changes."""
from alembic import op

revision = 'p0001_pool_ledger'
down_revision = None
branch_labels = depends_on = None


def upgrade():
    op.execute(r'''
    CREATE TABLE staging.pool_attempts (
        id uuid PRIMARY KEY,
        account_sid text NOT NULL CHECK(account_sid ~ '^AC[0-9a-fA-F]{32}$'),
        campaign_id uuid NOT NULL REFERENCES staging.campaigns(id),
        contact_id uuid NOT NULL REFERENCES staging.contacts(id),
        destination text NOT NULL CHECK(destination ~ '^\+[1-9][0-9]{8,14}$'),
        actor_id uuid REFERENCES staging.identity_users(id),
        call_sid text UNIQUE CHECK(call_sid ~ '^CA[0-9a-fA-F]{32}$'),
        state text NOT NULL CHECK(state IN ('planned','dispatching','uncertain','ringing','screening',
            'offered','connected','ending','finished')),
        revision bigint NOT NULL CHECK(revision>=0),
        snapshot jsonb NOT NULL CHECK(jsonb_typeof(snapshot)='object'),
        created_at timestamptz NOT NULL,
        finished_at timestamptz,
        CHECK((state='finished')=(finished_at IS NOT NULL)),
        CHECK(snapshot->>'id'=id::text AND snapshot->>'account_sid'=account_sid
            AND snapshot->>'state'=state AND (snapshot->>'revision')::bigint=revision)
    );
    CREATE UNIQUE INDEX pool_active_destination ON staging.pool_attempts(account_sid,destination)
        WHERE state<>'finished';
    CREATE UNIQUE INDEX pool_active_actor ON staging.pool_attempts(actor_id)
        WHERE state<>'finished' AND actor_id IS NOT NULL;
    CREATE INDEX pool_active_account ON staging.pool_attempts(account_sid,created_at,id)
        WHERE state<>'finished';
    CREATE INDEX pool_contact_history ON staging.pool_attempts(contact_id,created_at DESC,id DESC);
    CREATE TABLE staging.pool_events (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        attempt_id uuid NOT NULL REFERENCES staging.pool_attempts(id),
        revision bigint NOT NULL CHECK(revision>=0),
        state text NOT NULL,
        action text NOT NULL CHECK(action IN ('none','originate','screen','assign','bridge','end_call','reconcile')),
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        UNIQUE(attempt_id,revision)
    );
    CREATE TABLE staging.pool_commands (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        attempt_id uuid NOT NULL REFERENCES staging.pool_attempts(id),
        revision bigint NOT NULL CHECK(revision>0),
        action text NOT NULL CHECK(action IN ('originate','screen','assign','bridge','end_call','reconcile')),
        state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','taken','done','obsolete','uncertain')),
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        taken_at timestamptz,
        completed_at timestamptz,
        UNIQUE(attempt_id,revision,action)
    );
    CREATE INDEX pool_pending_commands ON staging.pool_commands(id) WHERE state='pending';
    REVOKE DELETE,TRUNCATE ON staging.pool_attempts,staging.pool_commands FROM ut_staging_runtime;
    REVOKE UPDATE,DELETE,TRUNCATE ON staging.pool_events FROM ut_staging_runtime;
    REVOKE INSERT,UPDATE,DELETE,TRUNCATE ON staging.pool_alembic_version FROM ut_staging_runtime;
    ''')


def downgrade():
    # Operational rollback is disable/drain + the old runtime. Never delete
    # customer call history or forget an uncertain external side effect.
    raise RuntimeError('Preserve dialer calls and commands; disable and drain instead of deleting history')
