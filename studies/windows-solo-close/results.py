"""Create a public table for every completed or partial ChatGPT Windows batch."""
import json
import math
from collections import Counter,defaultdict
from pathlib import Path
import sqlite3
import csv
from summary import aggregate

root=Path(__file__).resolve().parent
plan=json.loads((root/'plan.json').read_bytes())
db=sqlite3.connect('file:out/lab.sqlite3?mode=ro',uri=True)
db.row_factory=sqlite3.Row
table=[]
def line(s=''):
    table.append(s)
def exact(a,b):
    # Conditional two-sided binomial test for discordant pairs or same-match wins.
    n=a+b
    return min(1,2*sum(math.comb(n,i) for i in range(min(a,b)+1))/2**n)
def ratio(r):
    return 100*r['zero_ammo_ticks']/max(1,r['survival_ticks'])
def pair(b,a):
    return f'{b}/{a}'
line('# Windows 个人赛实验结果 · 近战与道具')
line()
line('每格先列候选，后列主线。配对检验只使用双方均已结算的地图。配对局数按地图计，同场与单挑按实际场次计。时间为逐局耗时累加，不含回放和同步。')
line()
line('|批次|完成/计划|胜局|击杀|直接击杀|自杀|空弹占比 %|平均 ms|最大单局 P95 ms|最大单局 P99 ms|峰值 ms|全席异常地图|耗时 s|')
line('|---|'+'---:|'*12)
detail=[]
raw=[]
for batch,info in plan.items():
    rows=db.execute("""SELECT l.case_no,l.arm,started_at,settled_at,s.bot_name,e.score,
        s.timeouts,e.forfeit,s.powerup_json,l.series_id FROM lab_series l JOIN series g ON g.id=l.series_id
        JOIN round_stats s USING(series_id) JOIN entrants e USING(series_id,seat)
        WHERE l.batch=? AND l.owner='ChatGPT' AND (l.batch!='old10c' OR case_no>=20)""",(batch,)).fetchall()
    if not rows:
        continue
    summary=aggregate(db,batch)
    raw.extend(summary)
    raw.extend(aggregate(db,batch,True))
    if '-team-' in batch:
        continue
    B,A=('ChatGPT-32bf1201','ChatGPT-372ce414') if batch=='old10c' else ('Candidate','Current')
    values={r['name']:Counter(r) for r in summary}
    if B not in values or A not in values:
        continue
    b,a=values[B],values[A]
    odd={r['case_no'] for r in rows if r['forfeit'] or r['timeouts'] or
         json.loads(r['powerup_json']).get('_metrics',{}).get('restarts',0)}
    from datetime import datetime
    elapsed=sum({r['series_id']:(datetime.fromisoformat(r['settled_at'])-datetime.fromisoformat(r['started_at'])).total_seconds() for r in rows}.values())
    both=info['arms']==['A','B']
    n=min(a['games'],b['games'])
    goal=81 if batch=='old10c' else info['rounds']
    cells=[batch,pair(n,goal)]
    for key in ('score','kills','vs_control','self_kills','zero','mean','p95_max','p99_max','peak'):
        if key=='zero':
            cells.append(f'{ratio(b):.2f}/{ratio(a):.2f}')
        elif key=='vs_control' and both:
            cells.append('—')
        else:
            cells.append(pair(b[key],a[key]))
    cells.extend([str(len(odd)),str(round(elapsed))])
    line('|'+'|'.join(cells)+'|')
    if both:
        complete={r['case_no'] for r in rows if r['bot_name']==A}&{r['case_no'] for r in rows if r['bot_name']==B}
        won={k:{r['case_no'] for r in rows if r['case_no'] in complete and r['bot_name']==k and r['score']} for k in (A,B)}
        x,y=len(won[B]-won[A]),len(won[A]-won[B])
        detail.append(f'|{batch}|{x}|{y}|{len(won[A]&won[B])}|{len(complete)-len(won[A]|won[B])}|{exact(x,y):.3f}|')
line()
line('异常按任一席超时、重启或技术判负识别。summary.csv 的 clean=1 行额外排除整张异常地图。实战计时按决策次数加权，空弹占比按累计空弹步数除以累计存活步数。')
line()
line('## 配对结果')
line()
line('|批次|仅候选赢|仅主线赢|都赢|都未赢|双侧精确 p|')
line('|---|---:|---:|---:|---:|---:|')
table.extend(detail)
line()
line('双侧精确检验只使用两侧胜负不同的地图，零假设为两版在这些地图上机会相等。未对多个候选做多重比较校正。初筛使用不同地图，不能直接比较跨批次胜率。')
line()
line('## 武器击杀与死亡')
line()
line('每格为该版本的击杀数/阵亡数，按裁判唯一归因统计。普通弹不计自杀造成的击杀，自杀计入阵亡。母弹和碎片分列，多弹同时命中单列。')
line()
line('|批次|版本|普通弹|母弹|碎片|手控弹|激光|多弹|')
line('|---|---|---:|---:|---:|---:|---:|---:|')
for r in raw:
    if r['clean'] or not (r['name'] in ('Current','Candidate') or r['name'].startswith('ChatGPT-')):
        continue
    vals=[pair(r.get('kill_'+k,0),r.get('death_'+k,0)) for k in ('bullet','burst','frag','guided','laser','multi')]
    line('|'+r['batch']+'|'+r['sha']+'|'+'|'.join(vals)+'|')
(root/'RESULTS.md').write_text('\n'.join(table)+'\n',encoding='utf8',newline='\n')
with (root/'summary.csv').open('w',encoding='utf8',newline='') as f:
    fields=list(dict.fromkeys(k for r in raw for k in r))
    writer=csv.DictWriter(f,fields,restval=0,lineterminator='\n')
    writer.writeheader()
    writer.writerows(raw)
