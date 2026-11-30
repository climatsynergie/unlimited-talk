"""No real provider network: signed callbacks, CRM and PG are actually executed."""
from concurrent.futures import ThreadPoolExecutor
import asyncio,json,time
from uuid import uuid4
from unittest.mock import patch
from app.identity.service import query
from app.telephony.pool import runtime,ledger,presence,pacing,core
from app.telephony.twilio_voice import incoming_identity

def run(f):
    engine,profile,campaign=f['engine'],f['profile'],f['campaign']
    agent=f['agents'][0];agent.ready()
    store=f['Composite'](f['Store'](engine,profile,f['pilot'],provider_quota=f['ProviderQuota'](100000)))
    def plan():
        with engine.begin() as db:return runtime.plan_once(db,profile)
    def active():
        with engine.connect() as db:
            return [ledger.decode(s) for s in query(db,"SELECT snapshot FROM staging.pool_attempts WHERE state<>'finished' ORDER BY created_at,id").scalars()]
    def read(identifier):
        with engine.connect() as db:return ledger.read(db,identifier)
    def pair():
        with ThreadPoolExecutor(max_workers=5) as pool:list(pool.map(lambda _:plan(),range(5)))
        for _ in range(2):
            if plan() is None:break
        rows=active();assert len(rows)==2 and len({r.destination for r in rows})==2
        with patch.object(runtime.dialer_service,'candidates',side_effect=AssertionError('third solo credit searched the queue')):
            assert plan() is None
        with engine.begin() as db:
            assert len(presence.eligible(db))==1
            assert all(runtime.before_send(db,profile,r.id) for r in rows)
            runtime.trim(db,profile)
        assert len(active())==2,'Two-line trim reverted to one credit'
        return rows
    class Carrier:
        def __init__(self):self.created=[];self.ended=[]
        async def create(self,row,seconds):
            self.created.append(row.id);return dict(sid='CA'+uuid4().hex,status='queued')
        async def end(self,row):self.ended.append(row.id)
    carrier=Carrier();worker=f['Worker'](engine,profile,carrier,None)
    async def launch_two():
        goal=len(carrier.created)+sum(r.call_sid is None for r in active())
        for _ in range(30):
            if len(carrier.created)>=goal:break
            with engine.begin() as db:job=ledger.take(db,profile.account_sid,calls_per_second=5)
            assert job,'Lost the committed originate command'
            await worker.execute(job)
        assert len(carrier.created)==goal
    def fields(row):
        return dict(CallSid=row.call_sid,From=row.caller_number,To=row.destination,Direction='outbound-api',CallStatus='in-progress')
    def human(row,delay=0):
        f['signed']('pool-status',row.id,fields(row)|dict(SequenceNumber='1'))
        claim=store.claim(dict(intent_id=str(row.id),call_sid=row.call_sid,pilot_id=str(f['pilot'].identifier)))
        assert claim
        if delay:time.sleep(delay)
        store.result(claim,f['vm'].Result('HUMAN','HUMAN'),stop_confirmed=True)
        # Start the durable post-classification handoff window, as the worker
        # does. The second-human recovery test must time from this decision.
        with engine.begin() as db:runtime.decide(db,row.id)
    def connect(row):
        xml=f['signed']('pool-answer',row.id,fields(row))
        assert xml.find('Say') is not None and xml.find('Dial') is None
        xml=f['signed']('pool-wait',row.id,fields(row))
        assert xml.find('Say') is None
        assert xml.find('Dial/Client') is not None
        assigned=read(row.id);assert assigned.actor_id==agent.id
        agent.request('POST','/api/inbound/reception/offers/'+str(row.id),dict(registration_id=str(agent.registration),accept=True))
        child=dict(CallSid='CA'+uuid4().hex,ParentCallSid=row.call_sid,From=row.caller_number,To='client:'+incoming_identity(agent.registration))
        f['signed']('pool-agent-answer',row.id,child)
        assert read(row.id).state==core.State.CONNECTED
        return child
    def finish(row,child):
        f['signed']('pool-agent-status',row.id,child|dict(CallStatus='completed',CallDuration='30',SequenceNumber='2'))
        f['signed']('pool-status',row.id,fields(row)|dict(CallStatus='completed',SequenceNumber='3'))
        assert read(row.id).state==core.State.FINISHED

    pair();asyncio.run(launch_two())
    machine,other=active()
    f['signed']('pool-status',machine.id,fields(machine)|dict(SequenceNumber='1'))
    with engine.begin() as db:
        runtime.trim(db,profile)
        assert ledger.read(db,other.id).state==core.State.RINGING,'An unclassified answer cancelled the other line'
    claim=store.claim(dict(intent_id=str(machine.id),call_sid=machine.call_sid,pilot_id=str(f['pilot'].identifier)))
    assert claim
    time.sleep(3.5)  # Replay the live slow verdict, rather than an instant mock.
    store.result(claim,f['vm'].Result('MACHINE','MACHINE'),stop_confirmed=True)
    xml=f['signed']('pool-answer',machine.id,fields(machine))
    assert xml.find('Hangup') is not None and xml.find('Dial') is None
    f['signed']('pool-status',machine.id,fields(machine)|dict(CallStatus='completed',SequenceNumber='3'))
    with engine.begin() as db:
        runtime.settle_unassigned(db,machine.id)
        assert not query(db,'SELECT 1 FROM staging.voice_intents WHERE id=:id',id=machine.id).first()
        assert presence.row(db,agent.actor())['mode']=='ready'
    assert read(other.id).state==core.State.RINGING
    assert plan() is not None,'Machine filtering did not refill the free second line'
    asyncio.run(launch_two())
    first,spare=active();assert all(r.call_sid for r in (first,spare))
    human(first,delay=3.2);child=connect(first)
    with engine.begin() as db:
        runtime.trim(db,profile)
        assert ledger.read(db,spare.id).state==core.State.ENDING
        assert not presence.eligible(db)
        assert presence.row(db,agent.actor())['mode']=='ready','A conversation paused the dialer'
    assert plan() is None,'A busy solo agent originated more calls'
    async def cancel_spare():
        for _ in range(20):
            with engine.begin() as db:job=ledger.take(db,profile.account_sid,calls_per_second=5)
            if not job:break
            await worker.execute(job)
            if spare.id in carrier.ended:break
        assert carrier.ended==[spare.id]
    asyncio.run(cancel_spare())
    assert read(spare.id).state==core.State.ENDING,'A local end request falsely freed capacity'
    # The carrier answers concurrently with cancellation: do not lose this
    # evidence or offer it to the agent who is already speaking to the first.
    f['signed']('pool-status',spare.id,fields(spare)|dict(SequenceNumber='1'))
    late=read(spare.id)
    assert late.state==core.State.ENDING and late.answered_at is not None
    with engine.connect() as db:assert runtime.context(db,spare.id)['outcome']=='answered_after_cancel'
    xml=f['signed']('pool-answer',spare.id,fields(spare))
    assert xml.find('Hangup') is not None and xml.find('Dial') is None and xml.find('Say') is None
    f['signed']('pool-status',spare.id,fields(spare)|dict(CallStatus='completed',SequenceNumber='3'))
    assert read(first.id).state==core.State.CONNECTED,'Spare cancellation cut the main conversation'
    finish(first,child)
    with engine.connect() as db:
        assert not presence.eligible(db),'The ten-second after-call period was skipped'
    time.sleep(2.05)
    with engine.begin() as db:assert f['completion'].settle(db,first.id)=='settled'
    time.sleep(8.1)
    agent.request('PATCH','/api/inbound/reception/'+str(agent.registration),dict(available=True,media_ready=True))
    with engine.begin() as db:
        stats=pacing.observations(db,profile.account_sid,campaign,runtime.now(db))
        assert stats['quality_backoff'],'Late answer vanished from quality evidence'
    # Accepted two-line operation must not silently become 1:1 for ten minutes
    # after the recorded race. It still obeys the actual busy/pause/capacity gates.
    pair();asyncio.run(launch_two())
    first,second=active()
    human(first);human(second);child=connect(first)
    with engine.begin() as db:
        runtime.trim(db,profile)
        assert ledger.read(db,second.id).state==core.State.SCREENING,'Trim cancelled an already answered call'
    time.sleep(2.05)
    xml=f['signed']('pool-wait',second.id,fields(second))
    assert xml.find('Hangup') is not None and xml.find('Say') is None
    f['signed']('pool-status',second.id,fields(second)|dict(CallStatus='completed',SequenceNumber='3'))
    assert read(second.id).actor_id is None,'Two simultaneous conversations were assigned to one actor'
    assert read(first.id).state==core.State.CONNECTED
    agent.request('POST','/api/telephony/pool/control',dict(action='pause'))
    with engine.begin() as db:runtime.trim(db,profile)
    assert read(first.id).state==core.State.CONNECTED
    assert plan() is None
    finish(first,child)
    print(json.dumps(dict(status='PASS',real_pstn_calls=0,ready_agents=1,cold_start_attempts=2,
        history_required=False,concurrent_planners=5,third_attempt_denied=True,
        unknown_answer_keeps_other_line=True,machine_filtered_without_agent=True,machine_refills_second_line=True,
        delayed_machine_filtered=True,delayed_human_connected=True,screening_deadline_ms=runtime.POLICY.screen_deadline_ms,
        spare_cancel_requested=True,main_conversation_preserved=True,late_answer_retained=True,
        no_duplicate_agent_assignment=True,second_answer_retained=True,aftercall_ten_seconds=True,
        two_lines_resume_after_quality_warning=True,explicit_pause_preserved=True,real_creates=0)),flush=True)
