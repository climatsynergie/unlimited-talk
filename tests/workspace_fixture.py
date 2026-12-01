"""Real application endpoints on synthetic-only PostgreSQL; no carrier network."""
from datetime import datetime,timedelta,timezone
import json,hashlib,io,wave
from uuid import uuid4
from unittest.mock import patch
from urllib.parse import urlencode
from app.identity.service import query
from app.identity.security import digest,COOKIE
from app.telephony import archive_storage
from app.qualification import contact_snapshot


def seed(f):
    assert f['os'].environ['DB_HOST']=='db' and f['os'].environ['COMMUNICATIONS_MODE']=='disabled'
    engine=f['engine'];owner,peer=f['agents'][:2];admin=f['Browser']();outsider=f['Browser']()
    campaign=f['campaign'];contact=f['contacts'][0];other=f['contacts'][1]
    call,earlier=uuid4(),uuid4();recording='RE'+uuid4().hex
    stamp=datetime.now(timezone.utc)-timedelta(minutes=15)
    buffer=io.BytesIO()
    with wave.open(buffer,'wb') as audio:
        audio.setnchannels(2);audio.setsampwidth(2);audio.setframerate(8000);audio.writeframes(b'\0'*32000)
    content=buffer.getvalue()
    with engine.begin() as db:
        query(db,"UPDATE staging.identity_users SET role='admin',mfa_secret=:secret,display_name='Responsable QA' WHERE id=:id",
            secret=f['app'].state.identity_cipher.encrypt(b'JBSWY3DPEHPK3PXP').decode(),id=admin.id)
        query(db,"UPDATE staging.identity_users SET display_name=:name WHERE id=:id",name='Agent témoin',id=owner.id)
        query(db,"UPDATE staging.identity_users SET display_name=:name WHERE id=:id",name='Agent lecteur',id=peer.id)
        for agent in (owner,peer):
            query(db,'INSERT INTO staging.campaign_agents(campaign_id,user_id,assigned_by,is_active) VALUES (:campaign,:actor,:admin,true) ON CONFLICT(campaign_id,user_id) DO UPDATE SET is_active=true',campaign=campaign,actor=agent.id,admin=admin.id)
        query(db,"UPDATE staging.contacts SET profile=CAST(:profile AS jsonb) WHERE id=:id",id=contact,
            profile=json.dumps(dict(display_name='Cliente témoin',address='12 rue des Pins',city='Québec',postal_code='G1A 0A1')))
        for index in range(26):
            cid=uuid4()
            query(db,'INSERT INTO staging.contacts(id,phone,profile) VALUES (:id,:phone,CAST(:profile AS jsonb))',id=cid,
                phone='+1514555'+str(6000+index),profile=json.dumps(dict(display_name=f'Recherche équipe {index:02d}',city='Longueuil')))
            query(db,'INSERT INTO staging.campaign_contacts(campaign_id,contact_id,stage_id) VALUES (:campaign,:contact,:stage)',campaign=campaign,contact=cid,stage=f['stages'][0])
        for identifier,created in ((earlier,stamp-timedelta(minutes=10)),(call,stamp)):
            query(db,'''INSERT INTO staging.voice_intents(id,actor_id,session_hash,profile_hash,account_sid,application_sid,
                caller_number,destination,state,parent_call_sid,created_at,expires_at,consumed_at,finished_at,outcome,campaign_id,contact_id)
                VALUES (:id,:actor,:session,:profile,:account,:application,:caller,:phone,'finished',:parent,:at,:expires,:at,:end,'completed',:campaign,:contact)''',
                id=identifier,actor=owner.id,session=digest(owner.token),profile='a'*64,account=f['profile'].account_sid,
                application=f['profile'].twiml_app_sid,caller=f['profile'].caller_number,phone='+14165559000',parent='CA'+uuid4().hex,
                at=created,expires=created+timedelta(minutes=2),end=created+timedelta(minutes=3),campaign=campaign,contact=contact)
        checksum=hashlib.sha256(content).hexdigest();key=archive_storage.object_key(earlier,recording,checksum)
        parent=query(db,'SELECT parent_call_sid FROM staging.voice_intents WHERE id=:id',id=earlier).scalar_one()
        query(db,"INSERT INTO staging.voice_recordings(sid,intent_id,call_sid,state,duration,channels,object_key,checksum) VALUES (:sid,:id,:parent,'archived',1,2,:key,:checksum)",sid=recording,id=earlier,parent=parent,key=key,checksum=checksum)
        query(db,'INSERT INTO staging.voice_archive_jobs(recording_sid,archived_at,content_bytes,sample_rate) VALUES (:sid,clock_timestamp(),:size,8000)',sid=recording,size=len(content))
        queue=uuid4();incoming=uuid4()
        query(db,"INSERT INTO staging.inbound_queues(id,name,phone,timezone,created_by) VALUES (:id,'Réception équipe QA','+14165550999','America/Toronto',:admin)",id=queue,admin=admin.id)
        query(db,"""INSERT INTO staging.inbound_calls(id,queue_id,account_sid,parent_call_sid,caller_number,called_number,caller_fingerprint,state,outcome,agent_id,received_at,connected_at,finished_at)
            VALUES (:id,:queue,:account,:sid,'+14165559000','+14165550999',:fingerprint,'finished','answered',:actor,:at,:at,:end)""",
            id=incoming,queue=queue,account=f['profile'].account_sid,sid='CA'+uuid4().hex,fingerprint='f'*64,actor=owner.id,at=stamp-timedelta(hours=1),end=stamp-timedelta(minutes=58))
    def booking(identifier,source=True):
        with engine.connect() as db:
            version=query(db,'SELECT version FROM staging.campaign_contacts WHERE campaign_id=:campaign AND contact_id=:contact',campaign=campaign,contact=contact).scalar_one()
            saved=contact_snapshot(db,campaign,contact)
        body=dict(id=str(identifier),campaign_id=str(campaign),contact_id=str(contact),membership_version=version,
            local_start=(datetime.now(timezone.utc)+timedelta(days=2)).replace(tzinfo=None,second=0,microsecond=0).isoformat(),
            timezone='America/Toronto',duration_minutes=30,notes='Visite à préparer',qualification=None,qualification_revision=saved['revision'] if saved else None)
        if source:body['source_intent_id']=str(earlier)
        return body
    return dict(owner=owner,peer=peer,admin=admin,outsider=outsider,campaign=campaign,contact=contact,other=other,
        call=call,earlier=earlier,recording=recording,booking=booking,queue=queue,incoming=incoming,audio=content)


def run(f):
    values=seed(f);owner=values['owner'];peer=values['peer'];admin=values['admin'];outsider=values['outsider'];campaign=values['campaign']
    prefix='/api/campaigns/'+str(campaign)
    found=peer.request('GET',prefix+'/board?q=Recherche%20%C3%A9quipe')
    stage=next(s for s in found['stages'] if s['id']==str(f['stages'][0]))
    assert stage['total']==26 and len(stage['items'])==20
    more=peer.request('GET',prefix+'/cards?'+urlencode(dict(stage_id=stage['id'],after=stage['items'][-1]['queue_position'],q='Recherche équipe')))
    assert len(more['items'])==6 and not more['has_more']
    assert not ({c['contact_id'] for c in stage['items']} & {c['contact_id'] for c in more['items']})
    assert sum(s['total'] for s in peer.request('GET',prefix+'/board?q=%25')['stages'])==0
    assert sum(s['total'] for s in peer.request('GET',prefix+'/board?q=514%20555%206025')['stages'])==1
    outsider.request('GET',prefix+'/board?q=Recherche',expected=403)
    page=outsider.request('GET','/api/telephony/calls?actor_id='+str(owner.id))
    assert len(page['items'])==2 and page['items'][1]['recordings'][0]['sid']==values['recording']
    assert any(a['id']==str(owner.id) for a in outsider.request('GET','/api/telephony/call-agents')['items'])
    assert f['http']('GET','/api/telephony/calls')[0]==401
    assert f['http']('GET','/api/inbound/history')[0]==401
    assert outsider.request('GET','/api/inbound/history')['items'][0]['id']==str(values['incoming'])
    outsider.request('GET','/api/inbound/queues/'+str(values['queue'])+'/calls',expected=403)
    assert f['http']('GET','/api/telephony/recordings/'+values['recording']+'/audio')[0]==401
    # Read permission never permits another agent to control the call.
    peer.request('POST','/api/telephony/test/intents/'+str(values['call'])+'/cancel',{},expected=404)
    peer.request('POST','/api/telephony/test/intents/'+str(values['call'])+'/voicemail',{},expected=404)
    with patch('app.telephony.archive_storage.open_range',return_value=(iter([values['audio']]),lambda:None)):
        status,content=f['http']('GET','/api/telephony/recordings/'+values['recording']+'/audio',headers={'Cookie':COOKIE+'='+outsider.token})
        assert status==200 and content==values['audio']
    identifier=uuid4();body=values['booking'](identifier)
    # Foreign calls are readable, but linking the wrong contact must fail.
    invalid=body|dict(id=str(uuid4()),contact_id=str(values['other']))
    peer.request('POST','/api/calendar',invalid,expected=422)
    saved=peer.request('POST','/api/calendar',body,expected=201)
    assert saved['id']==str(identifier)
    assert peer.request('POST','/api/calendar',body,expected=201)['id']==str(identifier)
    day=datetime.now(timezone.utc).astimezone(__import__('zoneinfo').ZoneInfo('America/Toronto')).date().isoformat()
    path='/api/reporting/bookings?'+urlencode(dict(day=day,timezone='America/Toronto'))
    peer.request('GET',path,expected=403);outsider.request('GET',path,expected=403)
    result=admin.request('GET',path)
    assert result['total']==1 and result['items'][0]['creator_name']=='Agent lecteur'
    item=result['items'][0]
    assert item['call_association']=='explicit' and item['call_id']==str(values['earlier'])
    assert item['recordings'][0]['playback_path'].endswith(values['recording']+'/audio')
    assert item['phone']=='+14165559000' and item['profile']['city']=='Québec'
    assert admin.request('GET',path+'&agent_id='+str(owner.id))['total']==0
    admin.request('GET',path+'&before_id='+str(identifier),expected=400)
    assert admin.request('GET',path+'&'+urlencode(dict(before_id=str(identifier),before_created_at=item['created_at'])))['items']==[]
    # An older client payload without the new optional source still works.
    older=values['booking'](uuid4(),False)
    owner.request('POST','/api/calendar',older,expected=201)
    page=admin.request('GET',path)
    assert page['items'][0]['call_association']=='history' and page['items'][0]['call_id']==str(values['call'])
    assert page['items'][0]['recordings']==[],'Do not pass an older recording off as the latest call'
    # Exercise a full daily page plus tie-safe keyset navigation. Every row is
    # synthetic and the out-of-day control must never leak into today's result.
    with f['engine'].begin() as db:
        for index in range(22):
            query(db,"""INSERT INTO staging.appointments(id,campaign_id,contact_id,created_by,request_hash,starts_at,ends_at,timezone,notes,created_at)
                SELECT :id,campaign_id,contact_id,created_by,request_hash,starts_at,ends_at,timezone,notes,
                CASE WHEN :outside THEN created_at-interval '2 days' ELSE created_at END
                FROM staging.appointments WHERE id=:source""",id=uuid4(),source=identifier,outside=index==21)
    first=admin.request('GET',path)
    assert first['total']==23 and len(first['items'])==20 and first['next_cursor']
    cursor=first['next_cursor']
    second=admin.request('GET',path+'&'+urlencode(dict(before_id=cursor['id'],before_created_at=cursor['created_at'])))
    assert len(second['items'])==3 and second['next_cursor'] is None
    assert not ({row['id'] for row in first['items']} & {row['id'] for row in second['items']})
    print(json.dumps(dict(status='PASS',real_http=True,postgres=True,real_pstn_calls=0,
        shared_history=True,shared_private_audio=True,owner_only_call_controls=True,
        campaign_search_beyond_first_page=True,literal_search=True,formatted_phone_search=True,
        unassigned_campaign_denied=True,explicit_booking_call_link=True,wrong_contact_denied=True,
        booking_replay=True,old_booking_payload=True,daily_admin_only=True,daily_cursor=True,history_match_labelled=True)))

    # Run the existing appointment-context integration suite in this same
    # disposable HTTP/PostgreSQL environment, preserving queue ACL assertions.
    from pathlib import Path
    root=Path('/tests')
    base=(root/'backend-reconfirmation-integration.py').read_text().split('try:\n    result=unittest.TextTestRunner',1)[0]
    base=base.replace("base='http://127.0.0.1:8000'","base='http://127.0.0.1:18101'")
    namespace=dict(QUALIFICATION=json.loads((root/'qualification-fixture.json').read_text()),__name__='__qa_call_context__')
    try:
        exec(compile(base+'\n'+(root/'call-appointment-context-integration.py').read_text(),'call_context_regression.py','exec'),namespace)
    except SystemExit as result:
        assert result.code==0,'Appointment context integration failed'
