"""Independent policy scenarios: no fake free agents, no unlimited multiplier."""
import unittest
from app.telephony.pool.pacing import decide,overflow_probability

class PacingTests(unittest.TestCase):
    def decision(self,**changes):
        return decide(**(dict(ready=10,participants=12,pending=0,samples=100,humans=5,verified_handoffs=5,mode='adaptive')|changes))

    def test_low_human_rate_permits_two_calls_per_free_agent(self):
        self.assertEqual(self.decision().target,20)

    def test_single_agent_and_small_team_stay_progressive(self):
        self.assertEqual(self.decision(ready=1).target,1)
        self.assertEqual(self.decision(participants=3,ready=3).target,3)

    def test_learning_never_assumes_zero_human_probability(self):
        result=self.decision(samples=0,humans=0,verified_handoffs=0)
        self.assertEqual((result.target,result.reason),(10,'learning'))

    def test_low_samples_do_not_overdial(self):
        self.assertEqual(self.decision(samples=49).target,10)

    def test_high_human_rate_reduces_parallelism(self):
        self.assertEqual(self.decision(humans=100).target,10)

    def test_no_overdial_before_real_fast_handoff_evidence(self):
        self.assertEqual(self.decision(verified_handoffs=0).reason,'handoff_validation')
        self.assertEqual(self.decision(verified_handoffs=4).target,10)

    def test_one_unserved_or_slow_human_disables_overdialling(self):
        self.assertEqual(self.decision(quality_backoff=True).target,10)

    def test_callbacks_do_not_gain_speculative_attempts(self):
        self.assertEqual(self.decision(callback_pending=True).target,10)

    def test_confirmed_answers_consume_certain_slots(self):
        self.assertEqual(self.decision(pending=10,certain_answers=10).target,10)

    def test_paused_agents_never_create_capacity(self):
        self.assertEqual(self.decision(ready=0).target,0)

    def test_account_headroom_caps_calls(self):
        self.assertEqual(self.decision(account_slots=4).target,4)

    def test_probability_tail_known_value(self):
        self.assertAlmostEqual(overflow_probability(2,.5,1),.25)
        self.assertEqual(overflow_probability(2,1,2),0)

    def test_invalid_counts_are_rejected(self):
        for values in (dict(ready=21),dict(humans=101),dict(pending=0,certain_answers=1),dict(ready=True)):
            with self.assertRaises(ValueError):self.decision(**values)

    def test_machine_after_configured_deadline_does_not_hold_a_customer(self):
        from datetime import datetime,timedelta,timezone
        from uuid import uuid4
        from app.telephony.pool import core,runtime
        stamp=datetime.now(timezone.utc)
        row=core.Attempt(uuid4(),'AC'+'a'*32,uuid4(),uuid4(),'+14165550001','+14165550002',stamp,
            state=core.State.SCREENING,call_sid='CA'+'b'*32,answered_at=stamp)
        effect=core.classify(row,verdict='MACHINE',reason='MACHINE',stop_confirmed=True,
            now=stamp+timedelta(milliseconds=runtime.POLICY.screen_deadline_ms+100),policy=runtime.POLICY)
        self.assertEqual(effect.attempt.decision,'pass')
        self.assertEqual(runtime.POLICY.screen_deadline_ms,4000)

    def test_adaptive_targets_respect_risk_and_capacity(self):
        for ready in range(3,21):
            for humans in range(0,101,5):
                value=self.decision(ready=ready,participants=max(ready,10),humans=humans,verified_handoffs=min(humans,5))
                self.assertLessEqual(value.target,min(2*ready,20))
                if value.target>ready:
                    self.assertLessEqual(overflow_probability(value.target,value.human_probability_upper,ready),.005)

class TwoLineTests(unittest.TestCase):
    def decision(self,**changes):
        return decide(**(dict(ready=1,participants=1,pending=0)|changes))

    def test_solo_starts_with_two_without_history(self):
        self.assertEqual(self.decision().target,2)

    def test_two_agents_allow_four_attempts(self):
        self.assertEqual(self.decision(ready=2,participants=2).target,4)

    def test_ten_agents_still_cannot_exceed_account_twenty(self):
        self.assertEqual(self.decision(ready=15,participants=15).target,20)

    def test_known_answer_stops_the_second_speculative_credit(self):
        self.assertEqual(self.decision(pending=1,certain_answers=1).target,1)

    def test_unclassified_answer_does_not_cancel_the_other_line(self):
        self.assertEqual(self.decision(pending=1,certain_answers=1,confirmed_humans=0).target,2)

    def test_confirmed_humans_cannot_exceed_answered_calls(self):
        with self.assertRaises(ValueError):self.decision(confirmed_humans=1)

    def test_group_subtracts_confirmed_answers_before_second_credits(self):
        self.assertEqual(self.decision(ready=3,participants=3,pending=1,certain_answers=1).target,5)

    def test_zero_available_agents_never_originates(self):
        self.assertEqual(self.decision(ready=0).target,0)

    def test_quality_warning_does_not_silently_reimpose_solo_one_line(self):
        value=self.decision(quality_backoff=True)
        self.assertEqual(value.target,2)
        self.assertTrue(value.quality_warning)

    def test_callback_owner_gets_only_the_requested_callback(self):
        self.assertEqual(self.decision(callback_pending=True).target,1)

    def test_other_account_calls_limit_remaining_slots(self):
        self.assertEqual(self.decision(account_slots=1).target,1)

    def test_existing_pending_calls_are_part_of_total_target(self):
        self.assertEqual(self.decision(pending=2).target,2)
