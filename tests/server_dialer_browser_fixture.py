"""Only mounted in an internal disposable test, never copied into an app image."""
import hmac,json,os,time
from uuid import UUID,uuid4
from xml.etree import ElementTree as ET
from fastapi import HTTPException,Request
from app.identity.service import query
from app.telephony.pool import runtime,ledger,pacing
from app.telephony.twilio_voice import incoming_identity
from app.telephony.pool.observer import Composite
from app.telephony.vmhunter_observer import Store,ProviderQuota
from app.telephony import vmhunter as vm,completion

def serve(f):
    assert os.environ['DB_HOST']=='db' and os.environ['COMMUNICATIONS_MODE']=='disabled'
    app,engine,profile=f['app'],f['engine'],f['profile']
    agent, campaign=f['agents'][0],f['campaign']
    signed=f['signed'];calls={}
    store=Composite(Store(engine,profile,f['pilot'],provider_quota=ProviderQuota(100000)))
    def guard(request):
        if not hmac.compare_digest(request.headers.get('X-QA-Control',''),os.environ['QA_FIXTURE_TOKEN']):raise HTTPException(403)
    @app.get('/api/__qa/pool/ready')
    def ready(request:Request):guard(request);return {'ready':True}
    @app.post('/api/__qa/pool/bootstrap')
    def bootstrap(request:Request):
        guard(request)
        return dict(token=agent.token,csrf=agent.csrf,actor=str(agent.id),campaign=str(campaign))
    @app.post('/api/__qa/workspace/bootstrap')
    def workspace(request:Request):
        guard(request)
        from workspace_fixture import seed
        data=seed(f)
        from unittest.mock import patch
        data['audio_patch']=patch('app.telephony.archive_storage.open_range',side_effect=lambda key,checksum,size,start,end:(iter([data['audio'][start:end+1]]),lambda:None))
        data['audio_patch'].start()
        appointment=uuid4()
        data['peer'].request('POST','/api/calendar',data['booking'](appointment),expected=201)
        return dict(agent=dict(token=data['peer'].token,csrf=data['peer'].csrf),
            admin=dict(token=data['admin'].token,csrf=data['admin'].csrf),campaign=str(campaign),
            appointment=str(appointment),recording=data['recording'])
    @app.post('/api/__qa/pool/next')
    def advance(request:Request):
        guard(request)
        with engine.begin() as db:
            existing=query(db,"SELECT snapshot FROM staging.pool_attempts WHERE campaign_id=:campaign AND state='dispatching' AND actor_id IS NULL ORDER BY created_at LIMIT 1",campaign=campaign).scalar_one_or_none()
            row=ledger.decode(existing) if existing else runtime.plan_once(db,profile)
            assert row,'Real browser readiness did not allow a server attempt'
            fields=dict(AccountSid=profile.account_sid,CallSid='CA'+uuid4().hex,From=row.caller_number,To=row.destination,Direction='outbound-api',CallStatus='in-progress')
        # Provider-only stimulus; all reservation, classification admission,
        # assignment, offer authorization and CRM changes remain real SQL/API.
        signed('pool-status',row.id,{k:v for k,v in (fields|dict(SequenceNumber='1')).items() if k!='AccountSid'})
        payload=dict(intent_id=str(row.id),call_sid=fields['CallSid'],pilot_id=str(f['pilot'].identifier))
        claim=store.claim(payload);assert claim
        store.result(claim,vm.Result('HUMAN','HUMAN'),stop_confirmed=True)
        xml=signed('pool-answer',row.id,{k:v for k,v in fields.items() if k!='AccountSid'})
        assert xml.find('Say') is not None and xml.find('Dial') is None
        xml=signed('pool-wait',row.id,{k:v for k,v in fields.items() if k!='AccountSid'})
        assert xml.find('Say') is None
        assert xml.find('Dial/Client') is not None
        with engine.connect() as db:actual=ledger.read(db,row.id)
        assert actual.actor_id==agent.id
        calls[str(row.id)]=dict(row=actual,fields=fields,child='CA'+uuid4().hex)
        return dict(id=str(row.id),contact=str(row.contact_id),number=row.destination)
    @app.post('/api/__qa/pool/pending')
    def pending(request:Request):
        guard(request)
        with engine.begin() as db:
            row=runtime.plan_once(db,profile);assert row
        with engine.begin() as db:
            spare=runtime.plan_once(db,profile);assert spare
        with engine.begin() as db:pacing.refresh(db,profile)
        return {'ok':True}
    @app.post('/api/__qa/pool/{identifier}/connect')
    def connect(identifier:UUID,request:Request):
        guard(request);value=calls[str(identifier)];row=value['row']
        params=dict(CallSid=value['child'],ParentCallSid=row.call_sid,From=row.caller_number,To='client:'+incoming_identity(row.registration_id))
        signed('pool-agent-answer',identifier,params)
        with engine.begin() as db:runtime.trim(db,profile)
        return {'ok':True}
    @app.post('/api/__qa/pool/{identifier}/finish')
    def finish(identifier:UUID,request:Request):
        guard(request);value=calls[str(identifier)];row=value['row']
        params=dict(CallSid=value['child'],ParentCallSid=row.call_sid,From=row.caller_number,To='client:'+incoming_identity(row.registration_id),CallStatus='completed',CallDuration='30',SequenceNumber='2')
        signed('pool-agent-status',identifier,params)
        signed('pool-status',identifier,{k:v for k,v in (value['fields']|dict(CallStatus='completed',SequenceNumber='3')).items() if k!='AccountSid'})
        time.sleep(2.05)
        with engine.begin() as db:completion.settle(db,identifier)
        return {'ok':True}
    @app.get('/api/__qa/pool/state')
    def state(request:Request):
        guard(request)
        with engine.connect() as db:
            rows=[dict(r) for r in query(db,'SELECT id,state,actor_id,contact_id FROM staging.pool_attempts WHERE campaign_id=:id ORDER BY created_at',id=campaign).mappings()]
            appointments=[dict(r) for r in query(db,'SELECT id,contact_id,created_by,status FROM staging.appointments WHERE campaign_id=:id',id=campaign).mappings()]
            mode=query(db,'SELECT mode FROM staging.pool_agents WHERE actor_id=:id',id=agent.id).scalar_one_or_none()
            stages=[dict(r) for r in query(db,'SELECT cc.contact_id,s.kind FROM staging.campaign_contacts cc JOIN staging.campaign_stages s ON s.id=cc.stage_id WHERE cc.campaign_id=:id',id=campaign).mappings()]
        return dict(calls=rows,appointments=appointments,mode=mode,stages=stages)
    f['start_server']()
    print('Isolated shared dialer browser fixture ready; external calls disabled.',flush=True)
    while f['thread'].is_alive():time.sleep(1)
