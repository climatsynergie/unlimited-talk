"""Read-only deployed-source proof and in-memory XML test; no DB/provider I/O."""
import hashlib,json,re,subprocess,sys
from pathlib import Path

revision=sys.argv[1]
assert re.fullmatch('[a-f0-9]{40}',revision)
root=Path(__file__).resolve().parents[2]
source=subprocess.check_output(['git','show',revision+':backend/app/telephony/pool/hooks.py'],cwd=root)
digest=hashlib.sha256(source).hexdigest()
program='''import hashlib,json,os
from datetime import datetime,timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch,MagicMock
from uuid import uuid4
from xml.etree import ElementTree as ET
from app.telephony.pool import core,hooks
from app.telephony.vmhunter_screen import GREETING
assert os.environ['APP_REVISION']==EXPECTED_REVISION
assert hashlib.sha256(Path(hooks.__file__).read_bytes()).hexdigest()==EXPECTED_DIGEST
now=datetime.now(timezone.utc)
row=core.dispatch(core.Attempt(uuid4(),'AC'+'a'*32,uuid4(),uuid4(),'+14165550001','+14165550002',now)).attempt
row=core.parent_status(row,account_sid=row.account_sid,call_sid='CA'+'b'*32,status='in-progress',sequence=1,now=now).attempt
profile=SimpleNamespace(public_origin='https://qa.invalid')
context={};result=MagicMock();result.scalar_one.return_value=None
with patch.object(hooks,'query',return_value=result),patch.object(hooks.runtime,'context',return_value=context),patch.object(hooks.runtime,'now',return_value=now),patch.object(hooks.runtime,'update_context',side_effect=lambda db,id,v:context.update(v)):
 xml=ET.fromstring(hooks.greeting(object(),profile,row))
 assert [v.tag for v in xml]==['Say','Redirect']
 assert xml.find('Say').text==GREETING
 assert xml.find('Say').attrib==dict(language='fr-CA',voice='Polly.Chantal')
 assert xml.find('Redirect').text==profile.public_origin+'/api/telephony/twilio/pool-wait/'+str(row.id)
 assert xml.find('Redirect').attrib==dict(method='POST')
 assert hooks.greeting(object(),profile,row) is None
print(json.dumps(dict(status='PASS',revision=os.environ['APP_REVISION'],source_digest_matches=True,
 synthetic_xml=True,french_opening=True,repeated_opening_denied=True,
 production_database_queries=0,provider_requests=0,real_calls_created=0,
 actual_audio_playback_verified=False)))
'''.replace('EXPECTED_REVISION',repr(revision)).replace('EXPECTED_DIGEST',repr(digest))
result=subprocess.run(['ssh','-i','/home/codexdev/.ssh/unlimited-talk-staging','-o','IdentitiesOnly=yes',
 '-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=10','root@143.198.41.24',
 'docker exec -i unlimited-talk-staging-managed-api-1 python -'],input=program,text=True,capture_output=True,timeout=45)
if result.returncode:
 print(result.stderr[-2000:]);raise SystemExit(result.returncode)
print(json.dumps(json.loads(result.stdout)))
