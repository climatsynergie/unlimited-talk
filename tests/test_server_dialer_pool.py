"""Offline regressions for the new, deliberately unconnected server pool."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest
from uuid import uuid4

from app.telephony.pool import core as p

NOW = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)
ACCOUNT = 'AC' + 'a' * 32
CALL = 'CA' + 'b' * 32
CHILD = 'CA' + 'c' * 32


def attempt(**values):
    defaults = dict(id=uuid4(), account_sid=ACCOUNT, campaign_id=uuid4(), contact_id=uuid4(),
                    destination='+14165550100', caller_number='+14165550101', created_at=NOW)
    return p.Attempt(**(defaults | values))


def answered(**values):
    row = p.dispatch(attempt(**values)).attempt
    return p.parent_status(row, account_sid=ACCOUNT, call_sid=CALL, status='in-progress', sequence=1, now=NOW).attempt


def agent(campaign, **values):
    defaults = dict(id=uuid4(), registration_id=uuid4(), campaign_ids=frozenset({campaign}),
                    lease_until=NOW + timedelta(seconds=30), idle_since=NOW - timedelta(seconds=60))
    return p.Agent(**(defaults | values))


def offered():
    row = p.classify(answered(), verdict='HUMAN', reason='HUMAN', stop_confirmed=True, now=NOW, policy=p.Policy()).attempt
    selected = agent(row.campaign_id)
    return p.assign(row, selected, uuid4(), NOW).attempt, selected


class ConfigurationTests(unittest.TestCase):
    def test_defaults_preserve_thirty_minutes_and_ten_seconds(self):
        self.assertEqual(p.Policy().max_call_seconds, 1800)
        self.assertEqual(p.Policy().after_call_seconds, 10)

    def test_unbounded_or_loosely_typed_policy_is_rejected(self):
        for field, value in [('max_calls', 21), ('max_calls', True), ('calls_per_second', 6),
                             ('calls_per_second', 1.0), ('after_call_seconds', 0), ('screen_deadline_ms', 2500)]:
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                p.Policy(**{field: value})

    def test_naive_or_non_utc_clocks_are_rejected(self):
        for stamp in (NOW.replace(tzinfo=None), NOW.astimezone(timezone(timedelta(hours=1)))):
            with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                attempt(created_at=stamp)

    def test_provider_and_phone_identity_are_validated(self):
        for values in ({'account_sid': 'bad'}, {'destination': '5145550100'},
                       {'destination': '+14165550101'}, {'state': 'planned'},
                       {'actor_id': uuid4()}, {'state': p.State.CONNECTED}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                attempt(**values)

    def test_call_timestamps_cannot_run_backwards(self):
        with self.assertRaises(ValueError):
            answered(created_at=NOW + timedelta(seconds=1))


class DispatchTests(unittest.TestCase):
    def test_dispatch_emits_one_originate_effect(self):
        row = attempt()
        sent = p.dispatch(row)
        self.assertEqual((sent.action, sent.attempt.state, sent.attempt.revision),
                         (p.Action.ORIGINATE, p.State.DISPATCHING, 1))
        self.assertIsNone(sent.attempt.actor_id)
        self.assertEqual(p.dispatch(sent.attempt).action, p.Action.RECONCILE)

    def test_ambiguous_post_never_retries_origination(self):
        row = p.dispatch_uncertain(p.dispatch(attempt()).attempt).attempt
        self.assertEqual(row.state, p.State.UNCERTAIN)
        self.assertTrue(row.active)
        self.assertEqual(p.dispatch(row).action, p.Action.RECONCILE)

    def test_cancel_only_releases_a_demonstrably_unlaunched_plan(self):
        row = attempt()
        self.assertFalse(p.cancel_unlaunched(row, NOW).attempt.active)
        dispatching = p.dispatch(row).attempt
        uncertain = p.cancel_unlaunched(dispatching, NOW)
        self.assertEqual(uncertain.action, p.Action.RECONCILE)
        self.assertTrue(uncertain.attempt.active)

    def test_verified_callback_recovers_an_ambiguous_create(self):
        row = p.dispatch_uncertain(p.dispatch(attempt()).attempt).attempt
        result = p.parent_status(row, account_sid=ACCOUNT, call_sid=CALL, status='ringing', sequence=0, now=NOW)
        self.assertEqual(result.attempt.state, p.State.RINGING)
        self.assertEqual(result.attempt.call_sid, CALL)

    def test_provider_callback_before_committed_dispatch_is_rejected(self):
        with self.assertRaises(p.InvalidTransition):
            p.parent_status(attempt(), account_sid=ACCOUNT, call_sid=CALL, status='ringing', sequence=0, now=NOW)

    def test_wrong_account_or_leg_cannot_bind_a_call(self):
        row = answered()
        for account, call in [('AC' + 'd' * 32, CALL), (ACCOUNT, 'CA' + 'd' * 32)]:
            with self.subTest(account=account, call=call), self.assertRaises(p.InvalidTransition):
                p.parent_status(row, account_sid=account, call_sid=call, status='completed', sequence=2, now=NOW)

    def test_duplicate_and_reordered_answer_callbacks_do_not_restart_analysis(self):
        row = answered()
        for status, sequence in [('in-progress', 1), ('ringing', 0), ('in-progress', 2), ('ringing', 3)]:
            effect = p.parent_status(row, account_sid=ACCOUNT, call_sid=CALL, status=status, sequence=sequence, now=NOW)
            self.assertEqual(effect.action, p.Action.NONE)
            self.assertEqual(effect.attempt.state, p.State.SCREENING)
            row = effect.attempt

    def test_no_answer_and_bad_number_are_attempt_outcomes_not_agent_pauses(self):
        for status in ('no-answer', 'busy', 'failed', 'canceled'):
            with self.subTest(status=status):
                row = p.dispatch(attempt()).attempt
                result = p.parent_status(row, account_sid=ACCOUNT, call_sid=CALL, status=status, sequence=1, now=NOW)
                self.assertFalse(result.attempt.active)
                self.assertEqual(result.action, p.Action.NONE)
                self.assertIsNone(result.attempt.actor_id)

    def test_terminal_call_never_resurrects(self):
        row = p.parent_status(answered(), account_sid=ACCOUNT, call_sid=CALL, status='completed', sequence=2, now=NOW).attempt
        late = p.parent_status(row, account_sid=ACCOUNT, call_sid=CALL, status='ringing', sequence=3, now=NOW)
        self.assertEqual(late.attempt, row)


class ScreeningTests(unittest.TestCase):
    def test_only_explicit_timely_machine_with_cleanup_requests_hangup(self):
        for reason in p.MACHINE_REASONS:
            with self.subTest(reason=reason):
                result = p.classify(answered(), verdict='MACHINE', reason=reason, stop_confirmed=True,
                                    now=NOW + timedelta(seconds=1), policy=p.Policy())
                self.assertEqual(result.action, p.Action.END_CALL)
                self.assertEqual(result.attempt.decision, 'machine')
                self.assertTrue(result.attempt.active, 'Hangup request is not terminal proof')

    def test_initial_silence_and_other_uncertain_reasons_are_not_voicemail_proof(self):
        for verdict, reason in [('MACHINE', 'INITIALSILENCE'), ('MACHINE', 'MAXWORD'),
                                ('MACHINE', 'CALLGUARD'), ('FAILED', 'FAILED'),
                                ('HUMAN', 'MACHINE'), ('unknown', 'MACHINE')]:
            with self.subTest(verdict=verdict, reason=reason):
                result = p.classify(answered(), verdict=verdict, reason=reason, stop_confirmed=True,
                                    now=NOW, policy=p.Policy())
                self.assertEqual(result.action, p.Action.ASSIGN)
                self.assertEqual(result.attempt.decision, 'pass')

    def test_unconfirmed_stream_cleanup_cannot_authorize_machine_hangup(self):
        result = p.classify(answered(), verdict='MACHINE', reason='MACHINE', stop_confirmed=False,
                            now=NOW, policy=p.Policy())
        self.assertEqual(result.action, p.Action.ASSIGN)
        self.assertFalse(result.attempt.cleanup_confirmed)

    def test_late_machine_cannot_revoke_a_human_handoff(self):
        row = answered()
        passed = p.screen_timeout(row, NOW + timedelta(milliseconds=1500), p.Policy())
        late = p.classify(passed.attempt, verdict='MACHINE', reason='MACHINE', stop_confirmed=True,
                         now=NOW + timedelta(seconds=2), policy=p.Policy())
        self.assertEqual(late.action, p.Action.NONE)
        self.assertEqual(late.attempt.decision, 'pass')

    def test_first_result_after_deadline_is_also_passed(self):
        result = p.classify(answered(), verdict='MACHINE', reason='MACHINE', stop_confirmed=True,
                            now=NOW + timedelta(seconds=2), policy=p.Policy())
        self.assertEqual(result.action, p.Action.ASSIGN)

    def test_deadline_does_not_fire_early(self):
        self.assertEqual(p.screen_timeout(answered(), NOW + timedelta(milliseconds=1499), p.Policy()).action, p.Action.NONE)


class AgentTests(unittest.TestCase):
    def test_first_available_means_longest_idle_with_valid_campaign_membership(self):
        campaign = uuid4()
        longest = agent(campaign, idle_since=NOW - timedelta(minutes=10))
        other = agent(campaign)
        self.assertEqual(p.select_agent([other, longest], campaign, NOW), longest)

    def test_stale_not_ready_busy_booking_and_aftercall_agents_are_excluded(self):
        campaign = uuid4()
        for values in ({'ready': False}, {'media_ready': False}, {'session_valid': False}, {'busy': True},
                       {'booking': True}, {'lease_until': NOW}, {'after_call_until': NOW + timedelta(seconds=10)},
                       {'campaign_ids': frozenset({uuid4()})}):
            with self.subTest(values=values):
                self.assertIsNone(p.select_agent([agent(campaign, **values)], campaign, NOW))

    def test_aftercall_expires_exactly_at_the_boundary(self):
        campaign = uuid4()
        available = agent(campaign, after_call_until=NOW)
        self.assertEqual(p.select_agent([available], campaign, NOW), available)

    def test_callback_stays_with_its_owner(self):
        campaign = uuid4()
        owner, other = agent(campaign), agent(campaign)
        self.assertEqual(p.select_agent([other, owner], campaign, NOW, callback_owner=owner.id), owner)
        self.assertIsNone(p.select_agent([other], campaign, NOW, callback_owner=owner.id))

    def test_assignment_requires_classification_and_eligible_agent(self):
        row = answered()
        with self.assertRaises(p.InvalidTransition):
            p.assign(row, agent(row.campaign_id), uuid4(), NOW)

    def test_assignment_retry_does_not_emit_another_dial(self):
        row, selected = offered()
        self.assertEqual(p.assign(row, selected, row.assignment_id, NOW).action, p.Action.NONE)
        with self.assertRaises(p.InvalidTransition):
            p.assign(row, replace(selected, registration_id=uuid4()), row.assignment_id, NOW)

    def test_wrong_agent_leg_cannot_connect(self):
        row, _ = offered()
        with self.assertRaises(p.InvalidTransition):
            p.agent_connected(row, assignment_id=row.assignment_id, registration_id=uuid4(), child_call_sid=CHILD, now=NOW)

    def test_bridge_records_latency_and_does_not_restart_after_replay(self):
        row, _ = offered()
        effect = p.agent_connected(row, assignment_id=row.assignment_id, registration_id=row.registration_id,
                                   child_call_sid=CHILD, now=NOW + timedelta(milliseconds=1750))
        self.assertEqual(p.answer_to_agent_ms(effect.attempt), 1750)
        self.assertEqual(p.agent_connected(effect.attempt, assignment_id=row.assignment_id,
                         registration_id=row.registration_id, child_call_sid=CHILD, now=NOW + timedelta(seconds=2)).action, p.Action.NONE)

    def test_parent_terminal_while_agent_sid_unknown_still_keeps_agent_occupied(self):
        row, _ = offered()
        effect = p.parent_status(row, account_sid=ACCOUNT, call_sid=CALL, status='completed', sequence=2, now=NOW)
        self.assertEqual(effect.attempt.state, p.State.ENDING)
        self.assertTrue(effect.attempt.active)
        done = p.child_ended(effect.attempt, assignment_id=row.assignment_id, child_call_sid=CHILD, status='canceled', now=NOW)
        self.assertFalse(done.attempt.active)

    def test_child_terminal_alone_does_not_release_actor_before_parent(self):
        row, _ = offered()
        effect = p.child_ended(row, assignment_id=row.assignment_id, child_call_sid=CHILD, status='no-answer', now=NOW)
        self.assertTrue(effect.attempt.active)
        self.assertEqual(effect.action, p.Action.END_CALL)
        done = p.parent_status(effect.attempt, account_sid=ACCOUNT, call_sid=CALL, status='completed', sequence=2, now=NOW)
        self.assertFalse(done.attempt.active)


class CapacityTests(unittest.TestCase):
    def slots(self, agents, rows=(), **values):
        return p.capacity(p.Policy(), agents, rows, account_sid=ACCOUNT, campaign_id=self.campaign, now=NOW, **values)

    def setUp(self):
        self.campaign = uuid4()
        self.agents = [agent(self.campaign) for _ in range(20)]

    def test_no_agents_means_no_calls(self):
        self.assertEqual(self.slots([]), 0)

    def test_three_agents_means_at_most_three_calls(self):
        self.assertEqual(self.slots(self.agents[:3]), 3)

    def test_global_provider_rate_is_a_separate_cap(self):
        self.assertEqual(self.slots(self.agents), 5)
        self.assertEqual(self.slots(self.agents, recent_dispatches=4), 1)
        self.assertEqual(self.slots(self.agents, recent_dispatches=5), 0)

    def test_all_pre_answer_and_uncertain_attempts_consume_credits(self):
        rows = [attempt(campaign_id=self.campaign, state=state) for state in
                (p.State.PLANNED, p.State.DISPATCHING, p.State.UNCERTAIN)]
        self.assertEqual(self.slots(self.agents[:3], rows), 0)

    def test_manual_and_inbound_calls_share_the_account_limit(self):
        self.assertEqual(self.slots(self.agents, legacy_active=15, inbound_active=4), 1)
        self.assertEqual(self.slots(self.agents, legacy_active=15, inbound_active=5), 0)

    def test_overlapping_campaigns_cannot_reuse_pre_answer_capacity(self):
        other_campaign = attempt(campaign_id=uuid4())
        self.assertEqual(self.slots(self.agents[:1], [other_campaign]), 0)

    def test_assigned_agent_is_not_counted_from_a_stale_heartbeat(self):
        row, selected = offered()
        self.campaign = row.campaign_id
        self.assertEqual(self.slots([selected], [row]), 0)

    def test_finished_and_other_account_calls_do_not_consume_this_budget(self):
        row = attempt(state=p.State.FINISHED, finished_at=NOW)
        other = attempt(account_sid='AC' + 'd' * 32)
        self.assertEqual(self.slots(self.agents[:3], [row, other]), 3)

    def test_duplicate_agent_snapshots_fail_closed(self):
        with self.assertRaises(ValueError):
            self.slots([self.agents[0], self.agents[0]])


if __name__ == '__main__':
    unittest.main()
