"""Authenticated controls, sharing one media registration with incoming calls."""
from datetime import timedelta
from uuid import UUID
from fastapi import HTTPException
from app.identity.service import query,audit
from app.identity.security import IDLE_SECONDS
from app.telephony import incoming_presence,dialer_policy
from app.telephony.pool import config

def memberships(db,actor,profile):
    if not config.enabled() or not config.installed(db) or not config.operational(db):return []
    agents=config.agent_ids()
    if agents is not None and actor['id'] not in agents:return []
    identifiers=config.campaigns()
    if not identifiers:return []
    return query(db,'''SELECT c.id,c.name FROM staging.campaigns c
        JOIN staging.voice_campaign_settings cfg ON cfg.campaign_id=c.id AND cfg.enabled
        WHERE c.is_active AND c.id=ANY(CAST(:ids AS uuid[])) AND
        (:admin OR EXISTS(SELECT 1 FROM staging.campaign_agents ag WHERE ag.campaign_id=c.id AND ag.user_id=:actor AND ag.is_active))
        ORDER BY lower(c.name),c.id''',ids=list(identifiers),actor=actor['id'],admin=actor['role']=='admin').mappings().all()

def may_register(db,actor,profile):
    return bool(memberships(db,actor,profile))

def row(db,actor):
    if not config.installed(db):return None
    return query(db,'SELECT * FROM staging.pool_agents WHERE actor_id=:id',id=actor['id']).mappings().first()

def summary(db,actor):
    value=row(db,actor)
    if value is None or value['session_hash']!=actor['session_hash']:return None
    name=query(db,'SELECT name FROM staging.campaigns WHERE id=:id',id=value['campaign_id']).scalar_one()
    after=query(db,"SELECT max(finished_at)+interval '10 seconds' FROM staging.voice_intents WHERE actor_id=:id",id=actor['id']).scalar_one()
    from app.telephony.pool.pacing import activity
    return dict(mode=value['mode'],campaign_id=value['campaign_id'],campaign_name=name,after_call_until=after,
                activity=activity(db,value['campaign_id'],actor))

def active(db,actor):
    if not config.installed(db):return None
    value=query(db,'''SELECT p.*,c.name AS campaign_name,r.session_hash AS registration_session
        FROM staging.pool_attempts p JOIN staging.campaigns c ON c.id=p.campaign_id
        JOIN staging.pool_agents r ON r.actor_id=p.actor_id WHERE p.actor_id=:actor AND p.state<>'finished'
        ORDER BY p.created_at DESC LIMIT 1''',actor=actor['id']).mappings().first()
    return public_offer(value,actor) if value else None

def public_offer(value,actor):
    snap=value['snapshot']
    return dict(id=value['id'],offer_id=value['id'],call_id=value['id'],registration_id=snap['registration_id'],
        state='connected' if value['state']=='connected' else 'accepted' if value['accepted_at'] else 'offered',
        call_state='connected' if value['state']=='connected' else 'offered',caller_number=value['destination'],
        called_number=snap['caller_number'],queue_name=value['campaign_name'],direction='outbound_pool',
        campaign_id=value['campaign_id'],contact_id=value['contact_id'],
        owned_session=value['context'].get('session_hash')==actor['session_hash'])

def offer(db,actor,identifier):
    value=query(db,'''SELECT p.*,c.name AS campaign_name FROM staging.pool_attempts p
        JOIN staging.campaigns c ON c.id=p.campaign_id WHERE p.id=:id AND p.actor_id=:actor''',id=identifier,actor=actor['id']).mappings().first()
    if not value or value['context'].get('session_hash')!=actor['session_hash']:
        raise HTTPException(404,'Proposition d’appel introuvable.')
    return value

def choose(db,actor,identifier,registration,accept):
    value=offer(db,actor,identifier)
    incoming_presence.own_registration(db,actor,registration)
    if value['snapshot']['registration_id']!=str(registration) or value['state'] not in {'offered','connected'}:
        raise HTTPException(409,'Cet appel n’est plus disponible.')
    if not accept:
        config.pause(db,actor['id'])
        return public_offer(value,actor)
    query(db,'UPDATE staging.pool_attempts SET accepted_at=coalesce(accepted_at,clock_timestamp()) WHERE id=:id',id=identifier)
    return public_offer(offer(db,actor,identifier),actor)

def control(db,actor,profile,registration,campaign,action):
    old=row(db,actor)
    if action=='start':
        if not config.enabled():raise HTTPException(409,'Le composeur partagé n’est pas activé.')
        if campaign not in {c['id'] for c in memberships(db,actor,profile)}:
            raise HTTPException(403,'Cette campagne n’est pas disponible dans le composeur partagé.')
        receiver=incoming_presence.own_registration(db,actor,registration,lock=True)
        now=query(db,'SELECT clock_timestamp()').scalar_one()
        if not receiver['available'] or not receiver['media_ready'] or receiver['lease_until']<=now:
            raise HTTPException(409,'Connectez votre téléphone avant de démarrer.')
        legacy=query(db,'SELECT * FROM staging.voice_dialer_sessions WHERE actor_id=:id FOR UPDATE',id=actor['id']).mappings().first()
        if legacy and legacy['mode'] in {'running','booking'} and legacy['lease_until']>now:
            raise HTTPException(409,'Mettez l’enchaînement actuel en pause avant de choisir le composeur partagé.')
        current=incoming_presence.active_offer(db,actor)
        if current and not (current.get('direction')=='outbound_pool' and current.get('owned_session')
                and current.get('campaign_id')==campaign and current.get('registration_id')==str(registration)):
            raise HTTPException(409,'Terminez votre appel actuel.')
        query(db,'''INSERT INTO staging.pool_agents(actor_id,registration_id,campaign_id,session_hash,mode)
            VALUES (:actor,:registration,:campaign,:session,'ready') ON CONFLICT(actor_id) DO UPDATE
            SET registration_id=excluded.registration_id,campaign_id=excluded.campaign_id,session_hash=excluded.session_hash,
            mode='ready',generation=pool_agents.generation+1,ready_since=clock_timestamp(),updated_at=clock_timestamp()''',
            actor=actor['id'],registration=registration,campaign=campaign,session=actor['session_hash'])
    elif action in {'pause','stop'}:
        if old and old['session_hash']!=actor['session_hash']:raise HTTPException(409,'Le composeur appartient à une autre session.')
        query(db,'''UPDATE staging.pool_agents SET mode=:mode,generation=generation+1,updated_at=clock_timestamp()
            WHERE actor_id=:actor''',actor=actor['id'],mode='paused' if action=='pause' else 'stopped')
    else:raise HTTPException(400,'Action invalide.')
    audit(db,actor['id'],'pool.'+action,campaign or (old['campaign_id'] if old else None))

ELIGIBLE='''SELECT u.id,u.role,r.id AS registration_id,r.session_hash,r.browser_id,pa.campaign_id,pa.generation,
    greatest(pa.ready_since,r.ready_since,coalesce((SELECT max(i.finished_at) FROM staging.voice_intents i WHERE i.actor_id=u.id),pa.ready_since)) AS idle_since
    FROM staging.pool_agents pa JOIN staging.identity_users u ON u.id=pa.actor_id AND u.is_active
    JOIN staging.inbound_registrations r ON r.id=pa.registration_id AND r.actor_id=u.id AND r.session_hash=pa.session_hash
    JOIN staging.identity_sessions se ON se.token_hash=r.session_hash AND se.user_id=u.id
    JOIN staging.campaigns ca ON ca.id=pa.campaign_id AND ca.is_active
    WHERE pa.mode='ready' AND r.closed_at IS NULL AND r.available AND r.media_ready AND r.lease_until>clock_timestamp()
    AND se.mfa_verified AND se.expires_at>clock_timestamp() AND se.last_seen_at>clock_timestamp()-make_interval(secs=>:idle)
    AND (CAST(:campaign AS uuid) IS NULL OR pa.campaign_id=CAST(:campaign AS uuid))
    AND (u.role='admin' OR EXISTS(SELECT 1 FROM staging.campaign_agents ag WHERE ag.user_id=u.id AND ag.campaign_id=ca.id AND ag.is_active))
    AND NOT EXISTS(SELECT 1 FROM staging.voice_intents i WHERE i.actor_id=u.id AND i.state IN ('reserved','authorized','ringing','answered') AND (i.state<>'reserved' OR i.expires_at>clock_timestamp()))
    AND NOT EXISTS(SELECT 1 FROM staging.pool_attempts p WHERE p.actor_id=u.id AND p.state<>'finished')
    AND NOT EXISTS(SELECT 1 FROM staging.inbound_offers o WHERE o.actor_id=u.id AND o.state<>'finished')
    AND NOT EXISTS(SELECT 1 FROM staging.voice_dialer_sessions d WHERE d.actor_id=u.id AND d.mode IN ('running','booking') AND d.lease_until>clock_timestamp())
    AND NOT EXISTS(SELECT 1 FROM staging.voice_intents i WHERE i.actor_id=u.id AND i.finished_at>clock_timestamp()-interval '10 seconds')
    AND NOT EXISTS(SELECT 1 FROM staging.inbound_offers o WHERE o.actor_id=u.id AND o.ended_at>clock_timestamp()-interval '10 seconds')
    AND NOT EXISTS(SELECT 1 FROM staging.voice_completion_jobs j JOIN staging.voice_intents i ON i.id=j.intent_id WHERE i.actor_id=u.id AND j.completed_at IS NULL)
    ORDER BY idle_since,u.id'''

def eligible(db,campaign=None,*,lock=False,planning=False,owner=None,protect_callbacks=False):
    # The legacy dialer already disables JIT for these latency-sensitive OLTP
    # selectors. Avoid seconds of compilation on the managed one-vCPU database;
    # LOCAL confines the setting to this transaction, including queue discovery.
    query(db,'SET LOCAL jit=off')
    order='ORDER BY idle_since,u.id'
    statement=ELIGIBLE.replace(order,
        '''AND ca.id=ANY(CAST(:allowed AS uuid[])) AND (:all_agents OR u.id=ANY(CAST(:agent_ids AS uuid[])))
        AND (CAST(:owner AS uuid) IS NULL OR u.id=CAST(:owner AS uuid))
        AND (NOT :protect_callbacks OR NOT EXISTS(SELECT 1 FROM staging.pool_attempts cb
            WHERE cb.campaign_id=pa.campaign_id AND cb.actor_id IS NULL AND cb.state<>'finished'
            AND cb.context->>'callback_id' IS NOT NULL AND cb.context->>'planned_by'=u.id::text)) '''+
        ('ORDER BY pa.last_planned_at NULLS FIRST,idle_since,u.id' if planning else order))
    return query(db,statement+(' LIMIT 1 FOR UPDATE OF u SKIP LOCKED' if lock else ''),
        campaign=campaign,idle=IDLE_SECONDS,owner=owner,protect_callbacks=protect_callbacks,allowed=list(config.campaigns()),
        all_agents=config.agent_ids() is None,agent_ids=list(config.agent_ids() or [])).mappings().all()
