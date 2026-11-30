"""Real HTTP/auth/PG; no carrier adapter or scheduler loop is started."""
from concurrent.futures import ThreadPoolExecutor
import json
from uuid import uuid4
from app.identity.service import query
from app.telephony.pool import config,ledger,presence,runtime,pacing

def run(f):
    engine,profile,campaign=f['engine'],f['profile'],f['campaign']
    agents=f['agents']
    def join():
        agent=f['Browser']()
        with engine.begin() as db:
            query(db,'INSERT INTO staging.campaign_agents(campaign_id,user_id,assigned_by) VALUES (:campaign,:id,:id)',
                campaign=campaign,id=agent.id)
        return agent
    while len(agents)<17:agents.append(join())
    assert config.agent_ids() is None
    for agent in agents:
        response=agent.request('GET','/api/telephony/dialer/campaigns')
        assert response['pool_available'] and response['pool_default'] and not response['pool_ready']
    with engine.connect() as db:
        assert query(db,'SELECT count(*) FROM staging.pool_attempts').scalar_one()==0
        assert query(db,'SELECT count(*) FROM staging.pool_agents').scalar_one()==0,'Opening the page started an agent'
    outsider=f['Browser']()
    assert not outsider.request('GET','/api/telephony/dialer/campaigns')['pool_default']
    outsider.request('POST','/api/telephony/pool/control',dict(action='start',campaign_id=str(campaign),registration_id=str(uuid4())),expected=403)
    future=join()
    assert future.request('GET','/api/telephony/dialer/campaigns')['pool_default'],'New assigned agents needed a second rollout'
    # A valid, already running classic session remains the default on reload.
    agent=agents[0];browser=str(uuid4())
    legacy=agent.request('POST','/api/telephony/dialer/control',dict(action='start',browser_id=browser,campaign_id=str(campaign)))['dialer']
    assert legacy['mode']=='running'
    assert not agent.request('GET','/api/telephony/dialer/campaigns')['pool_default']
    agent.request('POST','/api/telephony/pool/control',dict(action='start',campaign_id=str(campaign),registration_id=str(uuid4())),expected=404)
    agent.request('POST','/api/telephony/dialer/control',dict(action='stop',browser_id=browser,generation=legacy['generation']))
    assert agent.request('GET','/api/telephony/dialer/campaigns')['pool_default']
    # Registered/shared-ready agents can return to classic without creating an
    # intent. The classic start pauses shared admission in the same transaction.
    agent.ready()
    legacy=agent.request('POST','/api/telephony/dialer/control',dict(action='start',browser_id=browser,campaign_id=str(campaign)))['dialer']
    with engine.connect() as db:assert presence.row(db,agent.actor())['mode']=='paused'
    agent.request('POST','/api/telephony/pool/control',dict(action='start',campaign_id=str(campaign),registration_id=str(agent.registration)),expected=409)
    agent.request('POST','/api/telephony/dialer/control',dict(action='stop',browser_id=browser,generation=legacy['generation']))
    with engine.connect() as db:
        assert query(db,'SELECT count(*) FROM staging.voice_intents').scalar_one()==0
        assert query(db,'SELECT count(*) FROM staging.pool_attempts').scalar_one()==0
    # Twenty-one registered actors also exercise a future account beyond the
    # twenty-line capacity; the call cap must bind instead of throwing.
    team=agents+[future]
    while len(team)<21:team.append(join())
    def become_ready(member):
        if member.registration is None:return member.ready()
        member.request('PATCH','/api/inbound/reception/'+str(member.registration),dict(available=True,media_ready=True))
        member.request('POST','/api/telephony/pool/control',dict(action='start',campaign_id=str(campaign),registration_id=str(member.registration)))
    with ThreadPoolExecutor(max_workers=5) as workers:list(workers.map(become_ready,team))
    with engine.begin() as db:
        assert len(presence.eligible(db,campaign))==21
        for index in range(40):
            contact=uuid4()
            query(db,'INSERT INTO staging.contacts(id,phone) VALUES (:id,:phone)',id=contact,phone='+1416555'+str(7000+index))
            query(db,'INSERT INTO staging.campaign_contacts(campaign_id,contact_id,stage_id) VALUES (:campaign,:id,:stage)',campaign=campaign,id=contact,stage=f['stages'][0])
        decision=pacing.budget(db,profile,campaign,presence.eligible(db),[])
        assert decision.target==20
    def plan(_):
        with engine.begin() as db:return runtime.plan_once(db,profile)
    with ThreadPoolExecutor(max_workers=5) as workers:list(workers.map(plan,range(30)))
    for _ in range(20):
        if plan(None) is None:break
    with engine.begin() as db:
        rows=[ledger.decode(s) for s in query(db,"SELECT snapshot FROM staging.pool_attempts WHERE state<>'finished'").scalars()]
        assert len(rows)==20 and len({r.destination for r in rows})==20
        assert all(r.actor_id is None and r.call_sid is None for r in rows)
        assert all(runtime.before_send(db,profile,r.id) for r in rows)
        assert query(db,"SELECT count(*) FROM staging.pool_agents WHERE mode='ready'").scalar_one()==21
    print(json.dumps(dict(status='PASS',seventeen_agents_discover_default=True,future_agents_included=True,
        unassigned_agent_denied=True,classic_active_session_preserved=True,classic_fallback_pauses_shared=True,
        default_does_not_start_calls=True,ready_agents=21,concurrent_planners=5,planned_attempts=20,
        global_call_cap_preserved=True,real_calls_created=0)),flush=True)
