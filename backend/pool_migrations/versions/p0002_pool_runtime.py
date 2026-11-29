"""Leased agent pool, caller context and actorless media analysis."""
from alembic import op
revision='p0002_pool_runtime'
down_revision='p0001_pool_ledger'
branch_labels=depends_on=None

def upgrade():
    op.execute(r'''
    ALTER TABLE staging.pool_attempts ADD COLUMN context jsonb NOT NULL DEFAULT '{}',
        ADD COLUMN intent_id uuid UNIQUE REFERENCES staging.voice_intents(id),
        ADD COLUMN bridge_emitted_at timestamptz,ADD COLUMN accepted_at timestamptz,
        ADD COLUMN last_child_sequence integer NOT NULL DEFAULT -1,
        ADD COLUMN reconciled_at timestamptz;
    CREATE TABLE staging.pool_agents (
        actor_id uuid PRIMARY KEY REFERENCES staging.identity_users(id),
        registration_id uuid NOT NULL REFERENCES staging.inbound_registrations(id),
        campaign_id uuid NOT NULL REFERENCES staging.campaigns(id),
        session_hash text NOT NULL CHECK(session_hash ~ '^[a-f0-9]{64}$'),
        mode text NOT NULL CHECK(mode IN ('ready','paused','stopped')),
        generation bigint NOT NULL DEFAULT 1 CHECK(generation>0),
        ready_since timestamptz NOT NULL DEFAULT clock_timestamp(),
        last_planned_at timestamptz,
        updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    CREATE TABLE staging.pool_analyses (
        attempt_id uuid PRIMARY KEY REFERENCES staging.pool_attempts(id),
        account_sid text NOT NULL CHECK(account_sid ~ '^AC[0-9a-fA-F]{32}$'),
        call_sid text NOT NULL CHECK(call_sid ~ '^CA[0-9a-fA-F]{32}$'),
        pilot_id uuid NOT NULL,nonce text NOT NULL UNIQUE CHECK(nonce ~ '^[a-f0-9]{32}$'),
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        result_at timestamptz,status text,cause text,
        stop_confirmed boolean NOT NULL DEFAULT false,
        audio_stats jsonb,cleanup_verified_at timestamptz,
        CHECK((result_at IS NULL)=(status IS NULL)),
        CHECK(NOT stop_confirmed OR result_at IS NOT NULL)
    );
    CREATE TABLE staging.pool_runtime (
        singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
        worker_revision text NOT NULL,observer_revision text NOT NULL,
        heartbeat_at timestamptz NOT NULL DEFAULT clock_timestamp()
    );
    CREATE INDEX pool_analysis_recent ON staging.pool_analyses(account_sid,created_at DESC);
    CREATE INDEX pool_analysis_inflight ON staging.pool_analyses(account_sid,created_at) WHERE result_at IS NULL;
    CREATE INDEX pool_analysis_cleanup ON staging.pool_analyses(account_sid,created_at)
        WHERE NOT stop_confirmed AND cleanup_verified_at IS NULL;
    REVOKE DELETE,TRUNCATE ON staging.pool_agents,staging.pool_analyses,staging.pool_runtime FROM ut_staging_runtime;
    ''')

def downgrade():
    raise RuntimeError('Preserve dialer calls and commands; disable and drain instead of deleting history')
