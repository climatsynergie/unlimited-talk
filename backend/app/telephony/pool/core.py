"""Pure policy/state machine for a progressive, shared outbound pool.

No credentials, network, database side effects, clock reads or timer-based call
release. Effects are commands to be committed before an adapter executes them.
Provider observations must be authenticated and account/leg-bound by the adapter.
"""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from enum import StrEnum
import re
from uuid import UUID


class InvalidTransition(ValueError):
    pass


class State(StrEnum):
    PLANNED = 'planned'
    DISPATCHING = 'dispatching'
    UNCERTAIN = 'uncertain'
    RINGING = 'ringing'
    SCREENING = 'screening'
    OFFERED = 'offered'
    CONNECTED = 'connected'
    ENDING = 'ending'
    FINISHED = 'finished'


class Action(StrEnum):
    NONE = 'none'
    ORIGINATE = 'originate'
    SCREEN = 'screen'
    ASSIGN = 'assign'
    BRIDGE = 'bridge'
    END_CALL = 'end_call'
    RECONCILE = 'reconcile'


TERMINAL = frozenset({'completed', 'busy', 'no-answer', 'failed', 'canceled'})
MACHINE_REASONS = frozenset({'MACHINE', 'MACHINE_BEEP'})


def utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError('An aware UTC timestamp is required')
    return value


def integer(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError('Invalid bounded integer')
    return value


@dataclass(frozen=True)
class Policy:
    # Progressive admission; no predictive multiplier or speculative over-dialing.
    max_calls: int = 20
    calls_per_second: int = 5
    after_call_seconds: int = 10
    max_call_seconds: int = 1800
    screen_deadline_ms: int = 1500

    def __post_init__(self):
        integer(self.max_calls, 1, 20)
        integer(self.calls_per_second, 1, 5)
        integer(self.after_call_seconds, 10, 120)
        integer(self.max_call_seconds, 60, 1800)
        # Answer-to-agent timing still needs real carrier/browser acceptance.
        integer(self.screen_deadline_ms, 100, 3500)


@dataclass(frozen=True, repr=False)
class Attempt:
    id: UUID
    account_sid: str
    campaign_id: UUID
    contact_id: UUID
    destination: str
    caller_number: str
    created_at: datetime
    state: State = State.PLANNED
    revision: int = 0
    call_sid: str | None = None
    answered_at: datetime | None = None
    decision: str | None = None
    cleanup_confirmed: bool = False
    actor_id: UUID | None = None
    registration_id: UUID | None = None
    assignment_id: UUID | None = None
    child_call_sid: str | None = None
    connected_at: datetime | None = None
    parent_terminal: str | None = None
    child_terminal: str | None = None
    finished_at: datetime | None = None
    last_sequence: int = -1

    def __post_init__(self):
        if not all(isinstance(value, UUID) for value in (self.id, self.campaign_id, self.contact_id)):
            raise ValueError('UUID identity required')
        if not re.fullmatch(r'AC[0-9a-fA-F]{32}', self.account_sid):
            raise ValueError('Invalid provider account')
        if not isinstance(self.state, State):
            raise ValueError('Invalid state')
        for number in (self.destination, self.caller_number):
            if not re.fullmatch(r'\+[1-9][0-9]{8,14}', number):
                raise ValueError('E.164 number required')
        if self.destination == self.caller_number:
            raise ValueError('Caller and destination must differ')
        for field in ('created_at', 'answered_at', 'connected_at', 'finished_at'):
            if getattr(self, field) is not None:
                utc(getattr(self, field))
        integer(self.revision, 0, 2**63 - 1)
        integer(self.last_sequence, -1, 1000000)
        for value in (self.call_sid, self.child_call_sid):
            if value is not None and not re.fullmatch(r'CA[0-9a-fA-F]{32}', value):
                raise ValueError('Invalid provider leg')
        if self.child_call_sid is not None and self.child_call_sid == self.call_sid:
            raise ValueError('Distinct provider legs required')
        for value in (self.actor_id, self.registration_id, self.assignment_id):
            if value is not None and not isinstance(value, UUID):
                raise ValueError('UUID assignment required')
        if len({value is None for value in (self.actor_id, self.registration_id, self.assignment_id)}) != 1:
            raise ValueError('Assignment must be complete')
        if (self.state == State.FINISHED) != (self.finished_at is not None):
            raise ValueError('Finished state requires terminal evidence')
        if self.state not in {State.PLANNED, State.DISPATCHING, State.UNCERTAIN, State.FINISHED} and not self.call_sid:
            raise ValueError('Bound provider call required')
        if self.state in {State.SCREENING, State.OFFERED, State.CONNECTED} and self.answered_at is None:
            raise ValueError('Answer evidence required')
        if self.state in {State.OFFERED, State.CONNECTED} and self.actor_id is None:
            raise ValueError('Agent assignment required')
        if self.state == State.CONNECTED and (self.child_call_sid is None or self.connected_at is None):
            raise ValueError('Bridge evidence required')
        if self.connected_at is not None and (self.answered_at is None or self.actor_id is None):
            raise ValueError('Invalid connected call')
        if self.decision not in {None, 'pass', 'machine'} or type(self.cleanup_confirmed) is not bool:
            raise ValueError('Invalid screening decision')
        for value in (self.parent_terminal, self.child_terminal):
            if value is not None and value not in TERMINAL:
                raise ValueError('Invalid terminal outcome')
        if self.answered_at is not None and self.answered_at < self.created_at:
            raise ValueError('Answer predates the attempt')
        if self.connected_at is not None and self.connected_at < self.answered_at:
            raise ValueError('Bridge predates the answer')
        if self.finished_at is not None and self.finished_at < (self.connected_at or self.answered_at or self.created_at):
            raise ValueError('Terminal proof predates the call')

    @property
    def active(self):
        return self.state != State.FINISHED

    @property
    def awaiting_agent(self):
        return self.active and self.actor_id is None


@dataclass(frozen=True)
class Effect:
    attempt: Attempt
    action: Action = Action.NONE


def change(row: Attempt, action=Action.NONE, **values):
    return Effect(replace(row, revision=row.revision + 1, **values), action)


def dispatch(row: Attempt) -> Effect:
    if row.state != State.PLANNED:
        # A lost REST response is not permission to create a second call.
        return Effect(row, Action.RECONCILE if row.active else Action.NONE)
    return change(row, Action.ORIGINATE, state=State.DISPATCHING)


def dispatch_uncertain(row: Attempt) -> Effect:
    if row.state == State.DISPATCHING:
        return change(row, Action.RECONCILE, state=State.UNCERTAIN)
    return Effect(row, Action.RECONCILE if row.active else Action.NONE)


def cancel_unlaunched(row: Attempt, now: datetime) -> Effect:
    utc(now)
    if row.state == State.PLANNED:
        return change(row, state=State.FINISHED, finished_at=now)
    # Dispatching can already have created a live call, even without a CallSid.
    return Effect(row, Action.END_CALL if row.call_sid and row.active else
                  Action.RECONCILE if row.active else Action.NONE)


def parent_status(row: Attempt, *, account_sid: str, call_sid: str,
                  status: str, sequence: int, now: datetime) -> Effect:
    utc(now)
    integer(sequence, 0, 1000000)
    if account_sid != row.account_sid or (row.call_sid and row.call_sid != call_sid):
        raise InvalidTransition('Provider call binding mismatch')
    if not re.fullmatch(r'CA[0-9a-fA-F]{32}', call_sid):
        raise InvalidTransition('Invalid provider call')
    if status not in TERMINAL | {'queued', 'initiated', 'ringing', 'in-progress'}:
        raise InvalidTransition('Unknown provider state')
    if row.state == State.PLANNED:
        raise InvalidTransition('Uncommitted dispatch')
    # A known terminal fact cannot be resurrected by an older callback/retry.
    if not row.active or sequence <= row.last_sequence or row.parent_terminal:
        return Effect(row)
    common = dict(call_sid=call_sid, last_sequence=sequence)
    if status in TERMINAL:
        # Once Dial<Client> is authorised its child can exist before its SID is
        # delivered. Parent completion alone must not release that agent.
        complete = row.assignment_id is None or row.child_terminal is not None
        return change(row, state=State.FINISHED if complete else State.ENDING,
                      parent_terminal=status, finished_at=now if complete else None, **common)
    if row.state==State.ENDING and status=='in-progress':
        # A person can answer while cancellation is travelling to the carrier.
        # Retain that answer for loss accounting, without reopening/assigning it.
        return change(row,answered_at=row.answered_at or now,**common)
    if row.state in {State.OFFERED, State.CONNECTED, State.ENDING}:
        return change(row, **common)
    if status == 'in-progress':
        return change(row, Action.SCREEN if row.answered_at is None else Action.NONE,
                      state=State.SCREENING, answered_at=row.answered_at or now, **common)
    if row.state == State.SCREENING:
        return change(row, **common)
    return change(row, state=State.RINGING, **common)


def classify(row: Attempt, *, verdict: str, reason: str, stop_confirmed: bool,
             now: datetime, policy: Policy) -> Effect:
    utc(now)
    if type(stop_confirmed) is not bool:
        raise ValueError('Explicit stream cleanup evidence required')
    if row.state != State.SCREENING or row.decision is not None:
        return Effect(row)
    if row.answered_at is None:
        raise InvalidTransition('Answer evidence missing')
    timely = timedelta(0) <= now - row.answered_at <= timedelta(milliseconds=policy.screen_deadline_ms)
    # INITIALSILENCE/MAXWORD/CALLGUARD/failed/unrecognised results always pass.
    machine = timely and verdict == 'MACHINE' and reason in MACHINE_REASONS and stop_confirmed
    return change(row, Action.END_CALL if machine else Action.ASSIGN,
                  state=State.ENDING if machine else row.state,
                  decision='machine' if machine else 'pass', cleanup_confirmed=stop_confirmed)


def screen_timeout(row: Attempt, now: datetime, policy: Policy) -> Effect:
    utc(now)
    if row.answered_at is None or now < row.answered_at + timedelta(milliseconds=policy.screen_deadline_ms):
        return Effect(row)
    return classify(row, verdict='FAILED', reason='DEADLINE', stop_confirmed=False, now=now, policy=policy)


@dataclass(frozen=True)
class Agent:
    id: UUID
    registration_id: UUID
    campaign_ids: frozenset[UUID]
    lease_until: datetime
    idle_since: datetime
    ready: bool = True
    media_ready: bool = True
    session_valid: bool = True
    busy: bool = False
    booking: bool = False
    after_call_until: datetime | None = None

    def __post_init__(self):
        if not isinstance(self.id, UUID) or not isinstance(self.registration_id, UUID):
            raise ValueError('UUID agent identity required')
        if not isinstance(self.campaign_ids, frozenset) or not all(isinstance(x, UUID) for x in self.campaign_ids):
            raise ValueError('Explicit campaign membership required')
        for name in ('lease_until', 'idle_since', 'after_call_until'):
            if getattr(self, name) is not None:
                utc(getattr(self, name))
        if any(type(getattr(self, name)) is not bool for name in ('ready', 'media_ready', 'session_valid', 'busy', 'booking')):
            raise ValueError('Explicit agent presence required')

    def eligible(self, campaign_id: UUID, now: datetime):
        utc(now)
        return (self.ready and self.media_ready and self.session_valid and not self.busy and not self.booking
                and self.lease_until > now and campaign_id in self.campaign_ids
                and (self.after_call_until is None or self.after_call_until <= now))


def select_agent(agents, campaign_id: UUID, now: datetime, *, callback_owner: UUID | None = None):
    eligible = [agent for agent in agents if agent.eligible(campaign_id, now)
                and (callback_owner is None or agent.id == callback_owner)]
    return min(eligible, key=lambda agent: (agent.idle_since, agent.id.int), default=None)


def assign(row: Attempt, agent: Agent, assignment_id: UUID, now: datetime,
           *, callback_owner: UUID | None = None) -> Effect:
    utc(now)
    if row.assignment_id == assignment_id:
        if row.actor_id != agent.id or row.registration_id != agent.registration_id:
            raise InvalidTransition('Assignment binding mismatch')
        # A lost TwiML response must not emit another Dial.
        return Effect(row)
    if (row.state != State.SCREENING or row.decision != 'pass' or row.actor_id is not None
            or row.parent_terminal or not agent.eligible(row.campaign_id, now)
            or (callback_owner is not None and agent.id != callback_owner)):
        raise InvalidTransition('No eligible handoff')
    return change(row, Action.BRIDGE, state=State.OFFERED, actor_id=agent.id,
                  registration_id=agent.registration_id, assignment_id=assignment_id)


def agent_connected(row: Attempt, *, assignment_id: UUID, registration_id: UUID,
                    child_call_sid: str, now: datetime) -> Effect:
    utc(now)
    if (row.assignment_id != assignment_id or row.registration_id != registration_id
            or (row.child_call_sid and row.child_call_sid != child_call_sid)):
        raise InvalidTransition('Agent leg binding mismatch')
    if row.state == State.CONNECTED:
        return Effect(row)
    if row.state != State.OFFERED or row.parent_terminal:
        raise InvalidTransition('Handoff unavailable')
    return change(row, state=State.CONNECTED, child_call_sid=child_call_sid, connected_at=now)


def child_ended(row: Attempt, *, assignment_id: UUID, child_call_sid: str,
                status: str, now: datetime) -> Effect:
    utc(now)
    if (row.assignment_id != assignment_id or not row.assignment_id or status not in TERMINAL
            or (row.child_call_sid and row.child_call_sid != child_call_sid)):
        raise InvalidTransition('Agent terminal binding mismatch')
    if not row.active or row.child_terminal:
        return Effect(row)
    return change(row, Action.NONE if row.parent_terminal else Action.END_CALL,
                  state=State.FINISHED if row.parent_terminal else State.ENDING,
                  child_call_sid=child_call_sid, child_terminal=status,
                  finished_at=now if row.parent_terminal else None)


def capacity(policy: Policy, agents, attempts, *, account_sid: str,
             campaign_id: UUID, now: datetime, legacy_active: int = 0,
             inbound_active: int = 0, recent_dispatches: int = 0):
    """Snapshot only: adapter must serialize and recheck under the account lock.

    Each pre-assignment attempt consumes a capacity credit. Uncertain calls
    consume credits indefinitely until reconciled, including after a restart.
    Agents assigned elsewhere are excluded even if a stale heartbeat says ready.
    """
    utc(now)
    for value in (legacy_active, inbound_active, recent_dispatches):
        integer(value, 0, 10**9)
    active = [row for row in attempts if row.active and row.account_sid == account_sid]
    occupied = {row.actor_id for row in active if row.actor_id is not None}
    # One registration per actor. Duplicate snapshots must never create capacity.
    identities = [agent.id for agent in agents]
    if len(set(identities)) != len(identities):
        raise ValueError('Duplicate agent snapshot')
    available = sum(agent.eligible(campaign_id, now) and agent.id not in occupied for agent in agents)
    # Conservative across campaigns: pre-answer calls can share agents. Never
    # count the same free agent twice when a campaign switches or overlaps.
    pending = sum(row.awaiting_agent for row in active)
    return max(0, min(available - pending,
                      policy.max_calls - legacy_active - inbound_active - len(active),
                      policy.calls_per_second - recent_dispatches))


def answer_to_agent_ms(row: Attempt):
    if row.answered_at is None or row.connected_at is None:
        return None
    return (row.connected_at - row.answered_at).total_seconds() * 1000
