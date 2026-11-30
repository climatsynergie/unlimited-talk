"""Shared adaptive scheduling and the explicit PSTN-parent/SDK-child bridge."""
from dataclasses import replace
from datetime import timedelta
from itertools import chain,islice
import json
from uuid import UUID,uuid4
from fastapi import HTTPException
from app.identity.service import query
from app.telephony import service,dialer_policy,dialer_service,incoming_presence
from app.telephony.pool import core,ledger,config,presence,pacing

# The pilot measured explicit MACHINE verdicts at 3.7 seconds. Allow that
# bounded analysis window, but route early human/uncertain results immediately.
# Real answer-to-agent latency remains a separate acceptance requirement.
POLICY=core.Policy(screen_deadline_ms=4000)

def now(db):return query(db,'SELECT clock_timestamp()').scalar_one()

def locked(db,identifier):
    initial=ledger.read(db,identifier)
    if initial is None:raise HTTPException(404,'Appel introuvable.')
    if initial.actor_id:query(db,'SELECT id FROM staging.identity_users WHERE id=:id FOR UPDATE',id=initial.actor_id)
    query(db,'SELECT id FROM staging.campaigns WHERE id=:id FOR KEY SHARE',id=initial.campaign_id)
    query(db,'SELECT id FROM staging.contacts WHERE id=:id FOR UPDATE',id=initial.contact_id)
    ledger.lock_account(db,initial.account_sid)
    return ledger.read(db,identifier,lock=True)

def save(db,effect,old):
    if effect.attempt.revision==old.revision:return old
    return ledger.save(db,effect,expected_revision=old.revision)

def context(db,identifier):
    return query(db,'SELECT context FROM staging.pool_attempts WHERE id=:id',id=identifier).scalar_one()

def update_context(db,identifier,values):
    query(db,'UPDATE staging.pool_attempts SET context=context||CAST(:value AS jsonb) WHERE id=:id',id=identifier,value=json.dumps(values,default=str))

def expire_reservations(db,actor):
    # The actor lock is held. These unconsumed reservations never created a
    # provider resource; retain their history and release their unique slot.
    for identifier in query(db,"""UPDATE staging.voice_intents SET state='expired',finished_at=expires_at
        WHERE actor_id=:actor AND state='reserved' AND expires_at<=clock_timestamp() RETURNING id""",actor=actor).scalars():
        service.event(db,identifier,'expired',{})

class SkipProposal(Exception):pass
class SkipAgent(Exception):pass

def plan_once(db,profile):
    if not config.enabled() or not config.installed(db):return None
    allowed=config.campaigns()
    if not allowed:return None
    # Discover prospects without the actor lock used by authenticated browser
    # requests and by live handoff. A large/rejected queue must not freeze the
    # receiver heartbeat or make SKIP LOCKED handoff overlook a ready agent.
    free=[dict(a) for a in presence.eligible(db,planning=True) if a['campaign_id'] in allowed]
    if not free:return None
    attempts=[ledger.decode(s) for s in query(db,"SELECT snapshot FROM staging.pool_attempts WHERE account_sid=:account AND state<>'finished'",account=profile.account_sid).scalars()]
    budgets={};searched={}
    for selected in free:
        campaign=selected['campaign_id']
        if campaign not in budgets:
            budgets[campaign]=pacing.budget(db,profile,campaign,free,attempts)
        decision=budgets[campaign]
        pending=sum(a.actor_id is None and a.campaign_id==campaign for a in attempts)
        if decision.target<=pending:continue
        values=dict(actor=selected['id'],admin=selected['role']=='admin',account=profile.account_sid)
        # Twenty materialised proposals keep all cursor/page SQL outside the
        # short locked admission transaction, using the tested keyset pages.
        proposals=list(islice(chain(dialer_service.candidates(db,values),
            dialer_service.candidates(db,values,selected['campaign_id'])),20))
        for candidate in proposals:
            if candidate['campaign_id'] not in allowed:continue
            try:
                with db.begin_nested():
                    actor=query(db,'SELECT * FROM staging.identity_users WHERE id=:id FOR UPDATE SKIP LOCKED',id=selected['id']).mappings().first()
                    if actor is None:raise SkipAgent()
                    fresh=next((a for a in presence.eligible(db,candidate['campaign_id']) if a['id']==actor['id']),None)
                    if fresh is None:raise SkipAgent()
                    actor=dict(actor,session_hash=fresh['session_hash'])
                    automatic=dict(generation=fresh['generation'],browser_id=fresh['browser_id'])
                    details=dialer_policy.prepare_context(db,actor,profile,candidate['phone'],candidate['campaign_id'],automatic)
                    stamp=now(db)
                    if not dialer_policy.requested_callback_attempt(db,details['callback_id'],details['callback_version'],profile.account_sid,candidate['phone']):
                        if dialer_policy.attempt_limits(db,profile,candidate['phone'],details['attempt_timezone'],stamp,candidate['campaign_id'])[1]:raise SkipProposal()
                    ledger.lock_account(db,profile.account_sid)
                    expire_reservations(db,actor['id'])
                    rows=query(db,"SELECT snapshot FROM staging.pool_attempts WHERE account_sid=:account AND state<>'finished'",account=profile.account_sid).scalars().all()
                    attempts=[ledger.decode(r) for r in rows]
                    if any(a.destination==candidate['phone'] for a in attempts):raise SkipProposal()
                    if query(db,"SELECT 1 FROM staging.voice_intents WHERE account_sid=:account AND destination=:phone AND state IN ('reserved','authorized','ringing','answered') AND (state<>'reserved' OR expires_at>clock_timestamp())",account=profile.account_sid,phone=candidate['phone']).first():raise SkipProposal()
                    # Recheck availability after all locks, not a stale roster.
                    available=[a for a in presence.eligible(db,candidate['campaign_id'])]
                    unassigned=sum(a.actor_id is None and a.campaign_id==candidate['campaign_id'] for a in attempts)
                    if details['callback_id'] and not any(a['id']==actor['id'] for a in available):raise SkipProposal()
                    decision=pacing.budget(db,profile,candidate['campaign_id'],available,attempts)
                    if decision.target<=unassigned:return None
                    if details['callback_id'] and len(available)<=unassigned:raise SkipProposal()
                    occupied=query(db,"SELECT count(*) FROM staging.voice_intents WHERE account_sid=:account AND state IN ('reserved','authorized','ringing','answered') AND (state<>'reserved' OR expires_at>clock_timestamp())",account=profile.account_sid).scalar_one()
                    inbound=query(db,"SELECT count(*) FROM staging.inbound_offers o JOIN staging.inbound_calls c ON c.id=o.call_id WHERE c.account_sid=:account AND o.state<>'finished'",account=profile.account_sid).scalar_one()
                    unprojected=query(db,"SELECT count(*) FROM staging.pool_attempts WHERE account_sid=:account AND state<>'finished' AND intent_id IS NULL",account=profile.account_sid).scalar_one()
                    if occupied+inbound+unprojected>=profile.max_concurrent_calls:return None
                    query(db,'UPDATE staging.pool_agents SET last_planned_at=clock_timestamp() WHERE actor_id=:id',id=actor['id'])
                    row=core.Attempt(uuid4(),profile.account_sid,candidate['campaign_id'],candidate['contact_id'],candidate['phone'],details['caller_number'],stamp)
                    ledger.save(db,core.Effect(row),expected_revision=None)
                    update_context(db,row.id,dict(details,planned_by=str(actor['id']),profile_hash=service.profile_hash(profile),
                        pacing=dict(target=decision.target,reason=decision.reason,samples=decision.samples)))
                    dispatched=save(db,core.dispatch(row),row)
                    pacing.publish(db,profile,candidate['campaign_id'],available,[*attempts,dispatched],decision,search='launched')
                    return dispatched
            except SkipAgent:break
            except SkipProposal:continue
            except HTTPException as error:
                if error.status_code not in {400,403,404,409}:raise
        searched[campaign]=decision
    # Telemetry row locks must be the LAST locks in this transaction. Writing
    # between two agents/proposals can deadlock a concurrent planner holding a
    # contact and waiting to publish. Rejected savepoints released their locks.
    for campaign in sorted(searched,key=str):
        pacing.publish(db,profile,campaign,free,attempts,searched[campaign],search='no_eligible_contact')
    return None

def before_send(db,profile,identifier):
    initial=ledger.read(db,identifier)
    info=context(db,identifier)
    actor=query(db,'SELECT * FROM staging.identity_users WHERE id=CAST(:id AS uuid) FOR UPDATE',id=info['planned_by']).mappings().one()
    actor=dict(actor,session_hash='')
    # Reuse the canonical policy, including live DNC and caller verification.
    configured=dialer_policy.campaign_allowed(db,actor,initial.campaign_id,now(db),True)
    query(db,'SELECT id FROM staging.contacts WHERE id=:id FOR UPDATE',id=initial.contact_id)
    row=locked(db,identifier)
    contact=query(db,'SELECT * FROM staging.contacts WHERE id=:id',id=row.contact_id).mappings().one()
    if (not config.enabled() or row.state!=core.State.DISPATCHING or row.call_sid
            or contact['do_not_contact'] or contact['non_interested'] or contact['phone']!=row.destination):return False
    dialer_policy.number(db,profile,UUID(info['caller_number_id']))
    free=presence.eligible(db,row.campaign_id)
    attempts=[ledger.decode(s) for s in query(db,"SELECT snapshot FROM staging.pool_attempts WHERE account_sid=:account AND state<>'finished'",account=profile.account_sid).scalars()]
    count=sum(a.actor_id is None and a.campaign_id==row.campaign_id for a in attempts)
    if pacing.budget(db,profile,row.campaign_id,free,attempts).target<count:return False
    if info.get('callback_id'):
        cb=query(db,'SELECT * FROM staging.callbacks WHERE id=CAST(:id AS uuid)',id=info['callback_id']).mappings().first()
        if not cb or cb['status']!='scheduled' or cb['version']!=info['callback_version'] or not any(str(a['id'])==info['planned_by'] for a in free):return False
    return True

def parent(db,profile,identifier,params,*,answer=False):
    row=locked(db,identifier)
    if (row.account_sid!=profile.account_sid or params.get('AccountSid')!=profile.account_sid
            or params.get('From')!=row.caller_number or params.get('To')!=row.destination
            or params.get('Direction','outbound-api')!='outbound-api'):
        raise HTTPException(403,'Notification sans appel associé.')
    seq=service.integer(params.get('SequenceNumber','0'),1000000)
    # The answer URL can arrive before/after status callbacks. It is separate
    # from their SequenceNumber stream and must still prove that answer once.
    if params.get('CallStatus')=='in-progress' and row.answered_at is None:answer=True
    if answer and row.answered_at is None:seq=max(seq,row.last_sequence+1)
    status='in-progress' if answer else params.get('CallStatus')
    effect=core.parent_status(row,account_sid=profile.account_sid,call_sid=params['CallSid'],status=status,sequence=seq,now=now(db))
    result=save(db,effect,row)
    if (row.state==core.State.ENDING and row.actor_id is None and row.answered_at is None
            and result.answered_at is not None):
        update_context(db,row.id,dict(outcome='answered_after_cancel'))
    project_state(db,result)
    return result

def decide(db,identifier):
    row=locked(db,identifier)
    if row.state!=core.State.SCREENING:return row
    if row.decision=='pass':
        # The durable ASSIGN event marks the end of classification. Counting
        # from answer would expire every slow result before an agent can take
        # it. Existing ledger rows already contain this event: no schema change.
        passed_at=query(db,"""SELECT created_at FROM staging.pool_events
            WHERE attempt_id=:id AND action='assign' ORDER BY revision LIMIT 1""",
            id=identifier).scalar_one_or_none() or row.answered_at
        if passed_at<now(db)-timedelta(seconds=2):
            update_context(db,row.id,dict(outcome='abandoned_no_agent'))
            return save(db,core.change(row,core.Action.END_CALL,state=core.State.ENDING),row)
    if row.decision is not None:return row
    result=query(db,'SELECT * FROM staging.pool_analyses WHERE attempt_id=:id AND result_at IS NOT NULL',id=identifier).mappings().first()
    stamp=now(db)
    effect=(core.classify(row,verdict=result['status'],reason=result['cause'],stop_confirmed=result['stop_confirmed'],now=stamp,policy=POLICY)
        if result else core.screen_timeout(row,stamp,POLICY))
    return save(db,effect,row)

def assign_once(db,profile,identifier):
    initial=ledger.read(db,identifier)
    if initial.state!=core.State.SCREENING or initial.decision!='pass':return initial
    info=context(db,identifier)
    # Never acquire an actor after account/attempt. Select+lock first, then
    # re-read the attempt and live eligibility under canonical resource order.
    owner=UUID(info['planned_by']) if info.get('callback_id') else None
    free=presence.eligible(db,initial.campaign_id,lock=True,owner=owner,protect_callbacks=owner is None)
    for candidate in free:
        if owner and candidate['id']!=owner:continue
        row=locked(db,identifier)
        expire_reservations(db,candidate['id'])
        if row.state!=core.State.SCREENING or row.decision!='pass':return row
        available={a['id']:a for a in presence.eligible(db,row.campaign_id,protect_callbacks=owner is None)}
        if candidate['id'] not in available:continue
        contact=query(db,'SELECT * FROM staging.contacts WHERE id=:id',id=row.contact_id).mappings().one()
        if contact['do_not_contact']:return row
        if info.get('callback_id'):
            callback=query(db,'SELECT * FROM staging.callbacks WHERE id=CAST(:id AS uuid) FOR KEY SHARE',id=info['callback_id']).mappings().first()
            if not callback or callback['status']!='scheduled' or callback['version']!=info['callback_version'] or callback['owner_id']!=candidate['id']:
                # A reschedule/transfer racing with ringing must not violate
                # the composite FK or complete that newer callback later.
                info=info|dict(callback_id=None,callback_version=None)
        stamp=now(db)
        a=core.Agent(candidate['id'],candidate['registration_id'],frozenset({row.campaign_id}),stamp+timedelta(seconds=1),candidate['idle_since'])
        selected=save(db,core.assign(row,a,uuid4(),stamp,callback_owner=owner),row)
        # Existing CRM/recording APIs keep their real actor and contact context.
        # The parent is explicitly PSTN, the child SDK. No artificial users/SIDs.
        query(db,'''INSERT INTO staging.voice_intents(id,actor_id,session_hash,profile_hash,account_sid,application_sid,
            caller_number,destination,state,parent_call_sid,created_at,expires_at,consumed_at,
            campaign_id,contact_id,caller_number_id,membership_version,attempt_timezone,
            callback_id,callback_version,dialer_generation,dialer_browser_id)
            VALUES (:id,:actor,:session,:profile,:account,:application,:caller,:destination,'authorized',:call,
            :created,:expires,:created,:campaign,:contact,CAST(:number AS uuid),:membership,:zone,
            CAST(:callback AS uuid),:callback_version,:generation,:browser)''',id=row.id,actor=a.id,
            session=candidate['session_hash'],profile=service.profile_hash(profile),account=profile.account_sid,
            application=profile.twiml_app_sid,caller=row.caller_number,destination=row.destination,call=row.call_sid,
            created=row.created_at,expires=row.created_at+timedelta(minutes=5),campaign=row.campaign_id,contact=row.contact_id,
            number=info['caller_number_id'],membership=info['membership_version'],zone=info['attempt_timezone'],
            callback=info.get('callback_id'),callback_version=info.get('callback_version'),generation=candidate['generation'],browser=candidate['browser_id'])
        query(db,'UPDATE staging.pool_attempts SET intent_id=:id WHERE id=:id',id=row.id)
        update_context(db,row.id,dict(session_hash=candidate['session_hash'],assignment_id=str(selected.assignment_id)))
        service.event(db,row.id,'pool.assigned',dict(assignment_id=str(selected.assignment_id),leg_roles='pstn-parent/sdk-child'))
        return selected
    return initial

def project_state(db,row):
    legacy=query(db,'SELECT * FROM staging.voice_intents WHERE id=:id FOR UPDATE',id=row.id).mappings().first()
    if not legacy:return
    if row.child_call_sid:service.attach_child(db,legacy,row.child_call_sid)
    if row.state==core.State.CONNECTED and legacy['state'] not in service.TERMINAL:
        query(db,"UPDATE staging.voice_intents SET state='answered' WHERE id=:id",id=row.id)
    if row.state==core.State.FINISHED:
        outcome=row.child_terminal or row.parent_terminal or 'failed'
        service.advance(db,legacy,outcome,3)
        service.event(db,row.id,'pool.finished',dict(status=outcome))

def agent_answer(db,profile,identifier,params):
    row=locked(db,identifier)
    info=context(db,identifier)
    receiver=query(db,'SELECT * FROM staging.inbound_registrations WHERE id=:id',id=row.registration_id).mappings().first()
    from app.telephony.twilio_voice import incoming_identity
    if (row.state not in {core.State.OFFERED,core.State.CONNECTED} or params.get('AccountSid')!=profile.account_sid
            or params.get('ParentCallSid')!=row.call_sid or params.get('To')!='client:'+incoming_identity(row.registration_id)
            or params.get('CallSid')==row.call_sid
            or not receiver or receiver['session_hash']!=info.get('session_hash') or receiver['closed_at']):
        raise HTTPException(403,'Proposition d’appel non associée.')
    accepted=query(db,'SELECT accepted_at FROM staging.pool_attempts WHERE id=:id',id=identifier).scalar_one()
    if not accepted:raise HTTPException(403,'L’agent n’a pas accepté cet appel.')
    actor=query(db,'''SELECT 1 FROM staging.identity_sessions s JOIN staging.identity_users u ON u.id=s.user_id
        WHERE s.user_id=:actor AND s.token_hash=:session AND s.mfa_verified AND s.expires_at>clock_timestamp() AND u.is_active''',
        actor=row.actor_id,session=receiver['session_hash']).first()
    if not actor:raise HTTPException(403,'Session révoquée.')
    updated=save(db,core.agent_connected(row,assignment_id=row.assignment_id,registration_id=row.registration_id,child_call_sid=params['CallSid'],now=now(db)),row)
    project_state(db,updated)
    service.event(db,row.id,'pool.connected',{'answer_to_agent_ms':core.answer_to_agent_ms(updated)})

def child_status(db,profile,identifier,params,*,finish=False):
    row=locked(db,identifier)
    from app.telephony.twilio_voice import incoming_identity
    if params.get('AccountSid')!=profile.account_sid:raise HTTPException(403,'Compte non associé.')
    if finish:
        if params.get('CallSid')!=row.call_sid:raise HTTPException(403,'Appel non associé.')
        call=params.get('DialCallSid');status=params.get('DialCallStatus')
    else:
        if params.get('ParentCallSid')!=row.call_sid or params.get('To')!='client:'+incoming_identity(row.registration_id):raise HTTPException(403,'Agent non associé.')
        call=params.get('CallSid');status=params.get('CallStatus')
    if status not in core.TERMINAL:return row
    if call==row.call_sid:raise HTTPException(403,'Jambes téléphoniques différentes requises.')
    if not call:
        # Dial's signed final response proves no SDK child was created.
        if not finish:return row
        updated=save(db,core.change(row,core.Action.NONE if row.parent_terminal else core.Action.END_CALL,
            state=core.State.FINISHED if row.parent_terminal else core.State.ENDING,child_terminal=status,
            finished_at=now(db) if row.parent_terminal else None),row)
    else:
        updated=save(db,core.child_ended(row,assignment_id=row.assignment_id,child_call_sid=call,status=status,now=now(db)),row)
    if call and params.get('CallDuration'):
        service.event(db,row.id,'status',dict(call_sid=call,status=status,duration_seconds=service.integer(params['CallDuration'],1800)))
    project_state(db,updated)
    return updated

def reject_before_send(db,identifier,reason):
    row=locked(db,identifier)
    if row.call_sid or row.state!=core.State.DISPATCHING:return row
    update_context(db,identifier,{('provider_rejected' if reason=='provider_refused' else 'rejected_before_resource'):reason})
    return save(db,core.change(row,state=core.State.FINISHED,parent_terminal='failed',finished_at=now(db)),row)

def trim(db,profile):
    """Cancel only pre-agent ringing work beyond the remaining ready capacity."""
    available=presence.eligible(db) if config.enabled() else []
    attempts=[ledger.decode(s) for s in query(db,"SELECT snapshot FROM staging.pool_attempts WHERE account_sid=:account AND state<>'finished'",account=profile.account_sid).scalars()]
    credits={}
    for campaign in {r.campaign_id for r in attempts}:
        decision=pacing.budget(db,profile,campaign,available,attempts)
        # Answered and ending calls already consume capacity. Never cancel a
        # person's answer because a stale roster or a multiplier changed.
        held=sum(r.actor_id is None and r.campaign_id==campaign and
            (r.answered_at is not None or r.state==core.State.ENDING) for r in attempts)
        credits[campaign]=max(0,decision.target-held)
    rows=query(db,"SELECT snapshot FROM staging.pool_attempts WHERE account_sid=:account AND actor_id IS NULL AND state IN ('dispatching','ringing','uncertain') ORDER BY created_at,id",account=profile.account_sid).scalars().all()
    for value in rows:
        initial=ledger.decode(value)
        if credits.get(initial.campaign_id,0)>0:
            credits[initial.campaign_id]-=1;continue
        row=locked(db,initial.id)
        if row.actor_id or row.answered_at is not None or row.state not in {core.State.DISPATCHING,core.State.RINGING,core.State.UNCERTAIN}:continue
        if row.call_sid:
            save(db,core.change(row,core.Action.END_CALL,state=core.State.ENDING),row)
            update_context(db,row.id,dict(outcome='cancelled_no_ready_agent'))
        else:
            pending=query(db,"SELECT 1 FROM staging.pool_commands WHERE attempt_id=:id AND action='originate' AND state='pending'",id=row.id).first()
            if pending:reject_before_send(db,row.id,'cancelled_before_send')

def settle_unassigned(db,identifier):
    value=query(db,'SELECT * FROM staging.pool_attempts WHERE id=:id',id=identifier).mappings().one()
    info=value['context']
    if value['state']!='finished' or value['intent_id'] or info.get('settled') or not info.get('planned_by'):return
    actor=query(db,'SELECT * FROM staging.identity_users WHERE id=CAST(:id AS uuid) FOR UPDATE',id=info['planned_by']).mappings().one()
    row=locked(db,identifier)
    info=context(db,identifier)
    if info.get('settled'):return
    contact=query(db,'SELECT * FROM staging.contacts WHERE id=:id',id=row.contact_id).mappings().one()
    card=query(db,'SELECT * FROM staging.campaign_contacts WHERE campaign_id=:campaign AND contact_id=:contact FOR UPDATE',campaign=row.campaign_id,contact=row.contact_id).mappings().first()
    if (row.call_sid and card and card['is_active'] and card['version']==info.get('membership_version')
            and not contact['do_not_contact'] and not contact['non_interested']):
        from app.campaigns import service as campaigns
        kind='no_answer' if row.decision=='machine' or row.parent_terminal in {'no-answer','busy'} else 'other'
        stage=query(db,'SELECT id,name FROM staging.campaign_stages WHERE campaign_id=:campaign AND kind=:kind AND is_active',campaign=row.campaign_id,kind=kind).mappings().first()
        # A newer human appointment or callback always wins over a late call.
        pending=query(db,"SELECT 1 FROM staging.appointments WHERE contact_id=:contact AND status='booked' AND ends_at>clock_timestamp()",contact=row.contact_id).first()
        callbacks=query(db,"SELECT 1 FROM staging.callbacks WHERE contact_id=:contact AND status='scheduled' AND id IS DISTINCT FROM CAST(:callback AS uuid)",contact=row.contact_id,callback=info.get('callback_id')).first()
        if stage and not pending and not callbacks:
            query(db,'UPDATE staging.campaign_contacts SET stage_id=:stage,queue_position=DEFAULT,version=version+1,updated_at=clock_timestamp() WHERE campaign_id=:campaign AND contact_id=:contact',stage=stage['id'],campaign=row.campaign_id,contact=row.contact_id)
            campaigns.event(db,actor,row.campaign_id,'pool.finished',dict(attempt_id=str(row.id),outcome=row.parent_terminal,
                filtered=row.decision=='machine',stage_id=str(stage['id'])),row.contact_id)
    if row.call_sid and info.get('callback_id'):
        from app.callbacks import service as callbacks
        cb=query(db,'SELECT * FROM staging.callbacks WHERE id=CAST(:id AS uuid) FOR UPDATE',id=info['callback_id']).mappings().first()
        if cb and cb['status']=='scheduled' and cb['version']==info['callback_version'] and str(cb['owner_id'])==info['planned_by']:
            query(db,"UPDATE staging.callbacks SET status='completed',version=version+1,updated_at=clock_timestamp() WHERE id=:id",id=cb['id'])
            callbacks.record(db,actor,cb['id'],'callback.called',dict(attempt_id=str(row.id),outcome=row.parent_terminal,
                before=callbacks.snapshot(cb),after={**callbacks.snapshot(cb),'status':'completed'}))
    update_context(db,row.id,dict(settled=True))
