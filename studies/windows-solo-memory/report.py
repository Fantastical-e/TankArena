"""A small readable report with all outcomes kept, grouped by test design."""
from notebook import root,exact
from collections import defaultdict,Counter
import json

def together(data,tag):
    out={}
    for condition in ('all','clean'):
        pair=[data[k][condition] for k in tag]
        metrics={}
        for side in 'BA':
            both=[d[side] for d in pair]
            v={k:sum(b[k] for b in both) for k in both[0]}
            v['mean_ms']=round(v['ms']/max(1,v['decisions']),3)
            v['dry_pct']=round(100*v['dry_ticks']/max(1,v['survival']),3)
            for k in ('peak','p95','p99'):v[k]=max(b[k] for b in both)
            metrics[side]=v
        tuples={k:sum(d[k] for d in pair) for k in ('only_a','only_b','both','neither','n')}
        out[condition]={**tuples,**metrics,'exact_p':round(exact(tuples['only_a'],tuples['only_b']),6)}
    return {**out,'settled':sum(data[k]['settled'] for k in tag),'seconds':sum(data[k]['seconds'] for k in tag),
            'complete':all(data[k]['complete'] for k in tag),'faults':sum((Counter(data[k]['faults']) for k in tag),Counter())}

def generate():
    data=json.loads((root/'trials.json').read_bytes())
    recorded=[b for b in data if data[b]['settled']]
    sections=defaultdict(list)
    for k in recorded:
        _,_,ver,kind,no=k.split('-')
        stage={'scout':'小批同场','trial':'小批同场','screen':'小批换版','a':'五车验收','b':'五车验收',
               'duel':'单挑','paired':'五车换版'}[kind]
        sections[ver,stage,no].append(k)
    groups={'/'.join(key):together(data,vals) for key,vals in sections.items()}
    (root/'stages.json').write_text(json.dumps(groups,ensure_ascii=False,indent=1)+'\n',encoding='utf8',newline='\n')
    md=['# 个人赛实测','',
        f'累计结算 {sum(r["settled"] for r in groups.values())} 局。每对同图换版含两局。每格先写候选，再写基线 32bf1201。所有有结果的批次均列入原始统计，未结算的计划见 plan.json。','',
        '## 胜局和交手','',
        '| 版本和阶段 | 局或对 | 分批胜局 | 总胜局 | 仅该版赢 | 总击杀 | 相互击杀 | 进入两车残局 | 自杀 | 空弹时阵亡 | 去异常后局或对 | 去异常后胜局 |',
        '| --- | ---: | --- | --- | --- | --- | --- | --- | --- | --- | ---: | --- |']
    other=['','## 武器和道具','',
        '| 版本和阶段 | 普通弹击杀 | 激光 | 手控弹 | 碎片 | 混合击杀 | 普通弹阵亡 | 激光 | 手控弹 | 碎片 | 混合阵亡 | 近身多人直射阵亡 | 捡箱 | 空弹时间占比 % |',
        '|'+(' --- |'*14)]
    perf=['','## 计时','',
        '| 版本和阶段 | 决策次数 | 决策总毫秒 | 平均毫秒 | 单局 P95 最高 | 单局 P99 最高 | 峰值 | 所有席位超时 / 重启 / 判负 | 累计局时（秒） |',
        '| --- | --- | --- | --- | --- | --- | --- | --- | ---: |']
    def fmt(v):return str(round(v,3)) if isinstance(v,float) else str(v)
    def pair(g,k):return fmt(g['B'][k])+' / '+fmt(g['A'][k])
    def row(seq):return '| '+' | '.join(map(str,seq))+' |'
    for ver,stage,no in sections:
        key='/'.join((ver,stage,no))
        grp=groups[key]
        d=grp['all']
        c=grp['clean']
        label=ver+' '+stage+(' '+no if no!='01' else '')+('（部分）' if not grp['complete'] else '')
        sub='，'.join(k.split('-')[-2]+' '+pair(data[k]['all'],'wins') for k in sections[ver,stage,no])
        md.append(row([label,d['n'],sub,pair(d,'wins'),str(d['only_b'])+' / '+str(d['only_a']),
             *(pair(d,k) for k in ('kills','direct','made_duel','self','died_empty')),c['n'],pair(c,'wins')]))
        other.append(row([label,*(pair(d,k) for k in ('bullet','laser','guided','frag','multi','bullet_deaths','laser_deaths',
                                  'guided_deaths','frag_deaths','multi_deaths','lost_close','boxes','dry_pct'))]))
        perf.append(row([label,*(pair(d,k) for k in ('decisions','ms','mean_ms','p95','p99','peak')),
                         ' / '.join(str(grp['faults'].get(k,0)) for k in ('timeouts','restarts','forfeits')),round(grp['seconds'],1)]))
    md+=other+perf+['','## 读表说明','',
        '- 两个同场验收批次均须领先，总胜局至少达到基线的 1.5 倍。另查单挑、五车换版、异常和性能。筛选局不参与验收。',
        '- 仅该版赢指相同图上只有该版获胜的次数。同场时等于各自胜局。五车换版两版不会相遇，互杀为零。',
        '- 任一席位超时、重启或判负都计作响应异常。去异常时成对剔除，原始列保留异常。未成对的换版局计入已结算数，补全后再进比较。',
        '- 进入两车残局按淘汰步数计数。同一步从三车减至一车不计入。近身多人直射限场上至少三车、射手距离小于 100 像素、未反弹的普通弹。',
        '- 平均耗时按决策次数加权。总毫秒由各局均值和次数估算。分位数为各局分位数中的最大值。Windows 计时粒度会影响分位数。累计局时按每局起止时间求和，并发运行时会超过实耗。',
        '- 每批原始和去异常的完整指标在 trials.json，分阶段合计在 stages.json，逐局见 results.csv。多次筛选后的检验仅作描述，不能证明对任意对手都占优。']
    (root/'REPORT.md').write_text('\n'.join(md)+'\n',encoding='utf8',newline='\n')
    print('solo',len(groups),'groups',sum(v['settled'] for v in groups.values()),'games')

if __name__=='__main__':generate()
