"""Pin new maps and commands. Preview only. Use the official lab command to play."""
import json
from pathlib import Path
from argparse import ArgumentParser
from hashlib import sha256

root=Path(__file__).resolve().parent
def make(name,kind,description,number):
    seats=['Current=bots/bot_chatgpt.py']
    path=(root/('solo_'+name+'.py')).relative_to(Path.cwd()).as_posix()
    variant='Candidate='+path
    swap=''
    if kind in ('a','b','duel','scout','trial'):
        seats.append(variant)
    if kind!='duel':
        seats+=['Gemini=bots/bot_gemini.py','DeepSeek=bots/bot_deepseek.py']
        if kind in ('pilot','paired'):
            seats+=['Claude=bots/bot_claude.py','MiniMax=bots/bot_minimax.py']
            swap=' --swap '+variant
        else:
            seats.append('MiniMax=bots/bot_minimax.py' if kind in ('b','trial') else 'Claude=bots/bot_claude.py')
    label=kind if kind!='pilot' else 'screen'
    batch=f'win-mem-{name}-{label}-{number:02d}'
    rounds={'pilot':20,'scout':25,'trial':25}.get(kind,100)
    arms=['A','B'] if swap else ['']
    seed=f'win-memory-017-{name}-{label}-{number:02d}'
    cmd=f'python -B -m tankarena.lab run --owner ChatGPT --batch {batch} --seed {seed} --rounds {rounds}'
    cmd+=''.join(' --bot '+v for v in seats)+swap+f' --trusted-local --limit {rounds*len(arms)}'
    return batch,dict(hypothesis=description,sha=sha256(Path(path).read_bytes()).hexdigest(),rounds=rounds,arms=arms,command=cmd)

if __name__=='__main__':
    parser=ArgumentParser()
    parser.add_argument('name')
    parser.add_argument('description')
    parser.add_argument('--kind',choices=['pilot','scout','trial','validate','a','b','duel','paired'],default='pilot')
    parser.add_argument('--number',type=int,default=1)
    args=parser.parse_args()
    path=root/'plan.json'
    plan=json.loads(path.read_bytes()) if path.exists() else {}
    for kind in (['a','b','duel','paired'] if args.kind=='validate' else [args.kind]):
        key,entry=make(args.name,kind,args.description,args.number)
        if key in plan and plan[key]!=entry: raise ValueError('active plan is frozen: '+key)
        plan[key]=entry
        print(key,entry['sha'][:8],entry['command'].split('--limit')[-1])
    path.write_text(json.dumps(plan,indent=2,ensure_ascii=False)+'\n',encoding='utf8',newline='\n')
