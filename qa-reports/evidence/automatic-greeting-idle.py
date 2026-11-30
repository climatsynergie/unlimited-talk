import json,subprocess
program="""import json
from app.database import make_engine
from app.identity.service import query
engine=make_engine(pool_size=1)
with engine.connect() as db:
 query(db,'SET TRANSACTION READ ONLY')
 query(db,\"SET LOCAL statement_timeout='3000ms'\")
 checks={
 'outgoing':\"SELECT count(*) FROM staging.voice_intents WHERE state IN ('reserved','authorized','ringing','answered') AND (state<>'reserved' OR expires_at>clock_timestamp())\",
 'incoming':\"SELECT count(*) FROM staging.inbound_calls WHERE state<>'finished' OR EXISTS(SELECT 1 FROM staging.inbound_offers o WHERE o.call_id=inbound_calls.id AND o.state<>'finished')\",
 'classic_dialers':\"SELECT count(*) FROM staging.voice_dialer_sessions WHERE mode IN ('running','booking') AND lease_until>clock_timestamp()\",
 'ready_shared_agents':\"SELECT count(*) FROM staging.pool_agents WHERE mode='ready'\",
 'shared_attempts':\"SELECT count(*) FROM staging.pool_attempts WHERE state<>'finished'\"}
 values={k:query(db,v).scalar_one() for k,v in checks.items()}
 print(json.dumps(dict(read_only=True,real_calls_created=0,**values)))
engine.dispose()
"""
r=subprocess.run(['ssh','-i','/home/codexdev/.ssh/unlimited-talk-staging','-o','IdentitiesOnly=yes','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','root@143.198.41.24','docker exec -i unlimited-talk-staging-managed-api-1 python -'],input=program,text=True,capture_output=True,timeout=30)
print(r.stdout if not r.returncode else r.stderr[-1500:]);raise SystemExit(r.returncode)
