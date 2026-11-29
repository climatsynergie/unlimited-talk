"""Additive, private pacing telemetry and bounded campaign history reads."""
from alembic import op
revision='p0003_pool_pacing'
down_revision='p0002_pool_runtime'
branch_labels=depends_on=None

def upgrade():
    op.execute(r'''
    CREATE INDEX pool_campaign_recent ON staging.pool_attempts(account_sid,campaign_id,created_at DESC,id DESC);
    CREATE INDEX pool_pacing_answered_recent ON staging.pool_attempts(account_sid,campaign_id,finished_at DESC,id DESC)
        WHERE state='finished' AND snapshot->>'answered_at' IS NOT NULL
        AND snapshot->>'decision' IS DISTINCT FROM 'machine';
    CREATE TABLE staging.pool_pacing (
        account_sid text NOT NULL CHECK(account_sid ~ '^AC[0-9a-fA-F]{32}$'),
        campaign_id uuid NOT NULL REFERENCES staging.campaigns(id),
        snapshot jsonb NOT NULL CHECK(jsonb_typeof(snapshot)='object'),
        updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY(account_sid,campaign_id)
    );
    REVOKE DELETE,TRUNCATE ON staging.pool_pacing FROM ut_staging_runtime;
    ''')

def downgrade():
    raise RuntimeError('Preserve pacing and call evidence; roll back the runtime without dropping history')
