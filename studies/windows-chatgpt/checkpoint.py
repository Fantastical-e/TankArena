"""Record local batch progress and a path-free public fixture index."""
from pathlib import Path
import hashlib
import json
import sqlite3
import subprocess
import sys
from datetime import datetime,timezone

root=Path(__file__).resolve().parent
def git(*args):
    return subprocess.check_output(['git',*args],text=True).strip()
def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()[:8]
def ranges(values):
    chunks=[]
    for n in sorted(set(values)):
        if not chunks or chunks[-1][-1]+1!=n:
            chunks.append([n])
        else:
            chunks[-1].append(n)
    return ','.join(str(c[0]) if len(c)==1 else f'{c[0]}-{c[-1]}' for c in chunks) or '-'

db=sqlite3.connect('file:out/lab.sqlite3?mode=ro',uri=True)
db.row_factory=sqlite3.Row
lines=[datetime.now(timezone.utc).isoformat(),'Python 3.12.4 / v0.17 / 50 ms',git('status','-sb').splitlines()[0],
       'HEAD '+git('rev-parse','HEAD'),'origin/main '+git('rev-parse','origin/main'),
       'last fetched lab-records '+git('rev-parse','origin/lab-records'),
       'out/lab.sqlite3 / out/lab-records/studies/chatgpt-639/manifest.json / windows/fixtures.json',
       'Baseline '+sha(Path('bots/bot_chatgpt.py'))+' team '+sha(Path('bots/team/bot_chatgpt.py')),
       'old10c historical control 372ce414, cases 1-19 on Mac. Windows below.',
       'python -B out/lab-records/studies/chatgpt-639/resume.py --trusted-local --limit 5',
       git('branch','--list','codex/win-*','--format=%(refname:short) %(objectname)')]
for f in sorted(root.glob('solo_*.py')):
    team=root/f.name.replace('solo_','team_')
    lines.append(f.stem+' '+sha(f)+(' team '+sha(team) if team.exists() else ' solo only'))
for f in sorted(root.glob('team_*guard.py')):
    lines.append(f.stem+' '+sha(f))
plan=json.loads((root/'plan.json').read_text(encoding='utf8'))
fixtures=[]
for batch,info in plan.items():
    rows=db.execute("""select series_id,case_no,arm,seed,map_seed,item_seed,started_at,settled_at,roster_json from
        lab_series join series on series.id=lab_series.series_id join rounds using(series_id)
        where owner='ChatGPT' and batch=? order by case_no,arm""",(batch,)).fetchall()
    for row in rows:
        item=dict(row)
        roster=json.loads(item.pop('roster_json'))
        item['seats']=[(p['name'],p['sha256']) for p in roster]
        if batch!='old10c' or row['case_no']>=20:
            fixtures.append(dict(batch=batch,**item))
    lines.append(batch+' '+info['hypothesis'])
    if info.get('cancelled'):
        lines.append(info['cancelled'])
        continue
    for arm in info['arms']:
        done={r['case_no'] for r in rows if r['arm']==arm and r['settled_at']}
        lines.append(f'{arm} completed {ranges(done)} pending {ranges(set(range(1,info["rounds"]+1))-done)}')
    if 'command' in info:
        lines.append(info['command'])
lines.extend(sys.argv[1:])
(root/'fixtures.json').write_text(json.dumps(fixtures,ensure_ascii=False,indent=1),encoding='utf8')
(root/'RESUME.txt').write_text('\n'.join(lines)+'\n',encoding='utf8')
