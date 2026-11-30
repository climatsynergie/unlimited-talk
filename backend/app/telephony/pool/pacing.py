"""Bounded, campaign-wide power pacing; never predicts a busy agent's release.

Two-line mode is the explicit operational default, including for a solo agent.
The previous adaptive policy remains available to internal callers. Neither
policy promises that people cannot answer together. Live capacity is mandatory.
"""
from dataclasses import dataclass
from datetime import timedelta
from math import comb, sqrt
from app.identity.service import query
from app.identity.security import IDLE_SECONDS


@dataclass(frozen=True)
class Decision:
    target: int
    reason: str
    samples: int = 0
    human_probability_upper: float = 1.0
    quality_warning: bool = False


def overflow_probability(trials, probability, available):
    """Probability of more answers than available slots, for bounded inputs."""
    if not 0 <= trials <= 40 or not 0 <= available <= 20 or not 0 <= probability <= 1:
        raise ValueError('Invalid pacing probability inputs')
    return sum(comb(trials,k)*probability**k*(1-probability)**(trials-k)
               for k in range(available+1,trials+1))


def decide(*,ready,participants,pending,certain_answers=0,samples=0,humans=0,
           verified_handoffs=0,quality_backoff=False,callback_pending=False,account_slots=20,mode='two_lines',
           confirmed_humans=None):
    """Target TOTAL unassigned calls, including every uncertain/ending attempt.

    Two-line mode needs no warm-up/team-size gate. Certain answers consume one
    real agent slot, so only still-free slots gain a second speculative call.
    The optional adaptive policy starts with ten participating agents, three FREE agents,
    fifty settled observations, five <=2s handoffs and no recent quality fault. Wilson's upper
    95% bound avoids treating a small/zero observed human rate as certainty.
    Additional calls are capped at 2x free agents and a 0.5% answer-overflow
    heuristic. Existing calls are never presumed ended by this calculation.
    """
    for value in (ready,participants,pending,certain_answers,samples,humans,verified_handoffs,account_slots):
        if type(value) is not int or value<0:raise ValueError('Invalid pacing count')
    if ready>20 or certain_answers>pending or humans>samples or verified_handoffs>humans:
        raise ValueError('Invalid pacing snapshot')
    if mode not in {'two_lines','adaptive'}:raise ValueError('Invalid pacing mode')
    if confirmed_humans is not None and (type(confirmed_humans) is not int or not 0<=confirmed_humans<=certain_answers):
        raise ValueError('Invalid confirmed human count')
    base=min(ready,account_slots)
    if mode=='two_lines':
        known=certain_answers if confirmed_humans is None else confirmed_humans
        target=min(ready+max(0,ready-known),account_slots,20)
        reason=('no_ready_agents' if not ready else 'callback_priority' if callback_pending else
                'answers_waiting' if known>=ready else
                'account_capacity' if target<2*ready-known else 'two_lines')
        if callback_pending:target=base
        return Decision(target,reason,samples,quality_warning=bool(quality_backoff))
    reason=('no_ready_agents' if not ready else 'account_capacity' if account_slots<ready else
            'quality_backoff' if quality_backoff else
            'callback_priority' if callback_pending else 'small_team' if participants<10 or ready<3 else
            'learning' if samples<50 else 'handoff_validation' if verified_handoffs<5 else None)
    if reason:return Decision(base,reason,samples)
    z=1.96;n=samples;p=humans/n
    upper=min(1.0,(p+z*z/(2*n)+z*sqrt(p*(1-p)/n+z*z/(4*n*n)))/(1+z*z/n))
    if certain_answers>=ready:return Decision(base,'answers_waiting',samples,upper)
    target=base
    ceiling=min(2*ready,account_slots,20)
    for count in range(base+1,ceiling+1):
        if overflow_probability(count-certain_answers,upper,ready-certain_answers)>.005:break
        target=count
    return Decision(target,'adaptive' if target>ready else 'answer_rate',samples,upper)


def installed(db):
    return bool(query(db,"SELECT to_regclass('staging.pool_pacing') IS NOT NULL").scalar_one())


def observations(db,account,campaign,stamp):
    # The campaign/time index bounds this read even with years of call history.
    rows=query(db,"""SELECT snapshot,context FROM staging.pool_attempts
        WHERE account_sid=:account AND campaign_id=:campaign AND created_at>=:since
        ORDER BY created_at DESC,id DESC LIMIT 200""",
        account=account,campaign=campaign,since=stamp-timedelta(hours=1)).mappings().all()
    from app.telephony.pool import ledger
    samples=humans=verified=0
    for value in rows:
        row=ledger.decode(value['snapshot'])
        if row.active or not row.call_sid or row.finished_at<stamp-timedelta(minutes=30):continue
        samples+=1
        human=row.answered_at is not None and row.decision!='machine'
        humans+=human
        slow=human and (row.connected_at is None or (row.connected_at-row.answered_at).total_seconds()>2)
        verified+=bool(human and not slow)
    # A quality fault must not disappear just because 200 newer attempts were
    # made. A separate partial time index covers the full ten-minute window.
    backoff=bool(query(db,"""SELECT 1 FROM staging.pool_attempts
        WHERE account_sid=:account AND campaign_id=:campaign AND state='finished'
        AND finished_at>=:since AND snapshot->>'answered_at' IS NOT NULL
        AND snapshot->>'decision' IS DISTINCT FROM 'machine'
        AND (snapshot->>'connected_at' IS NULL OR
            (snapshot->>'connected_at')::timestamptz>(snapshot->>'answered_at')::timestamptz+interval '2 seconds')
        LIMIT 1""",account=account,campaign=campaign,since=stamp-timedelta(minutes=10)).first())
    return dict(samples=samples,humans=humans,verified_handoffs=verified,quality_backoff=backoff)


def participants(db,campaign):
    from app.telephony.pool import config
    # Busy agents count as team members, never as free capacity. Paused, stale,
    # unassigned and unallowlisted registrations do not inflate the group.
    return query(db,"""SELECT count(*) FROM staging.pool_agents p
        JOIN staging.identity_users u ON u.id=p.actor_id AND u.is_active
        JOIN staging.inbound_registrations r ON r.id=p.registration_id AND r.actor_id=u.id
            AND r.session_hash=p.session_hash
        JOIN staging.identity_sessions s ON s.token_hash=p.session_hash AND s.user_id=u.id
        WHERE p.campaign_id=:campaign AND p.mode='ready' AND r.closed_at IS NULL
        AND r.available AND r.media_ready AND r.lease_until>clock_timestamp()
        AND s.mfa_verified AND s.expires_at>clock_timestamp()
        AND s.last_seen_at>clock_timestamp()-make_interval(secs=>:idle)
        AND (:all_agents OR u.id=ANY(CAST(:agents AS uuid[])))
        AND (u.role='admin' OR EXISTS(SELECT 1 FROM staging.campaign_agents a
            WHERE a.campaign_id=p.campaign_id AND a.user_id=u.id AND a.is_active))""",
        campaign=campaign,idle=IDLE_SECONDS,
        all_agents=config.agent_ids() is None,agents=list(config.agent_ids() or [])).scalar_one()


def budget(db,profile,campaign,free,attempts,*,stamp=None):
    from app.telephony.pool import runtime
    # A team can outgrow the account's twenty simultaneous lines. Keep every
    # actor eligible for assignment, but bound the pacing model's free slots.
    ready=min(20,sum(a['campaign_id']==campaign for a in free))
    pending=[r for r in attempts if r.active and r.actor_id is None and r.campaign_id==campaign]
    certain=sum(r.answered_at is not None and r.decision!='machine' for r in pending)
    occupied=query(db,"""SELECT count(*) FROM staging.voice_intents WHERE account_sid=:account
        AND state IN ('reserved','authorized','ringing','answered')
        AND (state<>'reserved' OR expires_at>clock_timestamp())""",account=profile.account_sid).scalar_one()
    inbound=query(db,"""SELECT count(*) FROM staging.inbound_offers o JOIN staging.inbound_calls c ON c.id=o.call_id
        WHERE c.account_sid=:account AND o.state<>'finished'""",account=profile.account_sid).scalar_one()
    other=sum(r.active and r.actor_id is None and r.campaign_id!=campaign for r in attempts)
    account_slots=max(0,min(20,profile.max_concurrent_calls-occupied-inbound-other))
    if not installed(db):return Decision(min(ready,account_slots),'upgrade_required')
    if not ready:return Decision(0,'no_ready_agents')
    stamp=stamp or runtime.now(db)
    stats=observations(db,profile.account_sid,campaign,stamp)
    if any(r.answered_at is not None and r.decision!='machine' and r.connected_at is None
           and r.answered_at<stamp-timedelta(seconds=2) for r in attempts if r.active and r.campaign_id==campaign):
        stats['quality_backoff']=True
    callback=bool(query(db,"""SELECT 1 FROM staging.pool_attempts WHERE account_sid=:account
        AND campaign_id=:campaign AND actor_id IS NULL AND state<>'finished'
        AND context->>'callback_id' IS NOT NULL LIMIT 1""",account=profile.account_sid,campaign=campaign).first())
    return decide(ready=ready,participants=participants(db,campaign),pending=len(pending),
                  certain_answers=certain,confirmed_humans=sum(r.decision=='pass' for r in pending),
                  callback_pending=callback,account_slots=account_slots,**stats)


def publish(db,profile,campaign,free,attempts,decision,*,search=None):
    if not installed(db):return
    import json,os
    rows=[r for r in attempts if r.active and r.campaign_id==campaign]
    snapshot=dict(ready_agents=sum(a['campaign_id']==campaign for a in free),
        pending_calls=sum(r.actor_id is None for r in rows),
        ringing_calls=sum(r.state.value in {'planned','dispatching','uncertain','ringing'} for r in rows),
        screening_calls=sum(r.state.value=='screening' for r in rows),
        connecting_calls=sum(r.state.value=='offered' for r in rows),
        conversations=sum(r.state.value=='connected' for r in rows),
        target_calls=decision.target,reason=decision.reason,samples=decision.samples,
        quality_warning=decision.quality_warning,
        revision=os.environ.get('APP_REVISION','development'))
    if search is not None:snapshot['search']=search
    query(db,"""INSERT INTO staging.pool_pacing(account_sid,campaign_id,snapshot)
        VALUES (:account,:campaign,CAST(:snapshot AS jsonb)) ON CONFLICT(account_sid,campaign_id)
        DO UPDATE SET snapshot=pool_pacing.snapshot||excluded.snapshot,updated_at=clock_timestamp()""",
        account=profile.account_sid,campaign=campaign,snapshot=json.dumps(snapshot))


def refresh(db,profile):
    from app.telephony.pool import config,presence,ledger
    if not installed(db):return
    free=presence.eligible(db)
    rows=[ledger.decode(v) for v in query(db,"SELECT snapshot FROM staging.pool_attempts WHERE account_sid=:account AND state<>'finished'",account=profile.account_sid).scalars()]
    for campaign in config.campaigns():
        decision=budget(db,profile,campaign,free,rows)
        publish(db,profile,campaign,free,rows,decision)


def activity(db,campaign,actor):
    if not installed(db):return None
    import os
    row=query(db,"""SELECT p.snapshot,p.updated_at FROM staging.pool_pacing p
        JOIN staging.voice_campaign_settings s ON s.campaign_id=p.campaign_id
        JOIN staging.voice_numbers n ON n.id=s.default_number_id AND n.account_sid=p.account_sid
        WHERE p.campaign_id=:campaign AND p.updated_at>clock_timestamp()-interval '10 seconds'
        AND (:admin OR EXISTS(SELECT 1 FROM staging.campaign_agents a JOIN staging.campaigns c ON c.id=a.campaign_id
            WHERE a.campaign_id=p.campaign_id AND a.user_id=:actor AND a.is_active AND c.is_active))""",
        campaign=campaign,admin=actor['role']=='admin',actor=actor['id']).mappings().first()
    if not row or row['snapshot'].get('revision')!=os.environ.get('APP_REVISION','development'):return None
    return row['snapshot']|dict(updated_at=row['updated_at'])
