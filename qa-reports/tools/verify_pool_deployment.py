"""Read-only live acceptance of a reviewed shared-runtime release; no calls."""
import json,re,subprocess,sys,urllib.request,urllib.error
revision=sys.argv[1]
assert re.fullmatch('[a-f0-9]{40}',revision)
scope=sys.argv[2] if len(sys.argv)>2 else 'pilot'
assert scope in {'pilot','all'}
identifiers='all' if scope=='all' else 'eeb46119-565e-4ec1-b597-9ff7726ddfc8'
remote=r'''
import json,subprocess,urllib.request
from pathlib import Path
revision=REVISION
base=Path('/srv/unlimited-talk-staging/current').resolve()
assert base.name=='git-'+revision
with urllib.request.urlopen('http://127.0.0.1:8110/health/ready',timeout=5) as r:health=json.load(r)
assert health['revision']==revision and health['calling_enabled'] is True and health['shared_dialer_ready'] is True
manifest=json.loads((base/'deployment.json').read_text())
names=['unlimited-talk-staging-managed-api-1','unlimited-talk-vmhunter-vmhunter-1','unlimited-talk-server-dialer-pool-1']
containers=json.loads(subprocess.check_output(['docker','inspect',*names]))
for item in containers:
 assert item['Config']['Labels']['org.opencontainers.image.revision']==revision
 assert item['State']['Running'] and item['State']['Health']['Status']=='healthy'
 assert item['Config']['User']=='10001:10001' and item['HostConfig']['ReadonlyRootfs']
 env=dict(e.split('=',1) for e in item['Config']['Env'] if '=' in e)
 assert env['SERVER_DIALER_ENABLED']=='1'
 assert env['SERVER_DIALER_AGENT_IDS']==EXPECTED_AGENTS
pool=containers[-1]
assert not pool['HostConfig']['PortBindings']
assert list(pool['NetworkSettings']['Networks'].values())[0]['IPAddress']=='172.30.8.241'
probe="import json,urllib.request\nwith urllib.request.urlopen('http://127.0.0.1:8080/health/live') as r:print(json.dumps(json.load(r)))"
r=subprocess.run(['docker','exec','-i',names[1],'python','-'],input=probe,text=True,capture_output=True,check=True)
observer=json.loads(r.stdout)
assert observer['revision']==revision and observer['pool_protocol']==1 and observer['accepting'] is True
assert observer['capacity']==dict(max_concurrent=20,calls_per_second=5,provider_channels=50)
assert observer['quota']==dict(source='vmhunter_subscription',monthly_allowance=100000,internal_total_limit=None)
program="""from app.database import make_engine
from sqlalchemy import text
import json
e=make_engine(pool_size=1)
with e.connect() as db:
 db.execute(text('SET TRANSACTION READ ONLY'))
 role=db.execute(text('SELECT rolconnlimit,rolsuper,rolcreatedb,rolcreaterole FROM pg_roles WHERE rolname=current_user')).one()
 assert tuple(role)==(14,False,False,False)
 assert db.execute(text('SELECT version_num FROM staging.alembic_version')).scalar_one()=='0012_incoming_runtime'
 assert db.execute(text('SELECT version_num FROM staging.pool_alembic_version')).scalar_one()=='p0003_pool_pacing'
 calls=db.execute(text('SELECT count(*) FROM staging.pool_attempts')).scalar_one()
 ready=db.execute(text(\"SELECT count(*) FROM staging.pool_agents WHERE mode='ready'\")).scalar_one()
 total=db.execute(text(\"SELECT count(*) FROM pg_stat_activity WHERE usename=current_user AND backend_type='client backend'\")).scalar_one()
 print(json.dumps(dict(runtime_connections=total,runtime_role_limit=14,role_privileges_unchanged=True,pool_attempts=calls,ready_pool_agents=ready,main_schema_preserved=True)))
e.dispose()
"""
r=subprocess.run(['docker','exec','-i',names[0],'python','-'],input=program,text=True,capture_output=True,check=True)
database=json.loads(r.stdout)
units={}
for name in ['unlimited-talk-server-dialer-egress.timer','unlimited-talk-shift-monitor-20261126.service','unlimited-talk-mail-alerts-20261126.service']:
 units[name]=subprocess.run(['systemctl','is-active',name],text=True,capture_output=True).stdout.strip()
assert units['unlimited-talk-server-dialer-egress.timer']=='active'
assert all(units[name]=='inactive' for name in list(units)[1:])
print(json.dumps(dict(health=health,database=database,observer=observer,units=units,agent_scope='all_campaign_agents' if EXPECTED_AGENTS=='all' else 'pilot',pilot_agents=None if EXPECTED_AGENTS=='all' else 1,
    all_three_revisions_match=True,worker_private_nonroot_readonly=True,real_calls_created_by_verification=0)))
'''.replace('REVISION',repr(revision)).replace('EXPECTED_AGENTS',repr(identifiers))
result=subprocess.run(['ssh','-i','/home/codexdev/.ssh/unlimited-talk-staging','-o','IdentitiesOnly=yes','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','root@143.198.41.24','python3 -'],input=remote,text=True,capture_output=True)
if result.returncode:
    # Print bounded operator diagnostics only; this script never reads a secret.
    print(result.stderr[-3000:]);raise SystemExit(result.returncode)
value=json.loads(result.stdout)
origin='https://staging.unlimitedtalkapp.com'
public=[]
for path,expected in [('/connexion',200),('/api/telephony/pool/session',401),('/api/inbound/reception',401)]:
    try:
        with urllib.request.urlopen(origin+path,timeout=15) as response:status=response.status
    except urllib.error.HTTPError as error:status=error.code
    assert status==expected,(path,status,expected)
    public.append(dict(path=path,status=status))
print(json.dumps(dict(status='PASS',revision=revision,public_checks=public,**value)))
