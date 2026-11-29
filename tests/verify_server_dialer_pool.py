"""New internal-only PostgreSQL, synthetic secrets/data, zero telephony egress.

Uses an existing local dependency image only as the Python environment. Mounts
this checkout's source/migrations read-only, so evidence tests the actual branch.
Never connects to the managed DB, starts a web route, or touches other projects.
"""
import json
import os
import base64
from pathlib import Path
import secrets
import subprocess
import tempfile
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
IMAGE = os.environ.get('SERVER_POOL_TEST_IMAGE', 'unlimited-talk-staging-api:foundation')
with tempfile.TemporaryDirectory(prefix='ut-pool-proof-') as folder:
    home = Path(folder)
    secret_defs = {}
    for name in ('postgres_password', 'migrator_password', 'runtime_password', 'identity_key'):
        path = home / name
        path.write_text(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
                        if name == 'identity_key' else secrets.token_urlsafe(48))
        path.chmod(0o444)
        secret_defs[name] = {'file': str(path)}
    env = dict(APP_ENV='staging', COMMUNICATIONS_MODE='disabled', DB_HOST='db',
               DB_NAME='unlimited_talk_staging', DB_USER='ut_staging_migrator',
               DB_PASSWORD_FILE='/run/secrets/migrator_password', PYTHONPATH='/app',
               IDENTITY_KEY_FILE='/run/secrets/identity_key', APP_ORIGIN='http://127.0.0.1:8110')
    volumes = [str(ROOT/'backend/app')+':/app/app:ro',
               str(ROOT/'backend/migrations')+':/app/migrations:ro',
               str(ROOT/'backend/alembic.ini')+':/app/alembic.ini:ro',
               str(ROOT/'backend/pool_migrations')+':/app/pool_migrations:ro',
               str(ROOT/'backend/pool-alembic.ini')+':/app/pool-alembic.ini:ro',
               str(ROOT/'tests')+':/tests:ro']
    base = dict(image=IMAGE, user='10001:10001', read_only=True, working_dir='/app',
                tmpfs=['/tmp:rw,noexec,nosuid,size=32m'], cap_drop=['ALL'],
                security_opt=['no-new-privileges:true'], mem_limit='384m',
                environment=env, secrets=list(secret_defs), volumes=volumes,
                networks=['isolated'], depends_on={'db': {'condition': 'service_healthy'}})
    # Read the committed, pinned database image without needing secret files
    # from any other checkout or operating deployment.
    config = json.loads(subprocess.check_output(['sudo','-n','docker','compose',
        '--project-directory',str(ROOT),'-f',str(ROOT/'compose.yaml'),'config','--format','json']))
    definition = dict(name='ut-pool-proof-'+uuid4().hex[:12], services={
        'db': dict(image=config['services']['db']['image'], networks=['isolated'],
                   environment={'POSTGRES_DB':'unlimited_talk_staging', 'POSTGRES_PASSWORD_FILE':'/run/secrets/postgres_password'},
                   secrets=list(secret_defs), tmpfs=['/var/lib/postgresql:rw,size=256m'], mem_limit='768m',
                   volumes=[str(ROOT/'scripts/init-db.sh')+':/docker-entrypoint-initdb.d/10-roles.sh:ro'],
                   healthcheck={'test':['CMD','pg_isready','-U','postgres','-d','unlimited_talk_staging'],
                                'interval':'2s','timeout':'2s','retries':30}),
        'proof': dict(base, command=['python','/tests/server-dialer-pool-integration.py']),
    }, networks={'isolated': {'internal': True}}, secrets=secret_defs)
    path = home / 'compose.json'
    path.write_text(json.dumps(definition))
    command = ['sudo','-n','docker','compose','--env-file','/dev/null',
               '--project-directory',str(ROOT),'-f',str(path)]
    try:
        subprocess.run([*command,'run','--rm','proof'],check=True,timeout=180)
    finally:
        subprocess.run([*command,'down'],check=True,timeout=30)
