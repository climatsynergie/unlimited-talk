"""Verify the real exact-main CI/publication receipts, without registry secrets."""
import json,re,sys,urllib.request
revision=sys.argv[1]
assert re.fullmatch('[a-f0-9]{40}',revision)
repository='climatsynergie/unlimited-talk'
def get(path):
    request=urllib.request.Request('https://api.github.com/repos/'+repository+'/'+path,headers={'User-Agent':'UnlimitedTalk-release-evidence','Accept':'application/vnd.github+json'})
    with urllib.request.urlopen(request,timeout=20) as response:return json.load(response)
assert get('commits/main')['sha']==revision,'Main changed; do not deploy a stale request'
checks=[]
for workflow in ('ci.yml','vmhunter-worker.yml'):
    runs=get('actions/workflows/'+workflow+'/runs?head_sha='+revision+'&branch=main')['workflow_runs']
    selected=next((r for r in runs if r['head_sha']==revision and r['head_branch']=='main' and r['event']=='push' and r['head_repository']['full_name']==repository and r['status']=='completed' and r['conclusion']=='success' and r['path']=='.github/workflows/'+workflow),None)
    assert selected,workflow+' has not passed'
    jobs=get('actions/runs/'+str(selected['id'])+'/jobs?per_page=100')['jobs']
    assert jobs and all(j['conclusion']=='success' for j in jobs)
    checks.append(dict(workflow=workflow,run=selected['id'],url=selected['html_url'],conclusion='success',jobs=[dict(name=j['name'],conclusion=j['conclusion'],steps=[dict(name=s['name'],status=s['status'],conclusion=s['conclusion']) for s in j['steps']]) for j in jobs]))
print(json.dumps(dict(status='PASS',revision=revision,checks=checks)))
