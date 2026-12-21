import json
from hashlib import sha256
from pathlib import Path
root=Path(__file__).resolve().parent
results=[]
for path in sorted(root.glob('self_*.json')):
    d=json.loads(path.read_bytes())
    name=path.stem.removeprefix('self_')
    ref=(root/('solo_'+name+'.py')).read_bytes()
    assert (root/('bot_chatgpt_'+name+'.py')).read_bytes()==ref
    assert len(d['rounds'])==1 and not d['rounds'][0]['forfeits']
    results.append(dict(variant=name,sha256=sha256(ref).hexdigest(),seed=d['seed'],ruleset=d['ruleset'],rounds=d['rounds']))
(root/'smoke.json').write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf8')
