"""Ephemeral loopback TLS proxy for real cookie/CSRF browser verification."""
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import http.client,os,ssl,subprocess,threading,time,urllib.request
from pathlib import Path

def run(root,folder,token):
    cert=folder/'cert.pem';key=folder/'key.pem'
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1','-keyout',str(key),'-out',str(cert),'-subj','/CN=localhost','-addext','subjectAltName=DNS:localhost,IP:127.0.0.1'],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    key.chmod(0o600)
    class Proxy(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def forward(self):
            connection=http.client.HTTPConnection('127.0.0.1',18502,timeout=15)
            try:
                body=self.rfile.read(int(self.headers.get('Content-Length','0')))
                headers={k:v for k,v in self.headers.items() if k.lower() not in {'connection','transfer-encoding'}}
                connection.request(self.command,self.path,body=body,headers=headers)
                response=connection.getresponse();data=response.read();self.send_response(response.status)
                for k,v in response.getheaders():
                    if k.lower() not in {'connection','transfer-encoding','content-length','server','date'}:self.send_header(k,v)
                self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
            except (BrokenPipeError,ConnectionResetError,ssl.SSLEOFError):pass
            finally:connection.close()
        do_GET=forward;do_POST=forward;do_PATCH=forward;do_PUT=forward;do_DELETE=forward
    failure='not_started'
    for _ in range(120):
        try:
            req=urllib.request.Request('http://127.0.0.1:18502/api/__qa/pool/ready',headers={'X-QA-Control':token})
            with urllib.request.urlopen(req,timeout=1) as response:
                if response.status==200:break
        except Exception as error:
            failure=type(error).__name__+(':'+str(error.code) if hasattr(error,'code') else '')
            time.sleep(.25)
    else:raise RuntimeError('Shared dialer fixture did not start: '+failure)
    server=ThreadingHTTPServer(('127.0.0.1',18443),Proxy)
    context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain(cert,key)
    server.socket=context.wrap_socket(server.socket,server_side=True)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        env=os.environ|dict(UI_TEST_URL='https://localhost:18443',QA_FIXTURE_TOKEN=token,QA_REAL_POOL_WORKFLOW='1',QA_EVIDENCE_MODE=os.environ.get('QA_EVIDENCE_MODE','pool-real'))
        subprocess.run(['npx','playwright','test','workspace-updates.spec.ts' if os.environ.get('QA_WORKSPACE_BROWSER')=='1' else 'pool-workflow.spec.ts'],cwd=root/'frontend',env=env,check=True,timeout=200)
    finally:server.shutdown();server.server_close()
