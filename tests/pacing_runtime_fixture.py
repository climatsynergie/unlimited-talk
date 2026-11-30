"""Campaign pacing, concurrent handoffs and telemetry over real PG/HTTP.

Every carrier SID/media stimulus is synthetic. No provider network is reachable.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
import asyncio,json,time
from uuid import uuid4
from unittest.mock import patch
from app.identity.service import query
from app.telephony.pool import core,ledger,runtime,pacing,presence

def run(f):
    engine,profile,campaign=f['engine'],f['profile'],f['campaign']
    agents=f['agents']
    for _ in range(7):
        agent=f['Browser']();agents.append(agent)
        with engine.begin() as db:
            query(db,'INSERT INTO staging.campaign_agents(campaign_id,user_id,assigned_by) VALUES (:campaign,:actor,:actor)',campaign=campaign,actor=agent.id)
    for agent in agents:agent.ready()
    with engine.begin() as db:
        for index in range(35):
            contact=uuid4()
            query(db,'INSERT INTO staging.contacts(id,phone) VALUES (:id,:phone)',id=contact,phone='+1416555'+str(8000+index))
            query(db,'INSERT INTO staging.campaign_contacts(campaign_id,contact_id,stage_id) VALUES (:campaign,:contact,:stage)',campaign=campaign,contact=contact,stage=f['stages'][0])
    def active(db):
        return [ledger.decode(s) for s in query(db,"SELECT snapshot FROM staging.pool_attempts WHERE state<>'finished'").scalars()]
    with engine.begin() as db:
        assert pacing.budget(db,profile,campaign,presence.eligible(db),active(db)).reason=='learning'
    def seed_history(db,*,poor=False,fast=False):
        stamp=runtime.now(db)
        row=core.Attempt(uuid4(),profile.account_sid,campaign,f['contacts'][0],'+14165550001',profile.caller_number,
            stamp-timedelta(minutes=5),state=core.State.FINISHED,call_sid='CA'+uuid4().hex,
            parent_terminal='completed' if poor or fast else 'no-answer',
            answered_at=stamp-timedelta(seconds=5) if poor or fast else None,
            connected_at=stamp-timedelta(seconds=4.7) if fast else None,
            actor_id=agents[0].id if fast else None,registration_id=agents[0].registration if fast else None,
            assignment_id=uuid4() if fast else None,child_call_sid='CA'+uuid4().hex if fast else None,
            child_terminal='completed' if fast else None,
            decision='pass' if poor or fast else None,finished_at=stamp-timedelta(seconds=1))
        query(db,"""INSERT INTO staging.pool_attempts(id,account_sid,campaign_id,contact_id,destination,call_sid,actor_id,state,revision,snapshot,created_at,finished_at)
            VALUES (:id,:account,:campaign,:contact,:destination,:call,:actor,'finished',0,CAST(:snapshot AS jsonb),:created,:finished)""",
            id=row.id,account=row.account_sid,campaign=row.campaign_id,contact=row.contact_id,destination=row.destination,
            actor=row.actor_id,call=row.call_sid,snapshot=ledger.encode(row),created=row.created_at,finished=row.finished_at)
    with engine.begin() as db:
        for index in range(50):seed_history(db,fast=index<5)
        decision=pacing.budget(db,profile,campaign,presence.eligible(db),active(db))
        assert (decision.target,decision.reason)==(20,'adaptive'),decision
    manual_actor=f['Browser']()
    with engine.connect() as db:
        transaction=db.begin()
        query(db,"""INSERT INTO staging.voice_intents(id,actor_id,session_hash,profile_hash,account_sid,application_sid,
            caller_number,destination,created_at,expires_at) VALUES (:id,:actor,:session,:profile,:account,:application,
            :caller,'+14165550999',clock_timestamp(),clock_timestamp()+interval '2 minutes')""",
            id=uuid4(),actor=manual_actor.id,session=f['digest'](manual_actor.token),profile='a'*64,
            account=profile.account_sid,application=profile.twiml_app_sid,caller=profile.caller_number)
        assert pacing.budget(db,profile,campaign,presence.eligible(db),active(db)).target==19,'Manual occupancy was not reserved'
        transaction.rollback()
    def plan():
        with engine.begin() as db:return runtime.plan_once(db,profile)
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(lambda _:plan(),range(35)))
    # SKIP LOCKED can legitimately skip a busy actor. Fill remaining permitted
    # credits serially, while still requiring concurrent calls never exceed 20.
    for _ in range(20):
        if plan() is None:break
    with engine.begin() as db:
        rows=active(db)
        assert len(rows)==20 and len({r.destination for r in rows})==20
        assert all(r.actor_id is None for r in rows),'Plans prematurely reserve agents'
        assert all(runtime.before_send(db,profile,r.id) for r in rows)
        runtime.trim(db,profile)
        assert len(active(db))==20,'Legacy trim cancelled adaptive credits'
    assert plan() is None,'Adaptive admission exceeded the global account cap'
    # The exact sender rechecks current capacity, not a stale saved multiplier.
    smaller=replace(profile,max_concurrent_calls=15)
    with engine.begin() as db:
        assert not runtime.before_send(db,smaller,rows[-1].id)
        runtime.trim(db,smaller)
        assert len(active(db))==15
    with engine.begin() as db:
        seed_history(db,poor=True)
        value=pacing.budget(db,profile,campaign,presence.eligible(db),active(db))
        assert (value.target,value.reason)==(10,'quality_backoff')
        recovered=pacing.budget(db,profile,campaign,presence.eligible(db),active(db),stamp=runtime.now(db)+timedelta(minutes=11))
        assert recovered.reason=='adaptive','Quality backoff never recovered after its window'
        runtime.trim(db,profile)
        assert len(active(db))==10
    with engine.connect() as db:
        transaction=db.begin()
        for _ in range(201):seed_history(db)
        value=pacing.budget(db,profile,campaign,presence.eligible(db),active(db))
        assert value.reason=='quality_backoff','A burst hid the recent failed handoff outside the sample'
        transaction.rollback()
    # Paused actors are unavailable immediately, not after their lease expires.
    for agent in agents[:7]:agent.request('POST','/api/telephony/pool/control',dict(action='pause'))
    with engine.begin() as db:
        runtime.trim(db,profile)
        assert len(active(db))==3
        remaining=sorted(active(db),key=lambda r:r.created_at)
        callback_row=remaining[-1];callback_owner=agents[7];callback_id=uuid4()
        query(db,"""INSERT INTO staging.callbacks(id,campaign_id,contact_id,owner_id,request_hash,due_at,timezone)
            VALUES (:id,:campaign,:contact,:owner,:hash,clock_timestamp()-interval '1 minute','America/Toronto')""",
            id=callback_id,campaign=campaign,contact=callback_row.contact_id,owner=callback_owner.id,hash='a'*64)
        runtime.update_context(db,callback_row.id,dict(callback_id=str(callback_id),callback_version=0,planned_by=str(callback_owner.id)))
        query(db,"UPDATE staging.pool_agents SET ready_since=clock_timestamp()-interval '1 minute' WHERE actor_id=:id",id=callback_owner.id)
        query(db,"UPDATE staging.inbound_registrations SET ready_since=clock_timestamp()-interval '1 minute' WHERE id=:id",id=callback_owner.registration)
    class FakeCalls:
        async def create(self,row,seconds):return dict(sid='CA'+uuid4().hex,status='queued')
    worker=f['Worker'](engine,profile,FakeCalls(),None)
    async def launch():
        for _ in range(3):
            with engine.begin() as db:job=ledger.take(db,profile.account_sid,calls_per_second=5)
            assert job and job['action']=='originate'
            await worker.execute(job)
    asyncio.run(launch())
    with engine.connect() as db:rows=active(db)
    assert len(rows)==3 and all(r.call_sid for r in rows)
    store=f['Composite'](f['Store'](engine,profile,f['pilot'],provider_quota=f['ProviderQuota'](100000)))
    fields={r.id:dict(CallSid=r.call_sid,From=r.caller_number,To=r.destination,Direction='outbound-api',CallStatus='in-progress') for r in rows}
    for row in rows:
        f['signed']('pool-status',row.id,fields[row.id]|dict(SequenceNumber='1'))
        claim=store.claim(dict(intent_id=str(row.id),call_sid=row.call_sid,pilot_id=str(f['pilot'].identifier)))
        assert claim
        store.result(claim,f['vm'].Result('HUMAN','HUMAN'),stop_confirmed=True)
    regular=next(row for row in rows if row.id!=callback_row.id)
    xml=f['signed']('pool-wait',regular.id,fields[regular.id])
    assert xml.find('Dial/Client') is not None
    with engine.connect() as db:
        assert ledger.read(db,regular.id).actor_id!=callback_owner.id,'An ordinary answer stole the due callback owner'
    with ThreadPoolExecutor(max_workers=3) as pool:
        results=list(pool.map(lambda r:f['signed']('pool-wait',r.id,fields[r.id]),[r for r in rows if r.id!=regular.id]))
    assert all(xml.find('Dial/Client') is not None for xml in results)
    with engine.begin() as db:
        rows=active(db)
        assert len({r.actor_id for r in rows})==3,'Simultaneous answers reached the same agent'
        assert {r.actor_id for r in rows}=={a.id for a in agents[7:]}
        assert ledger.read(db,callback_row.id).actor_id==callback_owner.id
        pacing.refresh(db,profile)
    telemetry=agents[7].request('GET','/api/inbound/reception')['pool']['activity']
    assert telemetry['connecting_calls']==3 and telemetry['ready_agents']==0
    # Unassigned observers cannot read another campaign's live counters.
    outsider=f['Browser']()
    with engine.connect() as db:assert pacing.activity(db,campaign,outsider.actor()) is None
    # A readiness race can still leave an answered caller without an agent.
    # Bound that path, retain its outcome and never insert a recorded hold ad.
    with engine.begin() as db:
        stamp=runtime.now(db);contact=uuid4()
        query(db,"INSERT INTO staging.contacts(id,phone) VALUES (:id,'+14165550998')",id=contact)
        orphan=core.Attempt(uuid4(),profile.account_sid,campaign,contact,'+14165550998',profile.caller_number,stamp-timedelta(seconds=5))
        ledger.save(db,core.Effect(orphan),expected_revision=None)
        orphan=runtime.save(db,core.dispatch(orphan),orphan)
        orphan=runtime.save(db,core.parent_status(orphan,account_sid=profile.account_sid,call_sid='CA'+uuid4().hex,
            status='in-progress',sequence=1,now=stamp-timedelta(seconds=3)),orphan)
        runtime.save(db,core.classify(orphan,verdict='HUMAN',reason='HUMAN',stop_confirmed=True,
            now=stamp-timedelta(seconds=2.8),policy=runtime.POLICY),orphan)
    orphan_fields=dict(CallSid=orphan.call_sid,From=orphan.caller_number,To=orphan.destination,Direction='outbound-api',CallStatus='in-progress')
    # Ledger ASSIGN events use the actual database clock even when the fake
    # answer timestamp is old. Exercise the real post-classification deadline.
    time.sleep(2.05)
    xml=f['signed']('pool-wait',orphan.id,orphan_fields)
    assert xml.find('Hangup') is not None and xml.find('Say') is None and xml.find('Pause') is None
    with engine.connect() as db:
        assert ledger.read(db,orphan.id).state==core.State.ENDING
        assert runtime.context(db,orphan.id)['outcome']=='abandoned_no_agent'
    f['signed']('pool-status',orphan.id,orphan_fields|dict(CallStatus='completed',SequenceNumber='3'))
    for agent in agents[7:]:agent.request('POST','/api/telephony/pool/control',dict(action='pause'))
    with engine.begin() as db:
        runtime.trim(db,profile)
        assert all(r.state==core.State.OFFERED for r in active(db)),'Pause cut an already answered offer'
    print(json.dumps(dict(status='PASS',real_pstn_calls=0,concurrent_planners=5,planned_calls=20,
        duplicate_destinations=0,global_cap_preserved=True,manual_occupancy_reserved=True,dispatch_capacity_rechecked=True,
        adaptive_trim_preserved=True,pause_reclaims_unlaunched=True,poor_handoff_backoff=True,
        cooldown_recovers=True,simultaneous_humans=3,distinct_recipients=3,
        callback_owner_preserved=True,no_agent_deadline_enforced=True,no_agent_outcome_retained=True,
        no_recorded_hold_message=True,answered_offers_survive_pause=True,
        authenticated_live_telemetry=True,unassigned_telemetry_denied=True)),flush=True)
