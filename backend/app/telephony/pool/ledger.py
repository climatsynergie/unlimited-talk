"""Transactional PostgreSQL journal/outbox for the isolated pool domain.

Shared runtime adapters include legacy/inbound occupancy in account admission.
The journal itself only reduces durable attempts; runtime has no DDL rights.
"""
from dataclasses import asdict, fields
from datetime import datetime
import json
from uuid import UUID

from app.identity.service import query
from app.telephony.pool.core import Action, Attempt, Effect, State


class Conflict(ValueError):
    pass


# Benign status callbacks can advance a revision while its durable effect is
# still pending. Validate the action's meaning, not merely revision equality.
VALID_COMMAND = """a.state<>'finished' AND CASE c.action
    WHEN 'originate' THEN a.state='dispatching' AND a.call_sid IS NULL
    WHEN 'screen' THEN a.state='screening' AND a.snapshot->>'decision' IS NULL
    WHEN 'assign' THEN a.state='screening' AND a.snapshot->>'decision'='pass' AND a.actor_id IS NULL
    WHEN 'bridge' THEN a.state='offered' AND a.actor_id IS NOT NULL
    WHEN 'end_call' THEN a.state='ending' AND a.call_sid IS NOT NULL
    WHEN 'reconcile' THEN true ELSE false END"""


def encode(row: Attempt):
    return json.dumps(asdict(row), default=lambda value:
                      value.isoformat() if isinstance(value, datetime) else str(value))


def decode(value):
    if not isinstance(value, dict) or set(value) != {field.name for field in fields(Attempt)}:
        raise ValueError('Unexpected pool snapshot shape')
    value = dict(value)
    for key in ('id', 'campaign_id', 'contact_id', 'actor_id', 'registration_id', 'assignment_id'):
        if value[key] is not None:
            value[key] = UUID(value[key])
    for key in ('created_at', 'answered_at', 'connected_at', 'finished_at'):
        if value[key] is not None:
            value[key] = datetime.fromisoformat(value[key])
    value['state'] = State(value['state'])
    return Attempt(**value)


def lock_account(db, account_sid):
    # Same key as the existing inbound/manual admission; no new lock namespace.
    query(db, 'SELECT pg_advisory_xact_lock(hashtextextended(:account,74192010))', account=account_sid)


def read(db, identifier, *, lock=False):
    value = query(db, 'SELECT snapshot FROM staging.pool_attempts WHERE id=:id' +
                  (' FOR UPDATE' if lock else ''), id=identifier).scalar_one_or_none()
    return decode(value) if value is not None else None


def save(db, effect: Effect, *, expected_revision: int | None):
    """Caller owns the transaction. Commit must precede every external effect.

    Optimistic revision plus unique active actor/destination indexes arbitrate
    competing reducers across processes, not just threads in one interpreter.
    """
    row = effect.attempt
    # Authenticate/legacy reserve and incoming routing lock actor before account.
    # FK validation can otherwise acquire actor/contact locks *after* account
    # and deadlock an existing manual caller. Use the same resource order even
    # for a new actorless plan (campaign -> contact -> account -> attempt).
    if row.actor_id is not None:
        if query(db, 'SELECT id FROM staging.identity_users WHERE id=:id FOR UPDATE', id=row.actor_id).first() is None:
            raise Conflict('Unknown assigned actor')
    query(db, 'SELECT id FROM staging.campaigns WHERE id=:id FOR KEY SHARE', id=row.campaign_id)
    query(db, 'SELECT id FROM staging.contacts WHERE id=:id FOR KEY SHARE', id=row.contact_id)
    lock_account(db, row.account_sid)
    old = read(db, row.id, lock=True)
    values = dict(id=row.id, account=row.account_sid, campaign=row.campaign_id,
                  contact=row.contact_id, destination=row.destination, actor=row.actor_id,
                  call=row.call_sid, state=row.state.value, revision=row.revision,
                  snapshot=encode(row), created=row.created_at, finished=row.finished_at)
    if expected_revision is None:
        if old is not None or row.state != State.PLANNED or row.revision != 0 or effect.action != Action.NONE:
            raise Conflict('A new attempt must start as an unlaunched plan')
        query(db, '''INSERT INTO staging.pool_attempts
            (id,account_sid,campaign_id,contact_id,destination,actor_id,call_sid,state,revision,snapshot,created_at,finished_at)
            VALUES (:id,:account,:campaign,:contact,:destination,:actor,:call,:state,:revision,
                CAST(:snapshot AS jsonb),:created,:finished)''', **values)
    else:
        if (old is None or old.revision != expected_revision or row.revision != expected_revision + 1
                or old.account_sid != row.account_sid or old.campaign_id != row.campaign_id
                or old.contact_id != row.contact_id or old.destination != row.destination
                or old.caller_number != row.caller_number or old.created_at != row.created_at
                or not old.active or (old.call_sid is not None and row.call_sid != old.call_sid)
                or (old.actor_id is not None and (row.actor_id, row.registration_id, row.assignment_id) !=
                    (old.actor_id, old.registration_id, old.assignment_id))
                or (old.child_call_sid is not None and row.child_call_sid != old.child_call_sid)
                or (not row.active and old.state != State.PLANNED and row.parent_terminal is None)):
            raise Conflict('Stale or rebound attempt')
        query(db, '''UPDATE staging.pool_attempts SET actor_id=:actor,call_sid=:call,state=:state,
            revision=:revision,snapshot=CAST(:snapshot AS jsonb),finished_at=:finished WHERE id=:id''', **values)
    query(db, '''INSERT INTO staging.pool_events(attempt_id,revision,state,action)
        VALUES (:id,:revision,:state,:action)''', id=row.id, revision=row.revision,
          state=row.state.value, action=effect.action.value)
    if effect.action != Action.NONE:
        query(db, '''INSERT INTO staging.pool_commands(attempt_id,revision,action)
            VALUES (:id,:revision,:action)''', id=row.id, revision=row.revision, action=effect.action.value)
    return row


def take(db, account_sid, *, calls_per_second: int, allow_originate: bool=True):
    """Commit 'taken' BEFORE sending. Taken commands are never reissued here.

    A worker crash between commit and POST can lose a dial attempt; reissuing
    it could duplicate a real call. Reconciliation decides what happened.
    """
    if type(calls_per_second) is not int or not 1 <= calls_per_second <= 5:
        raise ValueError('Invalid originating rate')
    if type(allow_originate) is not bool:raise ValueError('Explicit originating permission required')
    lock_account(db, account_sid)
    query(db, '''UPDATE staging.pool_commands SET state='obsolete',completed_at=clock_timestamp()
        WHERE id IN (SELECT c.id FROM staging.pool_commands c
            JOIN staging.pool_attempts a ON a.id=c.attempt_id
            WHERE a.account_sid=:account AND c.state='pending'
              AND NOT ('''+VALID_COMMAND+''')
            ORDER BY c.id LIMIT 100 FOR UPDATE OF c SKIP LOCKED)''', account=account_sid)
    job = query(db, '''SELECT c.* FROM staging.pool_commands c
        JOIN staging.pool_attempts a ON a.id=c.attempt_id
        WHERE a.account_sid=:account AND c.state='pending' AND (:originate OR c.action<>'originate') AND ('''+VALID_COMMAND+''')
        ORDER BY CASE c.action WHEN 'end_call' THEN 0 WHEN 'reconcile' THEN 1
          WHEN 'bridge' THEN 2 WHEN 'assign' THEN 3 WHEN 'screen' THEN 4 ELSE 5 END,
          c.id LIMIT 1 FOR UPDATE OF c SKIP LOCKED''', account=account_sid,originate=allow_originate).mappings().first()
    if job is None:
        return None
    row = read(db, job['attempt_id'])
    # Older screen/bridge requests must not execute after cancellation/terminal.
    usable = row.active
    if not usable:
        query(db, "UPDATE staging.pool_commands SET state='obsolete',completed_at=clock_timestamp() WHERE id=:id", id=job['id'])
        return None
    if job['action'] == 'originate':
        # Durable across replicas/restarts. Separate from VM Hunter's 5-CPS
        # limiter: this is the PSTN create budget, not the analysis budget.
        recent = query(db, '''SELECT count(*) FROM staging.pool_commands c
            JOIN staging.pool_attempts a ON a.id=c.attempt_id
            WHERE a.account_sid=:account AND c.action='originate'
              AND c.taken_at>clock_timestamp()-interval '1 second' ''', account=account_sid).scalar_one()
        if recent >= calls_per_second:
            return None
    query(db, "UPDATE staging.pool_commands SET state='taken',taken_at=clock_timestamp() WHERE id=:id", id=job['id'])
    return dict(job) | {'state': 'taken'}


def acknowledge(db, command_id: int, *, certain: bool):
    if type(certain) is not bool:
        raise ValueError('Explicit external effect certainty required')
    # Never put a failed/ambiguous create back to pending.
    return query(db, '''UPDATE staging.pool_commands SET state=:state,completed_at=clock_timestamp()
        WHERE id=:id AND state='taken' RETURNING id''', id=command_id,
          state='done' if certain else 'uncertain').first() is not None
