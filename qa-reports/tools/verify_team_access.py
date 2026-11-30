"""Read-only all-agent availability check; no login, media, planning or calls."""
import ast,json,re,subprocess,sys

revision=sys.argv[1]
assert re.fullmatch('[a-f0-9]{40}',revision)
program='''import json,os
from app.database import make_engine
from app.identity.service import query
from app.telephony.configuration import load_profile
from app.telephony.pool import config,presence
assert os.environ['APP_REVISION']==EXPECTED
assert config.enabled() and config.agent_ids() is None
profile=load_profile()
engine=make_engine(pool_size=1)
with engine.connect() as db:
 query(db,'SET TRANSACTION READ ONLY')
 query(db,"SET LOCAL statement_timeout='2500ms'")
 query(db,'SET LOCAL jit=off')
 assert config.installed(db) and config.operational(db)
 actors=query(db,"SELECT id,role FROM staging.identity_users WHERE is_active AND role='agent'").mappings().all()
 expected=set(query(db,"""SELECT DISTINCT u.id FROM staging.identity_users u
  JOIN staging.campaign_agents a ON a.user_id=u.id AND a.is_active
  JOIN staging.campaigns c ON c.id=a.campaign_id AND c.is_active
  JOIN staging.voice_campaign_settings s ON s.campaign_id=c.id AND s.enabled
  WHERE u.is_active AND u.role='agent' AND c.id=ANY(CAST(:ids AS uuid[]))""",ids=list(config.campaigns())).scalars())
 actual=set();preserving=0
 for actor in actors:
  memberships=presence.memberships(db,actor,profile)
  if memberships:actual.add(actor['id'])
  preserving+=bool(query(db,"SELECT 1 FROM staging.voice_dialer_sessions WHERE actor_id=:actor AND mode IN ('running','booking') AND lease_until>clock_timestamp()",actor=actor['id']).first())
 ready=query(db,"SELECT count(*) FROM staging.pool_agents WHERE mode='ready'").scalar_one()
 assert actual==expected,'Authorized campaign agents are missing shared availability'
 print(json.dumps(dict(status='PASS',revision=os.environ['APP_REVISION'],read_only=True,
  agent_scope='all_campaign_agents',active_agents=len(actors),agents_with_available_shared_mode=len(actual),
  agents_without_eligible_campaign=len(actors)-len(actual),active_classic_sessions_preserved=preserving,
  ready_agents=ready,global_call_cap=profile.max_concurrent_calls,real_calls_created=0,registrations_created=0)))
engine.dispose()
'''.replace('EXPECTED',repr(revision))
ast.parse(program)
result=subprocess.run(['ssh','-i','/home/codexdev/.ssh/unlimited-talk-staging','-o','IdentitiesOnly=yes',
    '-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','root@143.198.41.24',
    'docker exec -i unlimited-talk-staging-managed-api-1 python -'],
    input=program,text=True,capture_output=True,timeout=45)
if result.returncode:
    print(result.stderr[-2000:]);raise SystemExit(result.returncode)
print(json.dumps(json.loads(result.stdout)))
