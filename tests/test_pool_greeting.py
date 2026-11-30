"""Shared-call announcement ordering without provider traffic."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4
from xml.etree import ElementTree as ET

from app.telephony.pool import core, hooks
from app.telephony.vmhunter_screen import GREETING


class AutomaticGreetingTests(TestCase):
    def setUp(self):
        stamp = datetime.now(timezone.utc)
        row = core.Attempt(uuid4(), 'AC'+'a'*32, uuid4(), uuid4(),
                           '+14165550001', '+14165550002', stamp)
        row = core.dispatch(row).attempt
        self.row = core.parent_status(row, account_sid=row.account_sid,
            call_sid='CA'+'b'*32, status='in-progress', sequence=1, now=stamp).attempt
        self.profile = SimpleNamespace(public_origin='https://example.test')
        self.request = MagicMock()
        self.context = {}
        self.bridge = None

    def receive(self, kind='pool-answer'):
        def query(db, sql, **params):
            result = MagicMock()
            result.scalar_one.return_value = self.bridge
            return result
        with patch.object(hooks, 'signed_form', AsyncMock(return_value=(self.profile, {}))), \
             patch.object(hooks.runtime, 'parent', return_value=self.row), \
             patch.object(hooks.runtime, 'decide', return_value=self.row), \
             patch.object(hooks.runtime, 'assign_once', return_value=self.row), \
             patch.object(hooks.runtime, 'locked', return_value=self.row), \
             patch.object(hooks.runtime, 'context', return_value=self.context), \
             patch.object(hooks.runtime, 'now', return_value=self.row.answered_at), \
             patch.object(hooks.runtime, 'update_context', side_effect=lambda db, identifier, values: self.context.update(values)), \
             patch.object(hooks, 'query', side_effect=query), \
             patch.object(hooks, 'webhook_url', side_effect=lambda profile, kind, identifier: f'https://example.test/{kind}/{identifier}'):
            response = asyncio.run(hooks.callback(self.request, kind, self.row.id))
        return ET.fromstring(response.body)

    def test_automatic_answer_opens_with_french_greeting_then_signed_wait(self):
        xml = self.receive()
        self.assertEqual([item.tag for item in xml], ['Say', 'Redirect'])
        self.assertEqual(xml.find('Say').text, GREETING)
        self.assertEqual(xml.find('Say').attrib, {'language': 'fr-CA', 'voice': 'Polly.Chantal'})
        self.assertEqual(xml.find('Redirect').attrib, {'method': 'POST'})
        self.assertIn('/pool-wait/', xml.find('Redirect').text)

    def test_duplicate_answer_and_wait_never_repeat_greeting(self):
        self.assertIsNotNone(self.receive().find('Say'))
        self.assertIsNone(self.receive().find('Say'))
        self.row = replace(self.row, state=core.State.ENDING)
        self.assertIsNone(self.receive('pool-wait').find('Say'))

    def test_wait_alone_never_adds_an_announcement(self):
        self.row = replace(self.row, state=core.State.ENDING)
        self.assertIsNone(self.receive('pool-wait').find('Say'))
        self.assertEqual(self.context, {})

    def test_confirmed_machine_or_ending_call_is_hung_up_without_speech(self):
        self.row = replace(self.row, state=core.State.ENDING, decision='machine')
        xml = self.receive()
        self.assertEqual([item.tag for item in xml], ['Hangup'])
        self.assertEqual(self.context, {})

    def test_finished_call_never_plays_greeting(self):
        self.row = replace(self.row, state=core.State.FINISHED,
                           parent_terminal='completed', finished_at=self.row.answered_at)
        self.assertEqual([item.tag for item in self.receive()], ['Hangup'])
        self.assertEqual(self.context, {})

    def test_emitted_agent_bridge_must_not_be_interrupted_by_speech(self):
        # A retried answer may arrive after Twilio has already fetched Dial.
        self.bridge = self.row.answered_at
        self.assertIsNone(self.receive().find('Say'))
        self.assertEqual(self.context, {})

    def assign(self):
        row = core.classify(self.row, verdict='HUMAN', reason='HUMAN',
            stop_confirmed=True, now=self.row.answered_at, policy=core.Policy()).attempt
        agent = core.Agent(uuid4(), uuid4(), frozenset({row.campaign_id}),
            row.answered_at+timedelta(seconds=30), row.answered_at)
        self.row = core.assign(row, agent, uuid4(), row.answered_at).attempt

    def test_early_human_keeps_reserved_agent_but_greets_before_dial(self):
        self.assign()
        xml = self.receive()
        self.assertIsNotNone(xml.find('Say'))
        self.assertIsNone(xml.find('Dial'))
        xml = self.receive('pool-wait')
        self.assertIsNone(xml.find('Say'))
        self.assertIsNotNone(xml.find('Dial/Client'))

    def test_connected_conversation_never_gets_an_announcement(self):
        self.assign()
        self.row = replace(self.row, state=core.State.CONNECTED,
            child_call_sid='CA'+'c'*32, connected_at=self.row.answered_at)
        self.assertIsNone(self.receive().find('Say'))
        self.assertEqual(self.context, {})
