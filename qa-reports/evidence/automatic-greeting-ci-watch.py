import json,time,urllib.request
revision='77508e35ebceb6cee8f023cc6c0d5b034e23441e'
root='https://api.github.com/repos/climatsynergie/unlimited-talk/'
def get(path):
 req=urllib.request.Request(root+path,headers={'User-Agent':'UT-greeting-release-evidence','Accept':'application/vnd.github+json'})
 with urllib.request.urlopen(req,timeout=20) as r:return json.load(r)
for attempt in range(35):
 runs=get('actions/runs?head_sha='+revision+'&per_page=10')['workflow_runs']
 selected=[r for r in runs if r['path'] in {'.github/workflows/ci.yml','.github/workflows/vmhunter-worker.yml'} and r['event']=='push' and r['head_branch']=='main']
 print(json.dumps([dict(id=r['id'],name=r['name'],status=r['status'],conclusion=r['conclusion'],url=r['html_url']) for r in selected]),flush=True)
 if attempt%3==0:
  for r in selected:
   if r['status']!='completed':
    jobs=get('actions/runs/'+str(r['id'])+'/jobs?per_page=100')['jobs']
    print(json.dumps({'workflow':r['name'],'jobs':[dict(name=j['name'],status=j['status'],conclusion=j['conclusion'],active=[s['name'] for s in j.get('steps',[]) if s['status']=='in_progress']) for j in jobs]}),flush=True)
 if len(selected)==2 and all(r['status']=='completed' for r in selected):
  raise SystemExit(0 if all(r['conclusion']=='success' for r in selected) else 1)
 time.sleep(60)
raise SystemExit(124)
