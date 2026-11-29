"""Optional dialer bounded context; never advances the live app's schema marker."""
from alembic import context
from sqlalchemy import text
from app.database import make_engine

engine = make_engine()
try:
    with engine.connect() as connection:
        if connection.execute(text('SELECT current_user')).scalar_one() != 'ut_staging_migrator':
            raise RuntimeError('Pool migrations require the migration role')
        if connection.execute(text('SELECT version_num FROM staging.alembic_version')).scalar_one() != '0012_incoming_runtime':
            raise RuntimeError('Pool requires the verified incoming-runtime schema')
        # SQLAlchemy's implicit read transaction must finish before Alembic owns it.
        connection.commit()
        context.configure(connection=connection, target_metadata=None,
                          version_table='pool_alembic_version', version_table_schema='staging')
        with context.begin_transaction():
            context.run_migrations()
finally:
    engine.dispose()
