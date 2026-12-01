"""New internal-only PostgreSQL, synthetic secrets/data, zero telephony egress.

Uses an existing local dependency image only as the Python environment. Mounts
this checkout's source/migrations read-only, so evidence tests the actual branch.
Never connects to the managed DB, starts a web route, or touches other projects.
"""
import json
import os
import base64
import io,tarfile
from pathlib import Path
import secrets
import subprocess
import tempfile
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
IMAGE = os.environ.get('SERVER_POOL_TEST_IMAGE', 'unlimited-talk-staging-api:foundation')
browser='--browser' in sys.argv
proof='server-dialer-runtime-integration.py' if browser else sys.argv[1] if len(sys.argv)>1 else 'server-dialer-pool-integration.py'
assert proof in {'server-dialer-pool-integration.py','server-dialer-runtime-integration.py','server-dialer-pacing-integration.py','server-dialer-two-line-integration.py','server-dialer-team-integration.py','server-dialer-workspace-integration.py','shift-search-integration.py'}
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
    if proof=='server-dialer-pool-integration.py' and not browser:
        revision='e666b02ada0ed5bc9e1be24b50dcd77aa6b15088'
        if subprocess.run(['git','cat-file','-e',revision+'^{commit}'],cwd=ROOT,capture_output=True).returncode:
            subprocess.run(['git','fetch','--depth=1','origin',revision],cwd=ROOT,check=True)
        archive=subprocess.check_output(['git','archive',revision,'backend/app'],cwd=ROOT)
        previous=home/'previous'
        with tarfile.open(fileobj=io.BytesIO(archive)) as stream:stream.extractall(previous,filter='data')
        volumes.append(str(previous/'backend/app')+':/previous/app:ro')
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
        'proof': dict(base, command=['python','/tests/'+proof]),
    }, networks={'isolated': {'internal': True}}, secrets=secret_defs)
    if proof=='shift-search-integration.py':
        definition['services']['db']['tmpfs']=['/var/lib/postgresql:rw,size=2g']
        definition['services']['db']['mem_limit']='3072m'
        definition['services']['migrate']={**base,'command':['alembic','upgrade','head']}
        definition['services']['proof']['environment']=env|dict(DB_USER='ut_staging_runtime',DB_PASSWORD_FILE='/run/secrets/runtime_password')
        definition['services']['proof']['volumes']=[*volumes,str(ROOT/'scripts')+':/scripts:ro']
        definition['services']['proof']['depends_on']={'migrate':{'condition':'service_completed_successfully'}}
    if browser:
        assert (ROOT/'frontend/dist/index.html').is_file(),'Build the actual UI before browser QA'
        token=secrets.token_hex(32)
        definition['services']['proof']['environment']=env|dict(POOL_BROWSER_FIXTURE='1',QA_FIXTURE_TOKEN=token,APP_ORIGIN='https://localhost:18443')
        definition['services']['proof']['volumes']=[*volumes,str(ROOT/'frontend/dist')+':/app/web:ro']
        # Match the app's real gateway boundary: only Nginx has an ingress
        # network. The application/database still have no external egress.
        nginx=home/'nginx.conf'
        nginx.write_text('server { listen 8080; location / { proxy_pass http://proof:18101; proxy_set_header Host $http_host; proxy_read_timeout 30s; } }\n')
        nginx.chmod(0o644)
        definition['networks']['browser-ingress']={}
        definition['services']['gateway']=dict(image=config['services']['gateway']['image'],
            networks=['isolated','browser-ingress'],ports=['127.0.0.1:18502:8080'],
            volumes=[str(nginx)+':/etc/nginx/conf.d/default.conf:ro'],read_only=True,
            tmpfs=['/tmp:rw,noexec,nosuid,size=16m'],cap_drop=['ALL'],
            security_opt=['no-new-privileges:true'],depends_on={'proof':{'condition':'service_started'}})
    path = home / 'compose.json'
    path.write_text(json.dumps(definition))
    command = ['sudo','-n','docker','compose','--env-file','/dev/null',
               '--project-directory',str(ROOT),'-f',str(path)]
    try:
        if browser:
            subprocess.run([*command,'up','-d','gateway'],check=True,timeout=90)
            from pool_browser import run
            try:run(ROOT,home,token)
            except BaseException:
                subprocess.run([*command,'logs','--tail','80','proof'],check=False,timeout=15)
                raise
        else:subprocess.run([*command,'run','--rm','proof'],check=True,timeout=180)
    finally:
        subprocess.run([*command,'down'],check=True,timeout=30)
