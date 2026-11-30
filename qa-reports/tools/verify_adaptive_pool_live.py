"""Read-only release checks. No media registration, planning or provider calls."""
import hashlib,json,re,subprocess,sys,urllib.request

revision=sys.argv[1]
assert re.fullmatch('[a-f0-9]{40}',revision)
program='''import hashlib,json,os,re,time
from pathlib import Path
from app.database import make_engine
from app.identity.service import query
from app.telephony.configuration import load_profile
from app.telephony.pool import config,pacing,presence,runtime
assert os.environ['APP_REVISION']==__EXPECTED__
assert runtime.POLICY.screen_deadline_ms==4000
assert pacing.decide(ready=1,participants=1,pending=0).target==2
profile=load_profile();assert profile.max_concurrent_calls==20
engine=make_engine(pool_size=1)
with engine.connect() as db:
 query(db,'SET TRANSACTION READ ONLY');query(db,"SET LOCAL statement_timeout='1500ms'");query(db,'SET LOCAL jit=off')
 assert config.operational(db) and pacing.installed(db)
 indexes=set(query(db,"SELECT indexname FROM pg_indexes WHERE schemaname='staging' AND indexname IN ('pool_campaign_recent','pool_pacing_answered_recent')").scalars())
 assert indexes=={'pool_campaign_recent','pool_pacing_answered_recent'}
 stamp=runtime.now(db);results=[]
 for campaign in config.campaigns():
  started=time.monotonic();stats=pacing.observations(db,profile.account_sid,campaign,stamp)
  elapsed=(time.monotonic()-started)*1000
  assert elapsed<1500
  row=query(db,"SELECT snapshot,clock_timestamp()-updated_at AS age FROM staging.pool_pacing WHERE account_sid=:account AND campaign_id=:campaign",account=profile.account_sid,campaign=campaign).mappings().one()
  assert row['snapshot']['revision']==os.environ['APP_REVISION'] and row['age'].total_seconds()<10
  assert 0<=row['snapshot']['target_calls']<=20
  results.append(dict(campaign=str(campaign),observations_ms=round(elapsed,1),samples=stats['samples'],
   heartbeat_age_seconds=round(row['age'].total_seconds(),1),reason=row['snapshot']['reason']))
engine.dispose()
html=Path('/app/web/index.html').read_text()
asset=re.search(r'<script[^>]*src="(/assets/[^"<>]+\\.js)"',html).group(1)
assert '..' not in asset
digest=hashlib.sha256((Path('/app/web')/asset.lstrip('/')).read_bytes()).hexdigest()
print(json.dumps(dict(revision=os.environ['APP_REVISION'],read_only=True,screening_deadline_ms=runtime.POLICY.screen_deadline_ms,
 global_call_cap=20,solo_target_calls=2,indexes_verified=True,campaigns=results,asset=asset,asset_sha256=digest,real_calls_created=0)))
'''.replace('__EXPECTED__',repr(revision))
result=subprocess.run(['ssh','-i','/home/codexdev/.ssh/unlimited-talk-staging','-o','IdentitiesOnly=yes',
 '-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','root@143.198.41.24',
 'docker exec -i unlimited-talk-staging-managed-api-1 python -'],input=program,text=True,capture_output=True,timeout=40)
if result.returncode:
    print(result.stderr[-2500:]);raise SystemExit(result.returncode)
data=json.loads(result.stdout)
with urllib.request.urlopen('https://staging.unlimitedtalkapp.com'+data['asset'],timeout=15) as response:
    assert response.status==200
    assert hashlib.sha256(response.read()).hexdigest()==data['asset_sha256']
print(json.dumps(dict(status='PASS',public_asset_matches_release=True,**data)))
