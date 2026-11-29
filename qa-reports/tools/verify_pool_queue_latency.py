"""Read-only deployed queue probe. Never plans, originates or changes a contact."""
import ast,json,re,subprocess,sys
revision=sys.argv[1]
assert re.fullmatch('[a-f0-9]{40}',revision)
program='''import json,os,time
from app.database import make_engine
from app.identity.service import query
from app.telephony.configuration import load_profile
from app.telephony import dialer_service
from app.telephony.pool import presence,config
assert os.environ['APP_REVISION']==__EXPECTED_SHA__
engine=make_engine(pool_size=1);profile=load_profile()
with engine.connect() as db:
 query(db,'SET TRANSACTION READ ONLY')
 query(db,"SET LOCAL statement_timeout='1500ms'")
 assert config.operational(db)
 started=time.monotonic()
 free=presence.eligible(db)
 eligibility_ms=(time.monotonic()-started)*1000
 assert query(db,'SHOW jit').scalar_one()=='off'
 actor='eeb46119-565e-4ec1-b597-9ff7726ddfc8'
 row=query(db,'SELECT campaign_id,mode FROM staging.pool_agents WHERE actor_id=CAST(:id AS uuid)',id=actor).mappings().one()
 started=time.monotonic()
 candidate=next(dialer_service.candidates(db,dict(actor=actor,admin=False,account=profile.account_sid),row['campaign_id']),None)
 lookup_ms=(time.monotonic()-started)*1000
 assert eligibility_ms<1500 and lookup_ms<1500
 print(json.dumps(dict(status='PASS',revision=os.environ['APP_REVISION'],read_only=True,jit='off',agent_mode=row['mode'],
  eligible_agents=len(free),eligibility_ms=round(eligibility_ms,1),queue_lookup_ms=round(lookup_ms,1),
  candidate_found=candidate is not None,real_calls_created=0)))
engine.dispose()
'''.replace('__EXPECTED_SHA__',repr(revision))
ast.parse(program)
r=subprocess.run(['ssh','-i','/home/codexdev/.ssh/unlimited-talk-staging','-o','IdentitiesOnly=yes','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','root@143.198.41.24','docker exec -i unlimited-talk-staging-managed-api-1 python -'],input=program,text=True,capture_output=True,timeout=30)
if r.returncode:
    print(r.stderr[-2500:]);raise SystemExit(r.returncode)
print(json.dumps(json.loads(r.stdout)))
