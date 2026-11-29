"""A cancellation race must retain answer evidence without reopening a call."""
from datetime import datetime,timedelta,timezone
import unittest
from uuid import uuid4
from app.telephony.pool import core

class CancelAnswerTests(unittest.TestCase):
    def test_late_answer_remains_ending_and_keeps_answer_timestamp(self):
        stamp=datetime.now(timezone.utc)
        row=core.Attempt(uuid4(),'AC'+'a'*32,uuid4(),uuid4(),'+14165550001','+14165550002',stamp)
        row=core.dispatch(row).attempt
        row=core.parent_status(row,account_sid=row.account_sid,call_sid='CA'+'b'*32,
            status='ringing',sequence=1,now=stamp).attempt
        row=core.change(row,core.Action.END_CALL,state=core.State.ENDING).attempt
        answered=core.parent_status(row,account_sid=row.account_sid,call_sid=row.call_sid,
            status='in-progress',sequence=2,now=stamp+timedelta(milliseconds=100))
        self.assertEqual(answered.attempt.state,core.State.ENDING)
        self.assertEqual(answered.attempt.answered_at,stamp+timedelta(milliseconds=100))
        self.assertEqual(answered.action,core.Action.NONE)
        self.assertIsNone(answered.attempt.actor_id)
