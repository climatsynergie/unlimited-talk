"""Real HTTP + PG + signed synthetic provider, never a real phone call."""
import asyncio
from contextlib import asynccontextmanager
from concurrent.futures import ThreadPoolExecutor
import json,os,subprocess,threading,time
from urllib.parse import urlencode
import urllib.request,urllib.error
from unittest.mock import patch
from uuid import uuid4,UUID
from xml.etree import ElementTree as ET
from starlette.datastructures import FormData
from twilio.request_validator import RequestValidator
import uvicorn
from app.database import make_engine
from app.identity.service import query
from app.identity.security import COOKIE,CSRF_COOKIE,new_token,digest
from app.main import app,lifespan
from app.telephony import vmhunter as vm,completion
from app.telephony.twilio_voice import ManualVoiceProfile,webhook_url,incoming_identity
from app.telephony.pool import runtime,ledger,config,presence,hooks
from app.telephony.pool.worker import Worker
from app.telephony.pool.observer import Composite
from app.telephony.vmhunter_observer import Store,ProviderQuota

assert os.environ['DB_HOST']=='db' and os.environ['COMMUNICATIONS_MODE']=='disabled'
subprocess.run(['alembic','upgrade','head'],check=True)
subprocess.run(['alembic','-c','pool-alembic.ini','upgrade','head'],check=True)
os.environ.update(DB_USER='ut_staging_runtime',DB_PASSWORD_FILE='/run/secrets/runtime_password',SERVER_DIALER_ENABLED='1',SERVER_DIALER_AGENT_IDS='all',APP_REVISION='development')
engine=make_engine(pool_size=5)
profile=ManualVoiceProfile('AC'+uuid4().hex,'SK'+'b'*32,'c'*32,'AP'+'d'*32,
    'webhooks_sharedkey_'+'e'*26,'f'*32,'https://voice.example.invalid','+14165550100')
campaign=uuid4();number=uuid4();stages=[uuid4() for _ in range(3)]
pilot=vm.Pilot.parse(dict(version=4,pilot_id=str(uuid4()),enabled=True,mode='screen',campaign_ids=[str(campaign)],
    scope='campaign',agent_ids=[],test_numbers=[],max_analyses=1000,audio_approved=True,screening_approved=True))
policy_patch=patch.object(config,'policy',return_value=pilot);policy_patch.start()

@asynccontextmanager
async def fixture_lifespan(application):
    async with lifespan(application):
        application.state.voice_profile=profile
        application.state.voice_calling_enabled=True
        yield
app.router.lifespan_context=fixture_lifespan
server=uvicorn.Server(uvicorn.Config(app,host='0.0.0.0' if os.environ.get('POOL_BROWSER_FIXTURE')=='1' else '127.0.0.1',port=18101,log_level='warning',access_log=False))
thread=threading.Thread(target=server.run,daemon=True)
def start_server():
    thread.start()
    for _ in range(200):
        if server.started:break
        time.sleep(.025)
    assert server.started
base='http://127.0.0.1:18101'
def http(method,path,data=None,headers=None):
    req=urllib.request.Request(base+path,data=data,headers=headers or {},method=method)
    try:response=urllib.request.urlopen(req,timeout=10)
    except urllib.error.HTTPError as error:response=error
    with response:return response.status,response.read()
class Browser:
    def __init__(self):
        self.id=uuid4();self.token=new_token();self.csrf=new_token();self.registration=None
        with engine.begin() as db:
            query(db,"INSERT INTO staging.identity_users(id,email,display_name,role,password_hash) VALUES (:id,:email,'Pool agent','agent','unused')",id=self.id,email=str(self.id)+'@example.invalid')
            query(db,"INSERT INTO staging.identity_sessions(token_hash,csrf_hash,user_id,mfa_verified,expires_at) VALUES (:token,:csrf,:id,true,now()+interval '1 hour')",id=self.id,token=digest(self.token),csrf=digest(self.csrf))
    def request(self,method,path,body=None,expected=200):
        status,raw=http(method,path,json.dumps(body).encode() if body is not None else None,
            {'Cookie':COOKIE+'='+self.token+'; '+CSRF_COOKIE+'='+self.csrf,'X-CSRF-Token':self.csrf,'Origin':os.environ['APP_ORIGIN'],'Content-Type':'application/json'})
        assert status==expected,(method,path,status,expected,raw[:500])
        return json.loads(raw)
    def ready(self):
        data=self.request('POST','/api/inbound/reception/register',{'browser_id':str(uuid4())},201)
        self.registration=UUID(data['id'])
        self.request('PATCH','/api/inbound/reception/'+data['id'],dict(available=True,media_ready=True))
        self.request('POST','/api/telephony/pool/control',dict(action='start',registration_id=data['id'],campaign_id=str(campaign)))
    def actor(self):return dict(id=self.id,session_hash=digest(self.token),role='agent')

def signed(kind,identifier,fields,expected=200):
    params=FormData([('AccountSid',profile.account_sid),*fields.items()])
    url=webhook_url(profile,kind,identifier)
    sig=RequestValidator(profile.shared_key_secret).compute_signature(url,params)
    status,raw=http('POST',url.removeprefix(profile.public_origin),urlencode(list(params.multi_items())).encode(),
        {'Content-Type':'application/x-www-form-urlencoded','X-Twilio-Signature':sig,
         'X-Twilio-Webhooks-Signature-Settings':'key='+profile.shared_key_id+',algorithm=HMAC_SHA1'})
    assert status==expected,(kind,status,expected,raw[:500])
    return ET.fromstring(raw) if status==200 else None

agents=[Browser() for _ in range(3)]
contacts=[uuid4() for _ in range(8)]
with engine.begin() as db:
    query(db,"INSERT INTO staging.campaigns(id,name,timezone,created_by) VALUES (:id,'Runtime pool','America/Toronto',:actor)",id=campaign,actor=agents[0].id)
    for index,(stage,kind) in enumerate(zip(stages,['new','no_answer','other'])):
        query(db,'INSERT INTO staging.campaign_stages(id,campaign_id,name,kind,color,position) VALUES (:id,:campaign,:name,:kind,\'blue\',:position)',id=stage,campaign=campaign,name=kind,kind=kind,position=index)
    for index,kind in enumerate(['appointment','callback','non_interested','do_not_contact'],3):
        query(db,"INSERT INTO staging.campaign_stages(id,campaign_id,name,kind,color,position) VALUES (:id,:campaign,:name,:kind,'green',:position)",id=uuid4(),campaign=campaign,name=kind,kind=kind,position=index)
    for agent in agents:query(db,'INSERT INTO staging.campaign_agents(campaign_id,user_id,assigned_by) VALUES (:campaign,:actor,:actor)',campaign=campaign,actor=agent.id)
    query(db,"INSERT INTO staging.voice_numbers(id,account_sid,provider_sid,number,name,country,voice_enabled,verified_at) VALUES (:id,:account,:sid,:phone,'Synthetic','CA',true,clock_timestamp())",id=number,account=profile.account_sid,sid='PN'+uuid4().hex,phone=profile.caller_number)
    query(db,'INSERT INTO staging.voice_campaign_settings(campaign_id,enabled,default_number_id,updated_by) VALUES (:id,true,:number,:actor)',id=campaign,number=number,actor=agents[0].id)
    for index,contact in enumerate(contacts):
        query(db,'INSERT INTO staging.contacts(id,phone) VALUES (:id,:phone)',id=contact,phone='+1416555'+str(9000+index))
        query(db,'INSERT INTO staging.campaign_contacts(campaign_id,contact_id,stage_id) VALUES (:campaign,:contact,:stage)',campaign=campaign,contact=contact,stage=stages[0])
if os.environ.get('POOL_BROWSER_FIXTURE')=='1':
    from server_dialer_browser_fixture import serve
    serve(globals())
    raise SystemExit(0)
start_server()
if os.environ.get('POOL_WORKSPACE_FIXTURE')=='1':
    from workspace_fixture import run
    try:run(globals())
    finally:
        server.should_exit=True;thread.join(timeout=10);engine.dispose();policy_patch.stop()
    raise SystemExit(0)
if os.environ.get('POOL_TEAM_FIXTURE')=='1':
    from team_runtime_fixture import run
    try:run(globals())
    finally:
        server.should_exit=True;thread.join(timeout=10);engine.dispose();policy_patch.stop()
    raise SystemExit(0)
if os.environ.get('POOL_TWO_LINE_FIXTURE')=='1':
    from two_line_runtime_fixture import run
    try:run(globals())
    finally:
        server.should_exit=True;thread.join(timeout=10);engine.dispose();policy_patch.stop()
    raise SystemExit(0)
if os.environ.get('POOL_PACING_FIXTURE')=='1':
    from pacing_runtime_fixture import run
    from app.telephony.pool import pacing
    choose=pacing.decide
    # Keep executing the previous adaptive policy as a compatibility scenario;
    # the separate solo fixture exercises the production two-line default.
    try:
        with patch.object(pacing,'decide',side_effect=lambda **kw:choose(mode='adaptive',**kw)):
            run(globals())
    finally:
        server.should_exit=True;thread.join(timeout=10);engine.dispose();policy_patch.stop()
    raise SystemExit(0)
# A browser closed before consuming its reservation must never strand the
# actor's slot in the new server-only path. Keep the original audit history.
expired=uuid4()
with engine.begin() as db:
    query(db,"""INSERT INTO staging.voice_intents(id,actor_id,session_hash,profile_hash,account_sid,application_sid,
        caller_number,destination,created_at,expires_at) VALUES (:id,:actor,:session,:profile,:account,:application,
        :caller,'+14165550999',now()-interval '10 minutes',now()-interval '9 minutes')""",
        id=expired,actor=agents[0].id,session=digest(agents[0].token),profile='a'*64,account=profile.account_sid,
        application=profile.twiml_app_sid,caller=profile.caller_number)
for agent in agents:agent.ready()
with engine.begin() as db:
    query(db,'SET LOCAL jit=on')
    assert len(presence.eligible(db,campaign))==3
    assert query(db,'SHOW jit').scalar_one()=='off'
    from app.reporting.service import live
    assert sum(r['status']=='dialing' for r in live(db)['items'])==3
def plan():
    with engine.begin() as db:return runtime.plan_once(db,profile)
# Slow prospect discovery must never hold the authentication actor lock.
# Real HTTP GETs still authenticate under FOR UPDATE; reproduce the production
# contention using a deterministic barrier, not an arbitrary sleep.
with engine.connect() as db:
    selected=presence.eligible(db,campaign,planning=True)[0]['id']
selected_browser=next(a for a in agents if a.id==selected)
entered=threading.Event();release_search=threading.Event()
def slow_candidates(*args,**kwargs):
    entered.set()
    assert release_search.wait(8),'discovery barrier was never released'
    return iter(())
with ThreadPoolExecutor(max_workers=1) as pool:
    with patch.object(runtime.dialer_service,'candidates',side_effect=slow_candidates):
        pending=pool.submit(plan)
        assert entered.wait(3),'discovery did not reach the barrier'
        try:
            selected_browser.request('GET','/api/inbound/reception')
        finally:
            release_search.set()
            assert pending.result(timeout=10) is None
with ThreadPoolExecutor(max_workers=3) as pool:plans=list(pool.map(lambda _:plan(),range(3)))
assert len([p for p in plans if p])==3,'Concurrent planning did not admit three initial attempts'
plans.extend(plan() for _ in range(3))
assert len(plans)==6 and all(plans),'Three free agents must allow six total attempts'
with patch.object(runtime.dialer_service,'candidates',side_effect=AssertionError('queue search while every two-line credit is occupied')):
    assert plan() is None,'Two-line scheduling exceeded six credits'
# Keep the three additional, unlaunched credits in history, then release them
# before the existing three-call provider/recovery scenario below.
plans=sorted(plans,key=lambda r:r.created_at)
with engine.begin() as db:
    for spare in plans[3:]:runtime.reject_before_send(db,spare.id,'unused_fixture_credit')
plans=plans[:3]
with engine.connect() as db:
    assert query(db,'SELECT state FROM staging.voice_intents WHERE id=:id',id=expired).scalar_one()=='expired'
    assert query(db,"SELECT 1 FROM staging.voice_events WHERE intent_id=:id AND kind='expired'",id=expired).first()
plans=sorted(plans,key=lambda r:r.created_at)
class FakeCalls:
    async def create(self,row,seconds):
        assert 15<=seconds<=60
        return dict(sid='CA'+uuid4().hex,status='queued')
worker=Worker(engine,profile,FakeCalls(),None)
async def launch():
    for _ in range(3):
        with engine.begin() as db:job=ledger.take(db,profile.account_sid,calls_per_second=5)
        assert job['action']=='originate'
        await worker.execute(job)
asyncio.run(launch())
def read(identifier):
    with engine.connect() as db:return ledger.read(db,identifier)
first=read(plans[0].id)
params=dict(CallSid=first.call_sid,From=first.caller_number,To=first.destination,Direction='outbound-api',CallStatus='in-progress')
# The announcement uses additive context, not a new schema/snapshot. A failed
# transaction must roll back the claim and leave this call eligible to greet.
class RollbackGreeting(Exception):pass
try:
    with engine.begin() as db:
        pending=runtime.parent(db,profile,first.id,params|dict(AccountSid=profile.account_sid),answer=True)
        snapshot=ledger.encode(pending)
        assert ET.fromstring(hooks.greeting(db,profile,pending)).find('Say') is not None
        assert runtime.context(db,first.id).get('greeting_emitted_at')
        assert ledger.encode(ledger.read(db,first.id))==snapshot
        raise RollbackGreeting()
except RollbackGreeting:pass
with engine.connect() as db:
    assert not runtime.context(db,first.id).get('greeting_emitted_at')
    assert ledger.read(db,first.id).answered_at is None
store=Composite(Store(engine,profile,pilot,provider_quota=ProviderQuota(100000)))
def analyse(verdict='HUMAN',reason='HUMAN'):
    deadline=time.monotonic()+5
    while time.monotonic()<deadline:
        if read(first.id).state.value=='screening':break
        time.sleep(.01)
    payload=dict(intent_id=str(first.id),call_sid=first.call_sid,pilot_id=str(pilot.identifier))
    claim=store.claim(payload)
    assert claim,'Pool analysis was not admitted'
    store.result(claim,vm.Result(verdict,reason),stop_confirmed=True)
with ThreadPoolExecutor(max_workers=1) as pool:
    analysis=pool.submit(analyse)
    xml=signed('pool-answer',first.id,params)
    assert xml.find('Say').text=='Bonjour, ici Maisonverte Québec. Un conseiller vous répond dans un instant.'
    assert xml.find('Say').attrib==dict(language='fr-CA',voice='Polly.Chantal')
    assert xml.find('Dial') is None and xml.find('Redirect') is not None
    analysis.result(timeout=10)
    with ThreadPoolExecutor(max_workers=4) as retries:
        duplicates=list(retries.map(lambda _:signed('pool-answer',first.id,params),range(4)))
    assert all(xml.find('Say') is None for xml in duplicates),'Concurrent answer retries replayed speech'
    xml=signed('pool-wait',first.id,params)
assert xml.find('Dial/Client') is not None,'Human answer was not routed to a real pool agent'
assert xml.find('Say') is None,'Wait callback replayed the opening'
current=read(first.id)
winner=next(a for a in agents if a.id==current.actor_id)
assert current.registration_id==winner.registration
offer=winner.request('GET','/api/inbound/reception/offers/'+str(first.id))
assert offer['direction']=='outbound_pool' and offer['campaign_id']==str(campaign) and offer['contact_id']==str(first.contact_id)
loser=next(a for a in agents if a.id!=winner.id)
loser.request('GET','/api/inbound/reception/offers/'+str(first.id),expected=404)
winner.request('POST','/api/inbound/reception/offers/'+str(first.id),dict(registration_id=str(winner.registration),accept=True))
child='CA'+uuid4().hex
child_fields=dict(CallSid=child,ParentCallSid=first.call_sid,From=first.caller_number,To='client:'+incoming_identity(winner.registration))
signed('pool-agent-answer',first.id,child_fields)
assert read(first.id).state.value=='connected'
assert signed('pool-answer',first.id,params).find('Say') is None,'Answer retry injected speech into a conversation'
with engine.connect() as db:
    assert query(db,'SELECT state FROM staging.voice_intents WHERE id=:id',id=first.id).scalar_one()=='answered'
    assert not config.occupancy(db,profile.account_sid)['total']>3,'Projected calls were double-counted'
recording='RE'+uuid4().hex
signed('recording',first.id,dict(CallSid=first.call_sid,RecordingSid=recording,RecordingStatus='completed',RecordingSource='DialVerb',RecordingDuration='30',RecordingChannels='2'))
signed('pool-status',first.id,{**params,'CallStatus':'completed','SequenceNumber':'3'})
assert read(first.id).state.value=='ending','Parent-only completion released the agent'
signed('pool-agent-status',first.id,{**child_fields,'CallStatus':'completed','CallDuration':'30','SequenceNumber':'2'})
assert read(first.id).state.value=='finished'
time.sleep(2.05)
with engine.begin() as db:
    assert completion.settle(db,first.id)=='settled'
    assert all(a['id']!=winner.id for a in presence.eligible(db,campaign)),'After-call wait was not honoured'
history=winner.request('GET','/api/telephony/test/intents/'+str(first.id))
assert history['intent']['contact_id']==str(first.contact_id) and history['recordings'][0]['sid']==recording
winner.request('POST','/api/telephony/pool/control',dict(action='pause'))
with engine.connect() as db:
    assert presence.row(db,winner.actor())['mode']=='paused'
    assert next(r for r in live(db)['items'] if r['id']==winner.id)['status']=='paused'
assert http('POST','/api/telephony/twilio/pool-status/'+str(first.id),b'')[0] in {400,403}

# Machine filtering is a pre-agent result: never create a false conversation or
# reset an agent's ready state. Initial silence must instead reach a real agent.
second=read(plans[1].id)
second_fields=dict(CallSid=second.call_sid,From=second.caller_number,To=second.destination,Direction='outbound-api',CallStatus='in-progress')
signed('pool-status',second.id,{**second_fields,'SequenceNumber':'1'})
claim=store.claim(dict(intent_id=str(second.id),call_sid=second.call_sid,pilot_id=str(pilot.identifier)))
assert claim
store.result(claim,vm.Result('MACHINE','MACHINE'),stop_confirmed=True)
xml=signed('pool-answer',second.id,second_fields)
assert xml.find('Hangup') is not None and xml.find('Dial') is None and xml.find('Say') is None
signed('pool-status',second.id,{**second_fields,'CallStatus':'completed','SequenceNumber':'3'})
with engine.begin() as db:
    runtime.settle_unassigned(db,second.id)
    assert not query(db,'SELECT 1 FROM staging.voice_intents WHERE id=:id',id=second.id).first()
    assert query(db,'SELECT stage_id FROM staging.campaign_contacts WHERE campaign_id=:campaign AND contact_id=:contact',campaign=campaign,contact=second.contact_id).scalar_one()==stages[1]
third=read(plans[2].id)
third_fields=dict(CallSid=third.call_sid,From=third.caller_number,To=third.destination,Direction='outbound-api',CallStatus='in-progress')
signed('pool-status',third.id,{**third_fields,'SequenceNumber':'1'})
claim=store.claim(dict(intent_id=str(third.id),call_sid=third.call_sid,pilot_id=str(pilot.identifier)));assert claim
store.result(claim,vm.Result('MACHINE','INITIALSILENCE'),stop_confirmed=True)
xml=signed('pool-answer',third.id,third_fields)
assert xml.find('Say') is not None and xml.find('Dial') is None
xml=signed('pool-wait',third.id,third_fields)
assert xml.find('Dial/Client') is not None,'Silence was incorrectly discarded as voicemail'
active=read(third.id)
recipient=next(a for a in agents if a.id==active.actor_id)
recipient.request('POST','/api/inbound/reception/offers/'+str(third.id),dict(registration_id=str(recipient.registration),accept=True))
child2='CA'+uuid4().hex
fields2=dict(CallSid=child2,ParentCallSid=third.call_sid,From=third.caller_number,To='client:'+incoming_identity(recipient.registration))
signed('pool-agent-answer',third.id,fields2)
signed('pool-agent-status',third.id,{**fields2,'CallSid':'CA'+uuid4().hex,'CallStatus':'completed','SequenceNumber':'1'},403)
recipient.request('POST','/api/telephony/pool/control',dict(action='pause'))
assert read(third.id).state.value=='connected','Pause cut the live conversation'
recipient.request('POST','/api/telephony/pool/control',dict(action='start',registration_id=str(recipient.registration),campaign_id=str(campaign)))
recipient.request('POST','/api/telephony/pool/calls/'+str(third.id)+'/hangup',{})
assert read(third.id).state.value=='ending','Hangup was not durably queued'
signed('pool-agent-status',third.id,{**fields2,'CallStatus':'completed','CallDuration':'30','SequenceNumber':'2'})
signed('pool-status',third.id,{**third_fields,'CallStatus':'completed','SequenceNumber':'3'})
assert read(third.id).state.value=='finished'
# Execute actual worker exception paths, not just the pure reducer. No carrier.
from app.telephony.pool.provider import NotSent,Refused,Uncertain
async def attempt_failure(error):
    row=plan();assert row
    class Refusing:
        count=0
        async def create(self,row,seconds):
            self.count+=1
            raise error
    provider=Refusing();runner=Worker(engine,profile,provider,None)
    with engine.begin() as db:job=ledger.take(db,profile.account_sid,calls_per_second=5)
    assert job and job['action']=='originate'
    await runner.execute(job)
    assert provider.count==1
    return row,runner
for failure in (NotSent('provider_not_connected'),Refused('400')):
    value,runner=asyncio.run(attempt_failure(failure))
    assert read(value.id).state.value=='finished'
    with engine.connect() as db:
        assert query(db,"SELECT count(*) FROM staging.pool_agents WHERE mode='ready'").scalar_one()>=1
# A terminal no-answer is an attempt outcome; readiness survives.
value=plan();assert value
with engine.begin() as db:job=ledger.take(db,profile.account_sid,calls_per_second=5)
assert job and job['action']=='originate'
asyncio.run(worker.execute(job));value=read(value.id)
signed('pool-status',value.id,dict(CallSid=value.call_sid,From=value.caller_number,To=value.destination,
    Direction='outbound-api',CallStatus='no-answer',SequenceNumber='3'))
assert read(value.id).state.value=='finished'
with engine.connect() as db:
    assert query(db,"SELECT count(*) FROM staging.pool_agents WHERE mode='ready'").scalar_one()>=1
# Never duplicate an ambiguous create, even if the worker returns later.
time.sleep(1.05)
value,runner=asyncio.run(attempt_failure(Uncertain('provider_unavailable')))
assert read(value.id).state.value=='uncertain'
with engine.begin() as db:
    assert not query(db,"SELECT 1 FROM staging.pool_commands WHERE attempt_id=:id AND action='originate' AND state='pending'",id=value.id).first()
print(json.dumps(dict(status='PASS',real_http=True,postgres=True,real_pstn_calls=0,concurrent_agents=3,
    six_credits_for_three_agents=True,pool_analysis_admitted=True,human_routed=True,offer_ownership=True,
    contact_context=True,dual_recording=True,terminal_leg_order=True,crm_completion=True,
    aftercall_wait=True,explicit_pause=True,unsigned_webhook_denied=True,
    voicemail_filtered_before_agent=True,machine_updates_pipeline=True,initial_silence_passes=True,
    wrong_child_rejected=True,pause_preserves_conversation=True,resume_during_call=True,durable_hangup=True,expired_reservation_recovered=True,reporting_live_modes=True,
    slow_discovery_does_not_block_reception=True,no_discovery_without_capacity=True,local_jit_disabled=True,
    shared_french_opening_once=True,screening_deadline_ms=runtime.POLICY.screen_deadline_ms,
    provider_refusal_no_pause=True,preconnect_failure_no_pause=True,no_answer_no_pause=True,ambiguous_create_never_retried=True)),flush=True)
server.should_exit=True;thread.join(timeout=10);engine.dispose();policy_patch.stop()
