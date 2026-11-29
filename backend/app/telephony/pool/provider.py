"""Narrow, bounded REST adapter. Ambiguous create requests are never retried."""
import aiohttp
from app.telephony.twilio_voice import webhook_url,sid
from app.telephony.pool import core

class Refused(ValueError):pass
class NotSent(ValueError):pass
class Uncertain(ValueError):pass

class Calls:
    def __init__(self,profile,session):
        self.profile,self.session=profile,session
        self.base='https://api.twilio.com/2010-04-01/Accounts/'+profile.account_sid
        self.auth=aiohttp.BasicAuth(profile.api_key_sid,profile.api_key_secret)

    async def request(self,method,path,values=None):
        try:
            async with self.session.request(method,self.base+path,data=values,auth=self.auth,
                    allow_redirects=False,timeout=aiohttp.ClientTimeout(total=5)) as response:
                if response.status in {400,401,403,404,422,429}:raise Refused(str(response.status))
                if not 200<=response.status<300:raise Uncertain('provider_unavailable')
                raw=await response.content.read(65537)
                if len(raw)>65536:raise Uncertain('provider_response_invalid')
                import json
                result=json.loads(raw)
                if not isinstance(result,dict):raise Uncertain('provider_response_invalid')
                return result
        except (Refused,Uncertain):raise
        except (aiohttp.ClientConnectorError,aiohttp.ConnectionTimeoutError):
            # DNS/connect/TLS failures occur before any HTTP request body can
            # reach the carrier. Read/total timeouts remain ambiguous below.
            raise NotSent('provider_not_connected') from None
        except Exception:raise Uncertain('provider_unavailable') from None

    def bound(self,row,value,*,child=False):
        from app.telephony.twilio_voice import incoming_identity
        if (value.get('account_sid')!=row.account_sid or not sid(value.get('sid'),'CA')
                or value.get('status') not in core.TERMINAL|{'queued','initiated','ringing','in-progress'}
                or value.get('from')!=row.caller_number):raise Uncertain('provider_identity_mismatch')
        if child:
            if value['sid']==row.call_sid or value.get('parent_call_sid')!=row.call_sid or value.get('to')!='client:'+incoming_identity(row.registration_id) or value.get('direction')!='outbound-dial':raise Uncertain('provider_child_mismatch')
        elif value.get('to')!=row.destination or value.get('direction')!='outbound-api' or row.call_sid not in (None,value['sid']):
            raise Uncertain('provider_identity_mismatch')
        return value

    async def create(self,row,ring_seconds):
        values=[('To',row.destination),('From',row.caller_number),('Url',webhook_url(self.profile,'pool-answer',row.id)),
            ('Method','POST'),('Timeout',str(ring_seconds)),('TimeLimit','1800'),
            ('FallbackUrl',webhook_url(self.profile,'pool-wait',row.id)),('FallbackMethod','POST'),
            ('StatusCallback',webhook_url(self.profile,'pool-status',row.id)),('StatusCallbackMethod','POST')]
        values.extend(('StatusCallbackEvent',event) for event in ('initiated','ringing','answered','completed'))
        return self.bound(row,await self.request('POST','/Calls.json',values))

    async def end(self,row):
        if not row.call_sid:return
        # Completing an already terminal, correctly bound resource is harmless;
        # a 404 is not used as proof that an unknown call never existed.
        await self.request('POST','/Calls/'+row.call_sid+'.json',{'Status':'completed'})

    async def observe(self,row):
        if not row.call_sid:raise Uncertain('call_identity_unknown')
        root=self.bound(row,await self.request('GET','/Calls/'+row.call_sid+'.json'))
        children=[]
        if row.assignment_id:
            from urllib.parse import urlencode
            page=await self.request('GET','/Calls.json?'+urlencode({'ParentCallSid':row.call_sid,'PageSize':2}))
            if not isinstance(page.get('calls'),list) or len(page['calls'])>1 or page.get('next_page_uri') not in (None,''):raise Uncertain('provider_children_ambiguous')
            for child in page['calls']:children.append(self.bound(row,child,child=True))
            if row.child_call_sid and not any(c['sid']==row.child_call_sid for c in children):
                children.append(self.bound(row,await self.request('GET','/Calls/'+row.child_call_sid+'.json'),child=True))
        return root,children
