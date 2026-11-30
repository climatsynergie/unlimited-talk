"""Replay measured pilot timing without carrier traffic or production data."""
from datetime import datetime,timedelta,timezone
from unittest import TestCase
from unittest.mock import MagicMock,patch
from uuid import uuid4
from app.telephony.pool import core,runtime

NOW=datetime(2026,11,29,23,38,tzinfo=timezone.utc)

def answered():
    row=core.Attempt(uuid4(),'AC'+'a'*32,uuid4(),uuid4(),'+14165550001','+14165550002',NOW)
    row=core.dispatch(row).attempt
    return core.parent_status(row,account_sid=row.account_sid,call_sid='CA'+'b'*32,
        status='in-progress',sequence=1,now=NOW).attempt

class ScreenTimingTests(TestCase):
    def test_measured_machine_at_3727ms_can_be_filtered(self):
        result=core.classify(answered(),verdict='MACHINE',reason='MACHINE',stop_confirmed=True,
            now=NOW+timedelta(milliseconds=3727),policy=runtime.POLICY)
        self.assertEqual(result.action,core.Action.END_CALL)
        self.assertEqual(result.attempt.decision,'machine')

    def test_one_second_is_not_an_automatic_human_verdict(self):
        result=core.screen_timeout(answered(),NOW+timedelta(milliseconds=1250),runtime.POLICY)
        self.assertEqual(result.action,core.Action.NONE)
        self.assertIsNone(result.attempt.decision)

    def test_confirmed_human_is_assigned_without_waiting_for_timeout(self):
        result=core.classify(answered(),verdict='HUMAN',reason='HUMAN',stop_confirmed=True,
            now=NOW+timedelta(milliseconds=600),policy=runtime.POLICY)
        self.assertEqual(result.action,core.Action.ASSIGN)

    def test_ambiguous_results_and_unconfirmed_cleanup_still_pass(self):
        for status,reason,cleanup in [('MACHINE','MAXWORD',True),('MACHINE','INITIALSILENCE',True),
                                     ('FAILED','AUTH_FAILED',False),('MACHINE','MACHINE',False)]:
            with self.subTest(reason=reason,cleanup=cleanup):
                result=core.classify(answered(),verdict=status,reason=reason,stop_confirmed=cleanup,
                    now=NOW+timedelta(milliseconds=2800),policy=runtime.POLICY)
                self.assertEqual(result.action,core.Action.ASSIGN)

    def test_missing_or_late_result_fails_open_after_four_seconds(self):
        row=answered()
        self.assertEqual(core.screen_timeout(row,NOW+timedelta(milliseconds=4000),runtime.POLICY).action,core.Action.ASSIGN)
        late=core.classify(row,verdict='MACHINE',reason='MACHINE',stop_confirmed=True,
            now=NOW+timedelta(milliseconds=4100),policy=runtime.POLICY)
        self.assertEqual(late.action,core.Action.ASSIGN)

    def test_no_agent_deadline_begins_at_the_durable_pass_decision(self):
        row=core.classify(answered(),verdict='HUMAN',reason='HUMAN',stop_confirmed=True,
            now=NOW+timedelta(milliseconds=3500),policy=runtime.POLICY).attempt
        result=MagicMock()
        result.scalar_one_or_none.return_value=NOW+timedelta(milliseconds=3500)
        with patch.object(runtime,'locked',return_value=row),patch.object(runtime,'query',return_value=result), \
             patch.object(runtime,'now',return_value=NOW+timedelta(milliseconds=3700)), \
             patch.object(runtime,'update_context') as changed,patch.object(runtime,'save',side_effect=lambda db,effect,old:effect.attempt):
            self.assertEqual(runtime.decide(object(),row.id).state,core.State.SCREENING)
            changed.assert_not_called()
        with patch.object(runtime,'locked',return_value=row),patch.object(runtime,'query',return_value=result), \
             patch.object(runtime,'now',return_value=NOW+timedelta(milliseconds=5600)), \
             patch.object(runtime,'update_context') as changed,patch.object(runtime,'save',side_effect=lambda db,effect,old:effect.attempt):
            self.assertEqual(runtime.decide(object(),row.id).state,core.State.ENDING)
            changed.assert_called_once()
