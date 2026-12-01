"""Automatic dialer and caller-ID integration with real HTTP/PG, no provider network."""
import asyncio
from contextlib import asynccontextmanager
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from http.client import HTTPConnection
import os
import threading
import time
from urllib.parse import urlencode
import urllib.error
import urllib.request
from uuid import UUID,uuid4
from xml.etree import ElementTree

from sqlalchemy.exc import DBAPIError
from starlette.datastructures import FormData
from twilio.request_validator import RequestValidator
import uvicorn

from app.database import make_engine
from app.identity.security import COOKIE, CSRF_COOKIE, digest, new_token
from app.identity.service import query
from app.main import app, lifespan
from app.telephony.twilio_voice import ControlledVoiceProfile, ManualVoiceProfile, client_identity, webhook_url

assert os.environ['DB_HOST'] == 'db' and os.environ.get('DB_DEPLOYMENT', 'local') == 'local'
assert os.environ['COMMUNICATIONS_MODE'] == 'disabled'
engine = make_engine()
with engine.connect() as db:
    assert query(db, "SELECT value FROM staging.environment_metadata WHERE key='data_policy'").scalar_one() == 'synthetic_only'

profile = ManualVoiceProfile('AC'+uuid4().hex, 'SK'+'b'*32, 'c'*32, 'AP'+'d'*32,
    'webhooks_sharedkey_'+'e'*26, 'f'*32, 'https://voice.example.invalid', '+15145550100', 3, 600)
base = 'http://127.0.0.1:18002'
origin = os.environ['APP_ORIGIN']


@asynccontextmanager
async def fixture_lifespan(application):
    # Never enable a real profile: only this disposable test process injects a
    # synthetic provider after the normal disabled-mode startup has completed.
    async with lifespan(application):
        application.state.voice_profile = profile
        application.state.voice_calling_enabled = True
        yield


app.router.lifespan_context = fixture_lifespan
server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=18002, log_level='critical', access_log=False))
thread = threading.Thread(target=server.run, daemon=True)
thread.start()
for _ in range(200):
    if server.started:
        break
    time.sleep(0.025)
assert server.started


def http(method, path, body=None, headers=None):
    request = urllib.request.Request(base + path, data=body, headers=headers or {}, method=method)
    try:
        response = urllib.request.urlopen(request, timeout=10)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        return response.status, response.read(), response.headers


class Browser:
    def __init__(self, role='admin', verified=True):
        self.id = uuid4()
        self.token, self.csrf = new_token(), new_token()
        with engine.begin() as db:
            query(db, '''INSERT INTO staging.identity_users(id,email,display_name,role,password_hash,mfa_secret)
                VALUES (:id,:email,'Voice fixture',:role,'unused',:mfa)''',
                id=self.id, email=str(self.id)+'@example.invalid', role=role,
                mfa=app.state.identity_cipher.encrypt(b'JBSWY3DPEHPK3PXP').decode() if role=='admin' else None)
            query(db, '''INSERT INTO staging.identity_sessions(token_hash,csrf_hash,user_id,mfa_verified,expires_at)
                VALUES (:token,:csrf,:user,:verified,now()+interval '1 hour')''',
                token=digest(self.token), csrf=digest(self.csrf), user=self.id, verified=verified)

    def request(self, method, path, body=None, expected=200, **changes):
        headers = {'Cookie': COOKIE+'='+self.token+'; '+CSRF_COOKIE+'='+self.csrf,
                   'X-CSRF-Token': self.csrf, 'Origin': origin, 'Content-Type': 'application/json'}
        headers.update(changes)
        status, raw, response_headers = http(method, path, json.dumps(body).encode() if body is not None else None, headers)
        assert status == expected, (method, path, status, expected, raw[:300])
        assert response_headers['Cache-Control'] == 'no-store'
        return json.loads(raw)

    def reserve(self, identifier=None, expected=201):
        identifier = identifier or uuid4()
        result = self.request('POST', '/api/telephony/test/intents', {'id': str(identifier)}, expected)
        return identifier, result


def signed(kind, identifier=None, fields=None, expected=200, **headers):
    fields = list((fields or {}).items())
    parameters = FormData([('AccountSid', profile.account_sid), *fields])
    url = webhook_url(profile, kind, identifier)
    signature = RequestValidator(profile.shared_key_secret).compute_signature(url, parameters)
    settings = {'Content-Type': 'application/x-www-form-urlencoded', 'X-Twilio-Signature': signature,
                'X-Twilio-Webhooks-Signature-Settings': 'key='+profile.shared_key_id+',algorithm=HMAC_SHA1',
                'X-Forwarded-Host': 'untrusted.example.invalid', 'X-Forwarded-Proto': 'http'}
    settings.update(headers)
    path = url.removeprefix(profile.public_origin)
    status, raw, _ = http('POST', path, urlencode(parameters.multi_items()).encode(), settings)
    assert status == expected, (kind, status, expected, raw[:300])
    return ElementTree.fromstring(raw) if status == 200 else raw


def voice(browser, identifier, parent=None, expected=200):
    parent = parent or 'CA'+uuid4().hex
    return parent, signed('voice', fields={'CallSid': parent, 'Intent': str(identifier),
                                        'From': 'client:'+client_identity(browser.id, identifier)}, expected=expected)


def row(identifier):
    with engine.connect() as db:
        return dict(query(db, 'SELECT * FROM staging.voice_intents WHERE id=:id', id=identifier).mappings().one())


def expire(identifier):
    with engine.begin() as db:
        query(db, '''UPDATE staging.voice_intents SET created_at=clock_timestamp()-interval '3 minutes',
            expires_at=clock_timestamp()-interval '1 minute' WHERE id=:id''', id=identifier)


from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
from app.telephony import caller_directory,completion

class Inventory:
    def read(self):
        assert engine.pool.checkedout()==0
        return [dict(provider_sid='PN'+'1'*32,number=profile.caller_number,name='Montréal',country='CA',voice_enabled=True),
                dict(provider_sid='PN'+'2'*32,number='+14165550200',name='Toronto',country='CA',voice_enabled=True),
                dict(provider_sid='PN'+'3'*32,number='+442079460002',name='Royaume-Uni',country='GB',voice_enabled=True)]

group=f'{20000+uuid4().int%60000:05d}'
def destination(slot):return '+1416'+group+f'{slot:02d}'
uk_destination='+44207946'+str(1000+uuid4().int%8000)

def all_hours():return [dict(weekday=i,start=0,end=1440) for i in range(7)]
def config(campaign,number,hours=None,rules=None,expected=200):
    current=admin.request('GET','/api/telephony/campaigns/'+campaign['id']+'/calling')['settings']
    return admin.request('PUT','/api/telephony/campaigns/'+campaign['id']+'/calling',dict(request_id=str(uuid4()),
        version=current['version'],enabled=True,default_number_id=number,hours=hours or all_hours(),rules=rules or []),expected)
def card(campaign,contact):return admin.request('GET','/api/campaigns/'+campaign['id']+'/contacts/'+str(contact))['contact']
def seed(campaign,phone):
    identifier=uuid4()
    with engine.begin() as db:
        query(db,"INSERT INTO staging.contacts(id,phone,profile) VALUES (:id,:phone,'{\"display_name\":\"Contact composeur\"}')",id=identifier,phone=phone)
    enroll(campaign,identifier)
    return identifier
def enroll(campaign,contact):
    admin.request('POST','/api/campaigns/'+campaign['id']+'/contacts',dict(request_id=str(uuid4()),contact_ids=[str(contact)]))
def schedule(agent,campaign,contact):
    future=(datetime.now(timezone.utc)+timedelta(days=1)).replace(second=0,microsecond=0)
    identifier=uuid4()
    agent.request('POST','/api/callbacks',dict(id=str(identifier),campaign_id=campaign['id'],contact_id=str(contact),
        membership_version=card(campaign,contact)['version'],local_start=future.replace(tzinfo=None).isoformat(),timezone='UTC',notes='Rappel du composeur'),201)
    return identifier
def start(agent,browser,campaign):
    return agent.request('POST','/api/telephony/dialer/control',dict(action='start',browser_id=str(browser),campaign_id=campaign['id']))['dialer']
def next_call(agent,browser,state,identifier=None,expected=200):
    return agent.request('POST','/api/telephony/dialer/next',dict(id=str(identifier or uuid4()),browser_id=str(browser),generation=state['generation']),expected)
def finish(agent,identifier,outcome='completed'):
    current=row(identifier)
    if current['state']=='reserved':parent,xml=voice(agent,identifier)
    else:parent=current['parent_call_sid']
    current=row(identifier);child=current['child_call_sid'] or 'CA'+uuid4().hex
    signed('status',identifier,dict(CallSid=child,ParentCallSid=parent,From=current['caller_number'],To=current['destination'],
        CallStatus='in-progress',SequenceNumber='1'))
    signed('finish',identifier,dict(CallSid=parent,DialCallSid=child,DialCallStatus=outcome))
    with engine.begin() as db:query(db,"UPDATE staging.voice_completion_jobs SET next_attempt_at=clock_timestamp()-interval '1 second' WHERE intent_id=:id",id=identifier)
    completion.process_once(engine,profile)


def verify_browser_recovery(campaign):
    """Real HTTP/PG ownership fencing, without SDK or provider traffic."""
    owner=Browser('agent')
    admin.request('PUT','/api/campaigns/'+campaign['id']+'/agents/'+str(owner.id),dict(is_active=True))
    path='/api/telephony/dialer/control'
    def claim(agent,browser,state,expected=200):
        return agent.request('POST',path,dict(action='start',browser_id=str(browser),
            campaign_id=campaign['id'],generation=state['generation']),expected)
    def stop(agent,browser,state):
        agent.request('POST',path,dict(action='stop',browser_id=str(browser),generation=state['generation']))
    def new_session(agent):
        copy=Browser.__new__(Browser);copy.id=agent.id;copy.token=new_token();copy.csrf=new_token()
        with engine.begin() as db:
            query(db,"INSERT INTO staging.identity_sessions(token_hash,csrf_hash,user_id,mfa_verified,expires_at) VALUES (:token,:csrf,:user,true,now()+interval '1 hour')",
                token=digest(copy.token),csrf=digest(copy.csrf),user=copy.id)
        return copy
    original_browser=uuid4();state=start(owner,original_browser,campaign)
    reloaded_browser=uuid4()
    # Legacy/no-version attempts still cannot take over a live browser.
    owner.request('POST',path,dict(action='start',browser_id=str(reloaded_browser),campaign_id=campaign['id']),409)
    # A refresh changes the in-memory UUID but preserves the authenticated session.
    recovered=claim(owner,reloaded_browser,state)['dialer']
    assert recovered['browser_id']==str(reloaded_browser) and recovered['generation']==state['generation']+1
    owner.request('POST','/api/telephony/dialer/heartbeat',dict(browser_id=str(original_browser),generation=state['generation']),409)
    next_call(owner,original_browser,state,expected=409)
    owner.request('POST',path,dict(action='pause',browser_id=str(original_browser),generation=state['generation']),409)
    claim(owner,uuid4(),state,409)  # A stale view cannot take back a newer generation.
    assert owner.request('POST','/api/telephony/dialer/heartbeat',dict(browser_id=str(reloaded_browser),generation=recovered['generation']))['dialer']['browser_id']==str(reloaded_browser)
    # The same account in a second still-valid authentication session stays fenced.
    alternate=new_session(owner)
    assert alternate.request('GET','/api/telephony/dialer/session')['dialer']['can_resume_here'] is False
    claim(alternate,uuid4(),recovered,409)
    forbidden=dict(action='start',browser_id=str(uuid4()),campaign_id=campaign['id'],generation=recovered['generation'])
    owner.request('POST',path,forbidden,403,**{'X-CSRF-Token':'invalid-csrf'})
    owner.request('POST',path,forbidden,403,Origin='https://untrusted.example.invalid')
    Browser('agent').request('POST',path,forbidden,403)
    assert owner.request('GET','/api/telephony/dialer/session')['dialer']['browser_id']==str(reloaded_browser)
    stop(owner,reloaded_browser,recovered)
    print('Ownership: same-session reload recovery, old-tab fencing, stale generation, foreign login, CSRF, origin and campaign authorization: PASS')

    # Recovery may never finish/cancel an existing call or start another one.
    for index,state_name in enumerate(['reserved','authorized','ringing','answered']):
        old=uuid4();current=start(owner,old,campaign)
        contact=seed(campaign,'+1514'+str(1000000+uuid4().int%9000000))
        result=next_call(owner,old,current)
        assert result['intent']['automatic'] is True
        identifier=UUID(result['intent']['id'])
        assert row(identifier)['dialer_browser_id']==old and row(identifier)['dialer_generation']==current['generation']
        if state_name!='reserved':
            parent,_=voice(owner,identifier)
            if state_name in {'ringing','answered'}:
                signed('status',identifier,dict(CallSid='CA'+uuid4().hex,ParentCallSid=parent,From=row(identifier)['caller_number'],
                    To=row(identifier)['destination'],CallStatus='ringing' if state_name=='ringing' else 'in-progress',SequenceNumber='1'))
        before=row(identifier);assert before['state']==state_name
        replacement=uuid4();claim(owner,replacement,current,409)
        assert row(identifier)['state']==state_name
        assert owner.request('GET','/api/telephony/dialer/session')['dialer']['browser_id']==str(old)
        if state_name=='reserved':owner.request('POST','/api/telephony/test/intents/'+str(identifier)+'/cancel',{})
        else:finish(owner,identifier)
        recovered=claim(owner,replacement,current)['dialer']
        stop(owner,replacement,recovered)
        admin.request('POST','/api/campaigns/'+campaign['id']+'/contacts/'+str(contact)+'/remove',
            dict(request_id=str(uuid4()),version=card(campaign,contact)['version']))
    print('Ownership: automatic reserved, authorized, ringing and answered calls preserved; explicit recovery after terminal state: PASS')

    # A dead browser login does not make an ongoing call disposable.
    old=uuid4();current=start(owner,old,campaign)
    active=owner.request('POST','/api/telephony/test/intents',dict(id=str(uuid4()),destination='+15145550144'),201)
    identifier=UUID(active['intent']['id']);parent,_=voice(owner,identifier)
    signed('status',identifier,dict(CallSid='CA'+uuid4().hex,ParentCallSid=parent,From=profile.caller_number,
        To=row(identifier)['destination'],CallStatus='in-progress',SequenceNumber='1'))
    replacement=new_session(owner)
    with engine.begin() as db:query(db,'DELETE FROM staging.identity_sessions WHERE token_hash=:hash',hash=digest(owner.token))
    assert replacement.request('GET','/api/telephony/dialer/session')['dialer']['can_resume_here'] is True
    browser=uuid4();claim(replacement,browser,current,409)
    assert row(identifier)['state']=='answered'
    finish(replacement,identifier)
    recovered=claim(replacement,browser,current)['dialer'];stop(replacement,browser,recovered);owner=replacement
    print('Ownership: revoked login with answered call remains protected until provider-confirmed finish: PASS')

    # Cookie rotation/deleted, expired and idle sessions must not strand a live lease.
    for invalidation in ['deleted','expired','idle']:
        old=uuid4();current=start(owner,old,campaign);replacement=new_session(owner)
        with engine.begin() as db:
            if invalidation=='deleted':query(db,'DELETE FROM staging.identity_sessions WHERE token_hash=:hash',hash=digest(owner.token))
            elif invalidation=='expired':query(db,"UPDATE staging.identity_sessions SET expires_at=now()-interval '1 second' WHERE token_hash=:hash",hash=digest(owner.token))
            else:query(db,"UPDATE staging.identity_sessions SET last_seen_at=now()-interval '25 hours' WHERE token_hash=:hash",hash=digest(owner.token))
        assert replacement.request('GET','/api/telephony/dialer/session')['dialer']['can_resume_here'] is True
        new_browser=uuid4();recovered=claim(replacement,new_browser,current)['dialer']
        owner.request('GET','/api/telephony/dialer/session',expected=401)
        stop(replacement,new_browser,recovered);owner=replacement
    print('Ownership: deleted, expired and idle prior sessions recovered under current authentication: PASS')

    # Two explicit claims based on the same snapshot cannot both win.
    old=uuid4();current=start(owner,old,campaign)
    def race(browser):
        body=dict(action='start',browser_id=str(browser),campaign_id=campaign['id'],generation=current['generation'])
        headers={'Cookie':COOKIE+'='+owner.token+'; '+CSRF_COOKIE+'='+owner.csrf,'X-CSRF-Token':owner.csrf,
            'Origin':origin,'Content-Type':'application/json'}
        status,raw,_=http('POST',path,json.dumps(body).encode(),headers)
        assert status in {200,409},(status,raw[:200])
        return status,json.loads(raw)
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(race,[uuid4(),uuid4()]))
    assert sorted(status for status,_ in results)==[200,409]
    winner=next(payload['dialer'] for status,payload in results if status==200)
    assert winner['generation']==current['generation']+1
    stop(owner,UUID(winner['browser_id']),winner)
    print('Ownership: simultaneous recoveries have exactly one winner: PASS')


try:
    admin=Browser();agents=[Browser('agent') for _ in range(3)]
    a=admin.request('POST','/api/campaigns',dict(name='Composeur A '+uuid4().hex,timezone='UTC'),201)
    b=admin.request('POST','/api/campaigns',dict(name='Composeur B '+uuid4().hex,timezone='Europe/London'),201)
    for campaign in [a,b]:
        for agent in agents:admin.request('PUT','/api/campaigns/'+campaign['id']+'/agents/'+str(agent.id),dict(is_active=True))
    assert caller_directory.synchronize_once(engine,profile,Inventory())=='synchronized'
    directory=admin.request('GET','/api/telephony/numbers')['items']
    numbers={item['number']:item['id'] for item in directory}
    assert len(numbers)==3
    agents[0].request('GET','/api/telephony/numbers',expected=403)
    rule=dict(number_id=numbers[profile.caller_number],country='CA',prefix='+1416')
    config(a,numbers['+14165550200'],rules=[rule,dict(number_id=numbers['+442079460002'],country='GB',prefix='')])
    config(b,numbers['+442079460002'])
    verify_browser_recovery(a)
    current=admin.request('GET','/api/telephony/campaigns/'+a['id']+'/calling')['settings']
    # Retrying a saved configuration after a lost HTTP response returns the
    # original response shape and does not increment its optimistic version.
    saved_request={**current,'request_id':str(uuid4())}
    saved=admin.request('PUT','/api/telephony/campaigns/'+a['id']+'/calling',saved_request)
    assert admin.request('PUT','/api/telephony/campaigns/'+a['id']+'/calling',saved_request)==saved
    admin.request('PUT','/api/telephony/campaigns/'+a['id']+'/calling',{**saved_request,'enabled':False},409)
    current=saved['settings']
    agents[0].request('PUT','/api/telephony/campaigns/'+a['id']+'/calling',dict(request_id=str(uuid4()),version=current['version'],enabled=True,
        default_number_id=numbers['+14165550200'],hours=all_hours(),rules=[]),403)
    config(a,str(uuid4()),expected=409)
    # A country rule routes UK destinations through an owned UK caller.
    uk=seed(a,uk_destination)
    manual=agents[0].request('POST','/api/telephony/test/intents',dict(id=str(uuid4()),destination=uk_destination,campaign_id=a['id']),201)
    assert manual['intent']['caller_number']=='+442079460002'
    agents[0].request('POST','/api/telephony/test/intents/'+manual['intent']['id']+'/cancel',{})
    admin.request('POST','/api/campaigns/'+a['id']+'/contacts/'+str(uk)+'/remove',
        dict(request_id=str(uuid4()),version=card(a,uk)['version']))
    # Pending callbacks reserve a contact across campaign queues and owners.
    due=seed(b,destination(1));enroll(a,due)
    callback=schedule(agents[0],b,due)
    with engine.begin() as db:query(db,"UPDATE staging.callbacks SET due_at=clock_timestamp()-interval '1 minute' WHERE id=:id",id=callback)
    future_contact=seed(a,destination(2));enroll(b,future_contact)
    future_callback=schedule(agents[1],b,future_contact)
    flexible=uuid4()
    agents[0].request('POST','/api/telephony/test/intents',dict(id=str(flexible),destination=destination(2),campaign_id=a['id']),201)
    finish(agents[0],flexible)
    assert agents[1].request('GET','/api/callbacks/'+str(future_callback))['callback']['status']=='scheduled'
    # Manual calls do not require a membership or an assigned campaign. A
    # forbidden campaign is omitted without exposing its data or blocking dial.
    other_campaign=admin.request('POST','/api/campaigns',dict(name='Privée '+uuid4().hex,timezone='UTC'),201)
    for selected in [a['id'],other_campaign['id'],str(uuid4())]:
        free=uuid4()
        response=agents[0].request('POST','/api/telephony/test/intents',dict(id=str(free),destination=destination(95),campaign_id=selected),201)
        if selected!=a['id']:assert response['intent']['campaign_id'] is None
        finish(agents[0],free)
    elsewhere=seed(b,destination(97))
    free=uuid4()
    response=agents[0].request('POST','/api/telephony/test/intents',dict(id=str(free),destination=destination(97),campaign_id=a['id']),201)
    assert response['intent']['campaign_id'] is None and response['intent']['contact_id']==str(elsewhere)
    finish(agents[0],free)
    # Non-interest is a queue exclusion, not a manual dial prohibition.
    not_interested=seed(a,destination(96))
    with engine.begin() as db:query(db,'UPDATE staging.contacts SET non_interested=true WHERE id=:id',id=not_interested)
    free=uuid4()
    agents[0].request('POST','/api/telephony/test/intents',dict(id=str(free),destination=destination(96),campaign_id=a['id']),201)
    finish(agents[0],free)
    ordinary=[seed(a,destination(i)) for i in range(10,18)]
    # The due callback's campaign remains authoritative, even while the agent's
    # selected ordinary campaign is outside its own configured calling hours.
    tomorrow_weekday=(datetime.now(timezone.utc).weekday()+1)%7
    config(a,numbers['+14165550200'],hours=[dict(weekday=tomorrow_weekday,start=0,end=1440)],rules=[rule])
    outside_hours=uuid4()
    agents[0].request('POST','/api/telephony/test/intents',dict(id=str(outside_hours),destination=destination(98),campaign_id=a['id']),201)
    finish(agents[0],outside_hours)
    browser=uuid4();state=start(agents[0],browser,a)
    wanted=uuid4();first=next_call(agents[0],browser,state,wanted)
    assert first['intent']['callback_id']==str(callback) and first['intent']['campaign_id']==b['id']
    assert first['intent']['caller_number']=='+442079460002'
    assert next_call(agents[0],browser,state,wanted)['intent']['id']==str(wanted)
    parent,xml=voice(agents[0],wanted)
    assert xml.find('Dial').get('callerId')=='+442079460002'
    signed('parent-status',fields=dict(CallSid=parent,CallStatus='completed'))
    assert row(wanted)['state']=='authorized', 'Parent alone cannot release an unobserved child'
    assert next_call(agents[0],browser,state)['idle']=='active_call'
    finish(agents[0],wanted)
    assert agents[0].request('GET','/api/callbacks/'+str(callback))['callback']['status']=='completed'
    assert next_call(agents[0],browser,state).get('intent') is None
    config(a,numbers['+14165550200'],rules=[rule])
    prepared=next_call(agents[0],browser,state)
    identifier=UUID(prepared['intent']['id'])
    assert prepared['intent']['caller_number']==profile.caller_number and prepared['intent']['contact_id']!=str(future_contact)
    paused=agents[0].request('POST','/api/telephony/dialer/control',dict(action='pause',browser_id=str(browser),generation=state['generation']))['dialer']
    assert voice(agents[0],identifier)[1].find('Dial') is None and row(identifier)['consumed_at'] is None
    next_call(agents[0],browser,state,expected=409)
    state=start(agents[0],browser,a)
    # Pause and signed consumption contend on the same actor/run reservation.
    prepared=next_call(agents[0],browser,state);identifier=UUID(prepared['intent']['id'])
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1=pool.submit(lambda:voice(agents[0],identifier))
        f2=pool.submit(lambda:agents[0].request('POST','/api/telephony/dialer/control',dict(action='pause',browser_id=str(browser),generation=state['generation'])))
        _,xml=f1.result();f2.result()
    assert row(identifier)['state'] in {'cancelled','authorized'}
    if xml.find('Dial') is not None:finish(agents[0],identifier,'no-answer')
    # Three agent controllers claim three different contacts atomically.
    browsers=[uuid4() for _ in agents]
    states=[start(agent,browsers[i],a) for i,agent in enumerate(agents)]
    with ThreadPoolExecutor(max_workers=3) as pool:
        calls=list(pool.map(lambda i:next_call(agents[i],browsers[i],states[i]),range(3)))
    assert len({call['intent']['destination'] for call in calls})==3
    assert all(call['intent']['callback_id'] is None for call in calls)
    for i,call in enumerate(calls):
        identifier=UUID(call['intent']['id']);parent,xml=voice(agents[i],identifier)
        current=row(identifier)
        assert xml.find('Dial').get('callerId')==current['caller_number']
        if i==0:
            # Appointment entry holds progression AND completion, so a form's
            # membership version cannot be overwritten underneath its user.
            token=uuid4()
            hold=agents[i].request('POST','/api/telephony/dialer/control',dict(action='hold',browser_id=str(browsers[i]),
                generation=states[i]['generation'],hold_token=str(token),campaign_id=a['id']))['dialer']
            before=card(a,current['contact_id'])
            finish(agents[i],identifier)
            assert card(a,current['contact_id'])['version']==before['version']
            agents[i].request('POST','/api/telephony/dialer/heartbeat',dict(browser_id=str(browsers[i]),generation=hold['generation']))
            due_date=(datetime.now(timezone.utc)+timedelta(days=2)).replace(second=0,microsecond=0)
            agents[i].request('POST','/api/calendar',dict(id=str(uuid4()),campaign_id=a['id'],contact_id=str(current['contact_id']),
                membership_version=before['version'],local_start=due_date.replace(tzinfo=None).isoformat(),timezone='UTC',duration_minutes=30,notes='RDV pendant appel',qualification=QUALIFICATION),201)
            states[i]=agents[i].request('POST','/api/telephony/dialer/control',dict(action='release',browser_id=str(browsers[i]),generation=hold['generation'],hold_token=str(token)))['dialer']
            completion.process_once(engine,profile)
            with engine.connect() as db:
                kind=query(db,'''SELECT s.kind FROM staging.campaign_contacts m JOIN staging.campaign_stages s ON s.id=m.stage_id
                    WHERE m.campaign_id=:campaign AND m.contact_id=:contact''',campaign=a['id'],contact=current['contact_id']).scalar_one()
            assert kind=='appointment'
        else:finish(agents[i],identifier,'no-answer' if i==1 else 'completed')
    # A stale presence lease cannot grant the next call or consume a reserved one.
    prepared=next_call(agents[1],browsers[1],states[1]);identifier=UUID(prepared['intent']['id'])
    with engine.begin() as db:query(db,"UPDATE staging.voice_dialer_sessions SET lease_until=clock_timestamp()-interval '1 second' WHERE actor_id=:id",id=agents[1].id)
    assert voice(agents[1],identifier)[1].find('Dial') is None
    assert next_call(agents[1],browsers[1],states[1])['idle']=='presence_expired'
    # Automatic cooldown/daily quota survive campaign switches, while explicit
    # manual redials remain possible without silently inheriting a campaign.
    quota_zone='Etc/GMT+12' if datetime.now(timezone.utc).hour<12 else 'UTC'
    quota=admin.request('POST','/api/campaigns',dict(name='Quota '+uuid4().hex,timezone=quota_zone),201)
    admin.request('PUT','/api/campaigns/'+quota['id']+'/agents/'+str(agents[1].id),dict(is_active=True))
    config(quota,numbers['+14165550200'])
    q=seed(quota,destination(90));enroll(b,q)
    first_id=uuid4()
    agents[1].request('POST','/api/telephony/test/intents',dict(id=str(first_id),destination=destination(90),campaign_id=quota['id']),201)
    finish(agents[1],first_id)
    quota_browser=uuid4();quota_state=start(agents[1],quota_browser,quota)
    assert 'intent' not in next_call(agents[1],quota_browser,quota_state)
    agents[1].request('POST','/api/telephony/dialer/control',dict(action='pause',browser_id=str(quota_browser),generation=quota_state['generation']))
    second_id=uuid4()
    agents[1].request('POST','/api/telephony/test/intents',dict(id=str(second_id),destination=destination(90),campaign_id=b['id']),201)
    finish(agents[1],second_id)
    quota_state=start(agents[1],quota_browser,quota)
    assert 'intent' not in next_call(agents[1],quota_browser,quota_state)
    agents[1].request('POST','/api/telephony/dialer/control',dict(action='pause',browser_id=str(quota_browser),generation=quota_state['generation']))
    free_id=uuid4()
    free=agents[1].request('POST','/api/telephony/test/intents',dict(id=str(free_id),destination=destination(90)),201)
    assert free['intent']['campaign_id'] is None and free['intent']['caller_number']==profile.caller_number
    finish(agents[1],free_id)
    # A callback rescheduled during the actual call keeps its pending date and
    # callback stage; a late result cannot mark that new schedule completed.
    changed=seed(b,destination(80));changed_callback=schedule(agents[2],b,changed)
    with engine.begin() as db:query(db,"UPDATE staging.callbacks SET due_at=clock_timestamp()-interval '1 minute' WHERE id=:id",id=changed_callback)
    changing_id=uuid4()
    agents[2].request('POST','/api/telephony/test/intents',dict(id=str(changing_id),destination=destination(80),campaign_id=b['id']),201)
    voice(agents[2],changing_id)
    future=(datetime.now(timezone.utc)+timedelta(days=3)).replace(second=0,microsecond=0)
    cb=agents[2].request('GET','/api/callbacks/'+str(changed_callback))['callback']
    agents[2].request('PATCH','/api/callbacks/'+str(changed_callback),dict(version=cb['version'],status='scheduled',
        local_start=future.replace(tzinfo=None).isoformat(),timezone='UTC',notes='Nouvelle date pendant appel'))
    before_changed=card(b,changed);finish(agents[2],changing_id)
    assert card(b,changed)['stage_id']==before_changed['stage_id']
    assert agents[2].request('GET','/api/callbacks/'+str(changed_callback))['callback']['status']=='scheduled'
    # A later higher-ranked provider result cannot overwrite a human's newer
    # pipeline decision, and call history remains single and immutable.
    late_contact=seed(a,destination(81));late_id=uuid4()
    agents[2].request('POST','/api/telephony/test/intents',dict(id=str(late_id),destination=destination(81),campaign_id=a['id']),201)
    late_parent,_=voice(agents[2],late_id);current=row(late_id);late_child='CA'+uuid4().hex
    signed('status',late_id,dict(CallSid=late_child,ParentCallSid=late_parent,From=current['caller_number'],To=current['destination'],CallStatus='busy',SequenceNumber='1'))
    with engine.begin() as db:query(db,"UPDATE staging.voice_completion_jobs SET next_attempt_at=clock_timestamp()-interval '1 second' WHERE intent_id=:id",id=late_id)
    completion.process_once(engine,profile)
    chosen=admin.request('POST','/api/campaigns/'+a['id']+'/stages',dict(name='Choix manuel '+uuid4().hex,color='blue'),201)
    current_card=card(a,late_contact)
    agents[2].request('POST','/api/campaigns/'+a['id']+'/contacts/'+str(late_contact)+'/move',dict(request_id=str(uuid4()),stage_id=chosen['id'],version=current_card['version']))
    manual_card=card(a,late_contact)
    signed('finish',late_id,dict(CallSid=late_parent,DialCallSid=late_child,DialCallStatus='completed'))
    with engine.begin() as db:query(db,"UPDATE staging.voice_completion_jobs SET next_attempt_at=clock_timestamp()-interval '1 second' WHERE intent_id=:id",id=late_id)
    completion.process_once(engine,profile)
    assert card(a,late_contact)['stage_id']==manual_card['stage_id'] and card(a,late_contact)['version']==manual_card['version']
    with engine.connect() as db:
        assert query(db,"SELECT count(*) FROM staging.campaign_events WHERE action='call.finished' AND details->>'intent_id'=:id",id=str(late_id)).scalar_one()==1
    # Repeated outcomes still return a contact to the end of the queue, even
    # when its pipeline stage already is "no answer".
    requeued=seed(a,destination(83))
    with engine.begin() as db:
        query(db,"UPDATE staging.campaign_contacts SET stage_id=(SELECT id FROM staging.campaign_stages WHERE campaign_id=:campaign AND kind='no_answer') WHERE campaign_id=:campaign AND contact_id=:contact",campaign=a['id'],contact=requeued)
    before_requeue=card(a,requeued)
    seed(a,destination(84))
    requeue_id=uuid4()
    agents[2].request('POST','/api/telephony/test/intents',dict(id=str(requeue_id),destination=destination(83),campaign_id=a['id']),201)
    finish(agents[2],requeue_id,'no-answer')
    after_requeue=card(a,requeued)
    assert after_requeue['stage_id']==before_requeue['stage_id'] and after_requeue['queue_position']>before_requeue['queue_position']
    # An abandoned booking form must not strand terminal calls indefinitely.
    abandoned=seed(a,destination(86));abandoned_id=uuid4()
    agents[2].request('POST','/api/telephony/test/intents',dict(id=str(abandoned_id),destination=destination(86),campaign_id=a['id']),201)
    voice(agents[2],abandoned_id)
    agents[2].request('POST','/api/telephony/dialer/control',dict(action='hold',browser_id=str(browsers[2]),generation=states[2]['generation'],hold_token=str(uuid4()),campaign_id=a['id']))
    finish(agents[2],abandoned_id)
    assert row(abandoned_id)['settled_at'] is None
    with engine.begin() as db:query(db,"UPDATE staging.voice_dialer_sessions SET lease_until=clock_timestamp()-interval '1 second' WHERE actor_id=:id",id=agents[2].id)
    completion.process_once(engine,profile)
    assert row(abandoned_id)['settled_at'] is not None
    assert agents[2].request('GET','/api/telephony/dialer/session')['dialer']['mode']=='paused'
    # Historical caller identities survive inventory changes. New selections of
    # a missing number are blocked instead of silently substituting another one.
    unknown=destination(82);unknown_id=uuid4()
    agents[2].request('POST','/api/telephony/test/intents',dict(id=str(unknown_id),destination=unknown),201)
    with engine.begin() as db:
        query(db,"INSERT INTO staging.contacts(id,phone,profile,do_not_contact) VALUES (:id,:phone,'{}',true)",id=uuid4(),phone=unknown)
    assert voice(agents[2],unknown_id)[1].find('Dial') is None and row(unknown_id)['consumed_at'] is None
    with engine.begin() as db:
        query(db,'UPDATE staging.voice_numbers SET is_present=false WHERE id=:id',id=numbers['+442079460002'])
    config(b,numbers['+442079460002'],expected=409)
    assert row(first_id)['caller_number']=='+14165550200' and row(second_id)['caller_number']=='+442079460002'
    # A regional number becoming unavailable must not starve later eligible
    # contacts beyond the first SQL batch of one hundred.
    batch=admin.request('POST','/api/campaigns',dict(name='File longue '+uuid4().hex,timezone='America/Toronto'),201)
    admin.request('PUT','/api/campaigns/'+batch['id']+'/agents/'+str(agents[0].id),dict(is_active=True))
    with engine.begin() as db:query(db,'UPDATE staging.voice_numbers SET is_present=true WHERE id=:id',id=numbers['+442079460002'])
    config(batch,numbers['+14165550200'],rules=[dict(country='GB',prefix='',number_id=numbers['+442079460002'])])
    batch_ids=[]
    with engine.begin() as db:
        # Re-running this isolated proof must not collide with its own earlier
        # synthetic data; choose an unoccupied prefix rather than random luck.
        for prefix in range(400):
            phone_prefix='+442079'+f'{prefix:03d}'
            if not query(db,'SELECT 1 FROM staging.contacts WHERE strpos(phone,:prefix)=1 LIMIT 1',prefix=phone_prefix).first():break
        else:raise ValueError('Synthetic UK batch range exhausted')
        for index in range(101):
            contact_id=uuid4();batch_ids.append(str(contact_id))
            query(db,"INSERT INTO staging.contacts(id,phone,profile) VALUES (:id,:phone,'{}')",id=contact_id,phone=phone_prefix+f'{index:03d}')
    admin.request('POST','/api/campaigns/'+batch['id']+'/contacts',dict(request_id=str(uuid4()),contact_ids=batch_ids))
    eligible=seed(batch,destination(85))
    with engine.begin() as db:query(db,'UPDATE staging.voice_numbers SET is_present=false WHERE id=:id',id=numbers['+442079460002'])
    batch_browser=browsers[0];batch_state=start(agents[0],batch_browser,batch)
    batch_call=next_call(agents[0],batch_browser,batch_state)
    assert batch_call['intent']['contact_id']==str(eligible)
    agents[0].request('POST','/api/telephony/dialer/control',dict(action='stop',browser_id=str(batch_browser),generation=batch_state['generation']))
    simple=admin.request('POST','/api/campaigns',dict(name='Numéro simple '+uuid4().hex,timezone='America/Toronto'),201)
    admin.request('PUT','/api/campaigns/'+simple['id']+'/agents/'+str(agents[2].id),dict(is_active=True))
    simple_contact=seed(simple,destination(99))
    # Choosing an owned campaign caller is a routine admin setting: an existing
    # MFA session remains valid without another login after fifteen minutes.
    with engine.begin() as db:
        session_created=query(db,'SELECT created_at FROM staging.identity_sessions WHERE token_hash=:hash',hash=digest(admin.token)).scalar_one()
        query(db,"UPDATE staging.identity_sessions SET created_at=clock_timestamp()-interval '20 minutes' WHERE token_hash=:hash",hash=digest(admin.token))
    try:
        admin.request('PUT','/api/telephony/campaigns/'+simple['id']+'/calling',dict(request_id=str(uuid4()),version=0,enabled=True,default_number_id=numbers['+14165550200'],hours=[],rules=[]))
    finally:
        with engine.begin() as db:query(db,'UPDATE staging.identity_sessions SET created_at=:created WHERE token_hash=:hash',created=session_created,hash=digest(admin.token))
    simple_browser=uuid4();simple_state=start(agents[2],simple_browser,simple)
    simple_call=next_call(agents[2],simple_browser,simple_state)
    assert simple_call['intent']['contact_id']==str(simple_contact)
    history=agents[2].request('GET','/api/telephony/calls?'+urlencode(dict(q=destination(99))))
    assert len(history['items'])==1 and history['items'][0]['contact_name']=='Contact composeur'
    assert history['items'][0]['campaign_name']==simple['name'] and history['items'][0]['caller_number']=='+14165550200'
    assert agents[2].request('GET','/api/telephony/calls?'+urlencode(dict(destination=destination(99),recordings_only='true')))['items']==[]
    assert agents[2].request('GET','/api/telephony/calls?'+urlencode(dict(q="%' OR true --")))['items']==[]
    shared=agents[1].request('GET','/api/telephony/calls?actor_id='+str(agents[2].id))
    assert any(row['id']==simple_call['intent']['id'] for row in shared['items'])
    assert any(row['id']==str(agents[2].id) for row in agents[2].request('GET','/api/telephony/call-agents')['items'])
    agents[2].request('GET','/api/telephony/calls?from_at=2026-11-02T00:00:00Z&until_at=2026-11-01T00:00:00Z',expected=400)
    agents[2].request('POST','/api/telephony/dialer/control',dict(action='stop',browser_id=str(simple_browser),generation=simple_state['generation']))
    # Per-campaign policy is immutable, replayable and projected by both the
    # candidate SQL and the final authorization gate. Due callbacks are exempt.
    flexible_campaign=admin.request('POST','/api/campaigns',dict(name='Règles souples '+uuid4().hex,timezone='UTC'),201)
    admin.request('PUT','/api/campaigns/'+flexible_campaign['id']+'/agents/'+str(agents[0].id),dict(is_active=True))
    chosen=dict(attempts_per_day=1,retry_minutes=1440,ring_seconds=50)
    updated=admin.request('PUT','/api/telephony/campaigns/'+flexible_campaign['id']+'/calling',dict(
        request_id=str(uuid4()),version=0,enabled=True,default_number_id=numbers['+14165550200'],hours=[],rules=[],policy=chosen))
    assert updated['settings']['policy']==chosen
    assert admin.request('GET','/api/telephony/campaigns/'+flexible_campaign['id']+'/calling')['settings']['policy']==chosen
    legacy_body={k:v for k,v in updated['settings'].items() if k!='policy'}
    legacy_body['request_id']=str(uuid4())
    assert admin.request('PUT','/api/telephony/campaigns/'+flexible_campaign['id']+'/calling',legacy_body)['settings']['policy']==chosen
    flexible_contact=seed(flexible_campaign,destination(101));flexible_browser=uuid4()
    flexible_state=start(agents[0],flexible_browser,flexible_campaign)
    launched=next_call(agents[0],flexible_browser,flexible_state)
    launched_id=UUID(launched['intent']['id'])
    assert launched['intent']['contact_id']==str(flexible_contact)
    xml=voice(agents[0],launched_id)[1]
    assert xml.find('Dial').get('timeout')=='50' and xml.find('Dial').get('timeLimit')=='1800'
    finish(agents[0],launched_id,'no-answer')
    no_answer_next=next_call(agents[0],flexible_browser,flexible_state)
    assert 'intent' not in no_answer_next
    assert no_answer_next['dialer']['mode']=='running'
    assert agents[0].request('GET','/api/telephony/dialer/session')['dialer']['mode']=='running'
    explicit_callback=schedule(agents[0],flexible_campaign,flexible_contact)
    with engine.begin() as db:query(db,"UPDATE staging.callbacks SET due_at=clock_timestamp()-interval '1 minute' WHERE id=:id",id=explicit_callback)
    recalled=next_call(agents[0],flexible_browser,flexible_state)
    assert recalled['intent']['callback_id']==str(explicit_callback)
    recalled_id=UUID(recalled['intent']['id'])
    recalled_parent,recalled_xml=voice(agents[0],recalled_id)
    assert recalled_xml.find('Dial') is not None
    signed('finish',recalled_id,dict(CallSid=recalled_parent,DialCallStatus='failed'))
    with engine.begin() as db:query(db,"UPDATE staging.voice_completion_jobs SET next_attempt_at=clock_timestamp()-interval '1 second' WHERE intent_id=:id",id=recalled_id)
    completion.process_once(engine,profile)
    assert agents[0].request('GET','/api/callbacks/'+str(explicit_callback))['callback']['status']=='scheduled'
    failed_next=next_call(agents[0],flexible_browser,flexible_state)
    assert 'intent' not in failed_next
    assert failed_next['dialer']['mode']=='running'
    assert agents[0].request('GET','/api/telephony/dialer/session')['dialer']['mode']=='running'
    agents[0].request('POST','/api/telephony/dialer/control',dict(action='stop',browser_id=str(flexible_browser),generation=flexible_state['generation']))

    # An assigned agent can confirm renewed interest and book immediately, but
    # cannot clear DNC, act outside their campaigns, or silently requeue contacts.
    renewed=seed(flexible_campaign,destination(102));enroll(a,renewed)
    renewed_path='/api/campaigns/'+flexible_campaign['id']+'/contacts/'+str(renewed)
    renewed_stage=next(s for s in admin.request('GET','/api/campaigns/'+flexible_campaign['id']+'/board')['stages'] if s['kind']=='non_interested')
    agents[0].request('POST',renewed_path+'/move',dict(request_id=str(uuid4()),version=card(flexible_campaign,renewed)['version'],stage_id=renewed_stage['id']))
    renewed_call=uuid4()
    agents[0].request('POST','/api/telephony/test/intents',dict(id=str(renewed_call),destination=destination(102),campaign_id=flexible_campaign['id']),201)
    assert voice(agents[0],renewed_call)[1].find('Dial') is not None
    details=agents[0].request('GET',renewed_path)
    restore_body=dict(request_id=str(uuid4()),confirmation='CLIENT_INTERESSE',expected_updated_at=details['contact']['contact_updated_at'],reason='OK')
    agents[1].request('POST',renewed_path+'/reconsider',restore_body,403)
    agents[0].request('POST',renewed_path+'/reconsider',{**restore_body,'confirmation':'AUTOMATIQUE'},422)
    agents[0].request('POST',renewed_path+'/reconsider',{**restore_body,'expected_updated_at':'2000-01-01T00:00:00Z'},409)
    restored=agents[0].request('POST',renewed_path+'/reconsider',restore_body)
    assert restored['non_interested'] is False
    assert agents[0].request('POST',renewed_path+'/reconsider',restore_body)==restored
    finish(agents[0],renewed_call)
    restored_details=agents[0].request('GET',renewed_path)
    assert restored_details['contact']['non_interested'] is False
    assert sum(e['action']=='contact.reconsidered' for e in restored_details['events'])==1
    with engine.connect() as db:
        kinds=query(db,'''SELECT s.kind FROM staging.campaign_contacts m JOIN staging.campaign_stages s ON s.id=m.stage_id
            WHERE m.contact_id=:id AND m.is_active''',id=renewed).scalars().all()
        assert kinds and set(kinds)=={'non_interested'}
    requested=schedule(agents[0],flexible_campaign,renewed)
    from app.qualification import SCHEMA
    answers={}
    for field in SCHEMA['fields']:
        condition=field['condition']
        if condition and answers.get(condition[0]) not in condition[1]:continue
        answers[field['key']]=field['options'][0] if field['options'] else ('H2X 1Y4' if field['key']=='postal_code' else 'Confirmé avec le client')
    booked=agents[0].request('POST','/api/calendar',dict(id=str(uuid4()),campaign_id=flexible_campaign['id'],contact_id=str(renewed),
        membership_version=card(flexible_campaign,renewed)['version'],local_start=(datetime.now(timezone.utc)+timedelta(days=2)).replace(tzinfo=None,second=0,microsecond=0).isoformat(),
        timezone='UTC',duration_minutes=30,qualification=dict(schema_version=SCHEMA['schema_version'],answers=answers)),201)
    assert booked['status']=='booked'
    assert agents[0].request('GET','/api/callbacks/'+str(requested))['callback']['status']=='cancelled'
    dnc=seed(flexible_campaign,destination(103));dnc_path='/api/campaigns/'+flexible_campaign['id']+'/contacts/'+str(dnc)
    dnc_stage=next(s for s in admin.request('GET','/api/campaigns/'+flexible_campaign['id']+'/board')['stages'] if s['kind']=='do_not_contact')
    agents[0].request('POST',dnc_path+'/move',dict(request_id=str(uuid4()),version=card(flexible_campaign,dnc)['version'],stage_id=dnc_stage['id']))
    dnc_details=agents[0].request('GET',dnc_path)
    agents[0].request('POST',dnc_path+'/reconsider',dict(request_id=str(uuid4()),confirmation='CLIENT_INTERESSE',expected_updated_at=dnc_details['contact']['contact_updated_at']),409)
    agents[0].request('POST','/api/telephony/test/intents',dict(id=str(uuid4()),destination=destination(103)),400)
    assert agents[0].request('GET',dnc_path)['contact']['do_not_contact'] is True

    # Previously verified ownership survives a bounded read outage, never an
    # account/permission error, a removed number, or more than 48 hours.
    with engine.begin() as db:
        query(db,"UPDATE staging.voice_numbers SET verified_at=clock_timestamp()-interval '25 hours' WHERE id=:id",id=numbers[profile.caller_number])
        query(db,"UPDATE staging.voice_directory_state SET synchronized_at=clock_timestamp()-interval '25 hours',last_error_code='provider_unavailable' WHERE account_sid=:account",account=profile.account_sid)
    grace=admin.request('GET','/api/telephony/numbers')
    assert next(n for n in grace['items'] if n['number']==profile.caller_number)['in_grace'] is True
    assert admin.request('GET','/api/reporting/live')['directory_warning']['severity']=='warning'
    allowed=agents[2].request('POST','/api/telephony/test/intents',dict(id=str(uuid4()),destination=destination(104)),201)
    agents[2].request('POST','/api/telephony/test/intents/'+allowed['intent']['id']+'/cancel',{})
    with engine.begin() as db:
        query(db,"UPDATE staging.voice_numbers SET verified_at=clock_timestamp()-interval '49 hours' WHERE id=:id",id=numbers[profile.caller_number])
        query(db,"UPDATE staging.voice_directory_state SET synchronized_at=clock_timestamp()-interval '49 hours' WHERE account_sid=:account",account=profile.account_sid)
    agents[2].request('POST','/api/telephony/test/intents',dict(id=str(uuid4()),destination=destination(105)),409)
    assert admin.request('GET','/api/reporting/live')['directory_warning']['severity']=='critical'
    with engine.begin() as db:
        query(db,"UPDATE staging.voice_numbers SET verified_at=clock_timestamp()-interval '25 hours' WHERE id=:id",id=numbers[profile.caller_number])
        query(db,"UPDATE staging.voice_directory_state SET synchronized_at=clock_timestamp()-interval '25 hours',last_error_code='provider_response_invalid' WHERE account_sid=:account",account=profile.account_sid)
    agents[2].request('POST','/api/telephony/test/intents',dict(id=str(uuid4()),destination=destination(106)),409)
    with engine.begin() as db:
        query(db,"UPDATE staging.voice_directory_state SET last_error_code='provider_unavailable' WHERE account_sid=:account",account=profile.account_sid)
        query(db,'UPDATE staging.voice_numbers SET is_present=false WHERE id=:id',id=numbers[profile.caller_number])
    agents[2].request('POST','/api/telephony/test/intents',dict(id=str(uuid4()),destination=destination(107)),409)
    with engine.begin() as db:
        query(db,"UPDATE staging.voice_numbers SET verified_at=clock_timestamp(),is_present=true WHERE id=:id",id=numbers[profile.caller_number])
        query(db,"UPDATE staging.voice_directory_state SET synchronized_at=clock_timestamp(),last_error_code=NULL WHERE account_sid=:account",account=profile.account_sid)
    # English referrals preserve one canonical contact and its original history,
    # while preventing it from returning to a French automatic queue.
    english_contact=seed(a,destination(108))
    english_path='/api/campaigns/'+a['id']+'/contacts/'+str(english_contact)
    referral_body=dict(request_id=str(uuid4()),version=0)
    Browser('agent').request('POST',english_path+'/english',referral_body,403)
    referral=agents[0].request('POST',english_path+'/english',referral_body)
    assert agents[0].request('POST',english_path+'/english',referral_body)==referral
    target_id=referral['destination_campaign_id']
    assert target_id!=a['id']
    original=card(a,english_contact)
    assert original['profile']['preferred_language']=='en' and original['version']==1
    agents[0].request('GET','/api/campaigns/'+target_id+'/board',expected=403)
    admin.request('PUT','/api/campaigns/'+target_id+'/agents/'+str(agents[1].id),dict(is_active=True))
    english_board=agents[1].request('GET','/api/campaigns/'+target_id+'/board')
    assert english_board['campaign']['name']=='Contacts anglophones'
    with engine.connect() as db:
        assert query(db,'SELECT count(*) FROM staging.campaign_contacts WHERE campaign_id=:campaign AND contact_id=:contact',campaign=target_id,contact=english_contact).scalar_one()==1
        assert query(db,"SELECT count(*) FROM staging.campaign_events WHERE contact_id=:contact AND action='contact.english_referred'",contact=english_contact).scalar_one()==1
        assert query(db,"SELECT s.name FROM staging.campaign_contacts m JOIN staging.campaign_stages s ON s.id=m.stage_id WHERE m.campaign_id=:campaign AND m.contact_id=:contact",campaign=a['id'],contact=english_contact).scalar_one()=='Anglais'
    # Reserving remains flexible in manual mode; final automatic authorization
    # must also reject a contact whose language changed after reservation.
    from app.telephony import dialer_service as automatic
    with engine.begin() as db:
        values=dict(actor=agents[1].id,admin=False,account=profile.account_sid)
        assert english_contact in [row['contact_id'] for row in automatic.candidates(db,values,campaign_id=target_id)]
        assert english_contact not in [row['contact_id'] for row in automatic.candidates(db,dict(actor=agents[0].id,admin=False,account=profile.account_sid),campaign_id=a['id'])]
    restricted=seed(a,destination(109))
    with engine.begin() as db:query(db,'UPDATE staging.contacts SET do_not_contact=true WHERE id=:id',id=restricted)
    agents[0].request('POST','/api/campaigns/'+a['id']+'/contacts/'+str(restricted)+'/english',dict(request_id=str(uuid4()),version=0),409)
    print('Dialer HTTP/PG: ownership, races, configurable prospecting, punctual callbacks, ringing, confirmed renewed interest/RDV, unchanged DNC, bounded caller continuity and warnings: PASS')
finally:
    server.should_exit=True;thread.join(5);engine.dispose()
