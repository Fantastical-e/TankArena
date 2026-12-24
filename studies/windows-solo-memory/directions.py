"""Build a compact, human-edited research memory alongside the raw trials.

Usage: python -B directions.py [keyword]
Decision notes are kept separately so regenerating metrics preserves them.
No name-based tactic or strategy file is produced by this module.
"""
import json,sqlite3,sys
from pathlib import Path
from collections import defaultdict, Counter
from notebook import root, collect, build, compare, exact

def read(path,default=None):
    return json.loads(path.read_bytes()) if path.exists() else default

def compact(results):
    data=results['all']
    a,b=data['A'],data['B']
    result={'n':data['n'],'wins':[b['wins'],a['wins']],'kills':[b['kills'],a['kills']],
            'direct':[b['direct'],a['direct']],'boxes':[b['boxes'],a['boxes']],
            'deaths_empty':[b['died_empty'],a['died_empty']],
            'made_duel':[b['made_duel'],a['made_duel']],
            'self':[b['self'],a['self']],'avg_ms':[b['mean_ms'],a['mean_ms']],
            'dirty':data['n']-results['clean']['n'],'done':results['complete']}
    if results['paired']:
        result.update(exclusive=[data['only_b'],data['only_a']],p=data['exact_p'])
    return result

def main():
    old=root.parent/'close'/'plan.json'
    if not old.exists():old=root.parent/'windows-solo-close'/'plan.json'
    past=read(old,{})
    notes=read(root/'decisions.json',{})
    active=read(root/'trials.json',{})
    with sqlite3.connect('file:out/lab.sqlite3?mode=ro',uri=True) as db:
        db.row_factory=sqlite3.Row
        archived,_=collect(db,past)
    groups=defaultdict(dict)
    for k,r in (archived|active).items():
        kind=k.split('-')[-2]
        if r['settled']:
            version=r['version']
            g=groups[version]
            g.setdefault('alias',k.split('-')[-3])
            g.setdefault('hypothesis',r['hypothesis'])
            g.setdefault('batches',{})[k]=compact(r)
    for version,g in groups.items():
        b={k.split('-')[-2]:v for k,v in g['batches'].items()}
        if all(x in b and b[x]['done'] and b[x]['n']==100 for x in ('a','b')):
            wins,base=(sum(b[x]['wins'][i] for x in ('a','b')) for i in (0,1))
            g['holdout']={'wins':[wins,base],'p':round(exact(wins,base),6),
                'win_gate':all(b[x]['wins'][0]>b[x]['wins'][1] for x in ('a','b')) and wins*2>=base*3}
        g.update(notes.get(g['alias'],{}))
    memory=dict(baseline='32bf1201',format='数对为候选、对照。n 为完整局或完成配对数。试探批次不参与晋级。',versions=groups)
    (root/'memory.json').write_text(json.dumps(memory,ensure_ascii=False,separators=(',',':'))+'\n',encoding='utf8',newline='\n')
    md=['# 单人策略实验记忆','','个人基线为 `32bf1201`。所有比分均按候选、基线顺序。每个指纹只保留对应版本的独立批次。小批筛选和同图换版不并入两批各 100 局的五车同场验收。','',
        '| 版本 | 方向 | 各批胜局 | 结论及后续 |','| --- | --- | --- | --- |']
    for version,g in reversed(list(groups.items())):
        tag=g['alias']
        summary=[]
        for key,r in g['batches'].items():
            kind=key.split('-')[-2]
            b,a=r['wins']
            summary.append(f"{kind} {b} 比 {a}"+(f"（已完成 {r['n']}）" if not r['done'] else ''))
        if len(sys.argv)>1 and all(s not in json.dumps(g,ensure_ascii=False)+version for s in sys.argv[1:]):continue
        next_action=g.get('verdict','详见该批记录')+' '+g.get('next','')
        md.append(f"| {tag} `{version}` | {g['hypothesis']} | {'，'.join(summary)} | {next_action.strip()} |")
        if len(sys.argv)>1:print(md[-1])
    md.extend(['','a、b 为两套五车阵容。scout、trial 为小批同场。duel 为单挑。paired 为同图同座换版。同图换版两版可能都赢或都未赢。screen 为小批同图测试。','',
               '原始数据见 lab-records 分支。近距离阵亡、耗时和响应异常保存在同目录的 trials.json 与 results.csv。完整记忆可在 memory.json 按版本或批次检索。'])
    if len(sys.argv)==1:
        (root/'MEMORY.md').write_text('\n'.join(md)+'\n',encoding='utf8',newline='\n')
        print('directions',len(groups),'batches',sum(len(g['batches']) for g in groups.values()))
if __name__=='__main__':main()
