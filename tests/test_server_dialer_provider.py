"""Actual loopback HTTP contracts for background PSTN origination, no carrier."""
from dataclasses import replace
from datetime import datetime,timezone
from uuid import uuid4
import unittest
import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
from app.telephony.pool.provider import Calls,Refused,NotSent,Uncertain
from app.telephony.pool.core import Attempt
from app.telephony.twilio_voice import ManualVoiceProfile

class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.profile=ManualVoiceProfile('AC'+'a'*32,'SK'+'b'*32,'c'*32,'AP'+'d'*32,
            'webhooks_sharedkey_'+'e'*26,'f'*32,'https://voice.example.invalid','+14165550100')
        self.row=Attempt(uuid4(),self.profile.account_sid,uuid4(),uuid4(),'+14165550199',self.profile.caller_number,datetime.now(timezone.utc))
        self.seen=[];self.status=201;self.raw=None
        self.value=dict(sid='CA'+'1'*32,account_sid=self.profile.account_sid,from_=self.row.caller_number,
            to=self.row.destination,direction='outbound-api',status='queued')
        self.value['from']=self.value.pop('from_')
        async def handle(request):
            self.seen.append((request.method,request.path,list((await request.post()).items())))
            if self.status==302:return web.Response(status=302,headers={'Location':'/forbidden'})
            if self.raw is not None:return web.Response(status=self.status,body=self.raw)
            return web.json_response(self.value,status=self.status)
        app=web.Application();app.router.add_route('*','/{path:.*}',handle)
        self.server=TestServer(app);await self.server.start_server()
        self.session=aiohttp.ClientSession(trust_env=False)
        self.calls=Calls(self.profile,self.session);self.calls.base=str(self.server.make_url('')).rstrip('/')

    async def asyncTearDown(self):
        await self.session.close();await self.server.close()

    async def test_create_uses_background_answer_signed_namespace_and_thirty_minute_bound(self):
        value=await self.calls.create(self.row,35)
        self.assertEqual(value['sid'],self.value['sid'])
        self.assertEqual(len(self.seen),1)
        method,path,fields=self.seen[0];body=dict(fields)
        self.assertEqual((method,path),('POST','/Calls.json'))
        self.assertEqual(body['To'],self.row.destination)
        self.assertEqual(body['TimeLimit'],'1800')
        self.assertEqual(body['Timeout'],'35')
        self.assertTrue(body['Url'].endswith('/pool-answer/'+str(self.row.id)))
        self.assertEqual([value for key,value in fields if key=='StatusCallbackEvent'],['initiated','ringing','answered','completed'])

    async def test_refusal_is_explicit_and_never_retried(self):
        self.status=400
        with self.assertRaises(Refused):await self.calls.create(self.row,35)
        self.assertEqual(len(self.seen),1)

    async def test_server_failure_remains_ambiguous_and_never_retries(self):
        self.status=503
        with self.assertRaises(Uncertain):await self.calls.create(self.row,35)
        self.assertEqual(len(self.seen),1)

    async def test_redirect_cannot_forward_credentials_or_create_twice(self):
        self.status=302
        with self.assertRaises(Uncertain):await self.calls.create(self.row,35)
        self.assertEqual(len(self.seen),1)

    async def test_malformed_or_oversize_create_response_remains_uncertain(self):
        for raw in (b'not JSON',b'x'*65537):
            with self.subTest(size=len(raw)):
                self.raw=raw
                with self.assertRaises(Uncertain):await self.calls.create(self.row,35)
        self.assertEqual(len(self.seen),2)

    async def test_wrong_resource_identity_is_not_adopted(self):
        original=dict(self.value)
        for key,value in [('account_sid','AC'+'2'*32),('from','+14165550198'),('to','+14165550198'),
                          ('direction','inbound'),('sid','bad'),('status','invented')]:
            with self.subTest(field=key):
                self.value=original|{key:value}
                with self.assertRaises(Uncertain):await self.calls.create(self.row,35)

    async def test_preconnect_failure_is_proven_not_sent(self):
        from unittest.mock import patch,Mock
        error=aiohttp.ClientConnectorError(Mock(),OSError('synthetic unreachable'))
        with patch.object(self.session,'request',side_effect=error):
            with self.assertRaises(NotSent):await self.calls.create(self.row,35)
        self.assertEqual(self.seen,[])

    async def test_read_timeout_remains_uncertain(self):
        from unittest.mock import patch
        with patch.object(self.session,'request',side_effect=aiohttp.SocketTimeoutError()):
            with self.assertRaises(Uncertain):await self.calls.create(self.row,35)
        self.assertEqual(self.seen,[])

    async def test_child_cannot_reuse_the_pstn_parent_sid(self):
        row=replace(self.row,call_sid='CA'+'1'*32,registration_id=uuid4(),actor_id=uuid4(),assignment_id=uuid4())
        from app.telephony.twilio_voice import incoming_identity
        value=self.value|dict(parent_call_sid=row.call_sid,to='client:'+incoming_identity(row.registration_id),direction='outbound-dial')
        with self.assertRaises(Uncertain):self.calls.bound(row,value,child=True)

if __name__=='__main__':unittest.main()
