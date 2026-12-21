"""Review completed, replay-verified trials. Run in the project root."""
from report import *
from itertools import chain
labels['chosen']='主分支 · 331de3a1'
def ok(r):
    return not r['ff'] and not any(s.get('restarts') or any(k.startswith("err_") and v for k,v in s.items()) for s in r['stats'])
def duels(tag,rows,bot,other):
    result=Counter()
    for r in rows:
        es=json.loads((D/tag/f"{r['i']:04}.json").read_text())['events']
        kills=[0]*len(r['names'])
        for e in es:
            if e['kind']!='eliminated':continue
            add_kills(kills,[e])
            down=r['names'][e['seat']]
            if down not in [bot,other]:continue
            result[down,'empty']+=int(e['ammo']==0)
            owners={h['owner_id'] for h in e['hits'] if h.get('owner_id') is not None}
            if len(owners)==1:
                up=r['names'][next(iter(owners))]
                if up in (bot,other) and down!=up:
                    result[up,'K']+=1
        assert kills==[s['K'] for s in r['stats']]
    return result
def ci(x,y,n):
    delta=(x-y)/n
    half=1.96*math.sqrt(max(0,(x+y)/n-delta**2)/(n-1))
    return f'{100*delta:+.1f} 个百分点，近似 95% 置信区间为 {100*(delta-half):+.1f} 至 {100*(delta+half):+.1f} 个百分点'
def digest(dst,new,h2h,extra='',paired='',heads=''):
    tags=h2h.split('+')
    other=extra.split('+') if extra else []
    pairs=[paired+'A',paired+'B'] if paired else []
    alltags=tags+other+pairs+([heads] if heads else [])
    data={t:read_verified(t) for t in alltags}
    pooled=list(chain.from_iterable(data[t] for t in tags))
    tests=list(chain.from_iterable(data.values()))
    identity=stamp(tests,new)
    assert len(data)==len(alltags)
    assert all(r['i']==i for rows in data.values() for i,r in enumerate(rows))
    for k in [new,'chosen','base','live',*std]:
        if any(k in row['names'] for row in tests):
            mark=stamp(tests,k)
            if k not in std:assert mark==hashlib.sha256(file(k).read_bytes()).hexdigest()[:8]
    labels[new]='新版 · '+identity
    unique=[r for t in alltags if t not in pairs[1:] for r in data[t]]
    assert len({r['mapseed'] for r in unique})==len(unique)
    for t,rs in data.items():
        for key,c in agg(rs).items():
            tally=[c[f'P{j}'] for j in range(len(rs[0]['names']))]
            if t=='old10c' and len(rs)==19:
                assert max(tally)-min(tally)<=1
            else:
                assert max(tally)==min(tally),(t,key)
        for r in rs:
            ns=set(r['names'])
            if t==heads:assert ns=={new,'chosen'}
            elif t in pairs:assert ns=={new if t==pairs[0] else 'chosen',*std}
            else:
                assert len(ns)==5 and {new,'gemini','deepseek'}<=ns and len(ns&{'claude','minimax'})==1
                if t in tags:assert 'chosen' in ns
                else:assert len(ns&{'base','live'})==1
    lines=[]
    w=lines.append
    def table(rows,order=None):
        scores=agg(rows)
        w('| 坦克 | 局数 | 胜局 | 胜率 | 击杀 | 场均杀 | 阵亡 | 自杀 | 平均毫秒 | 超时 |')
        w('|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|')
        for k in order or sorted(scores,key=lambda k:-pct(scores[k])):
            c=scores[k]
            w(f"| {labels[k]} | {c['G']} | {c['W']} | {pct(c):.1f}% | {c['K']} | {c['K']/c['G']:.2f} | {c['D']} | {c['self']} | {c['total_ms']/c['n']:.2f} | {c['err_timeout']} |")
        w('')
    def check(rows,ref='chosen'):
        base=agg(rows)
        a,b=base[new],base[ref]
        x,y=a['W'],b['W']
        w(f"新版胜率差为 {ci(x,y,len(rows))}。两版中任意一辆得分的 {x+y} 局里，等胜率假设下单侧精确二项检验 p = {tail(x,y):.4g}。\n")
        clean=[r for r in rows if ok(r)]
        if 0<len(clean)<len(rows):
            cleanstats=agg(clean)
            w(f"主表包含全部对局。去掉任一坦克出现响应异常的 {len(rows)-len(clean)} 局后，余下 {len(clean)} 局新版与旧版胜局为 {cleanstats[new]['W']} 比 {cleanstats[ref]['W']}。\n")
    def split(rows,code,ref,ds):
        a,b=(agg(rows)[k] for k in (new,ref))
        assert a['G']==b['G']==len(rows)
        w(f"| {code} | {len(rows)} | {a['W']} 比 {b['W']} | {pct(a)-pct(b):+.1f} | {a['K']} 比 {b['K']} | {ds[new,'K']} 比 {ds[ref,'K']} | {a['total_ms']/a['n']:.2f} 比 {b['total_ms']/b['n']:.2f} |")
    def heading():
        w('| 对照组 | 场次 | 胜局 | 胜率差（百分点） | 总击杀 | 直接击杀对方 | 平均毫秒 |')
        w('|---|---:|---:|---:|---:|---:|---:|')
    w('# TankArena v0.17 实战验证\n')
    w(f"新版单人策略的 SHA-256 前 8 位为 `{identity}`。本报告对照的主分支为合并前的 `20f1e75`，对应单人策略 `331de3a1`。双版本对比表将新版列在前面。\n")
    w('2026-12-21 已将单人和团队策略合并到 GitHub 的 [0bc4f24](https://github.com/Fantastical-e/TankArena/commit/0bc4f24c171cfd1ea702264447a921dc44645786)。单人 SHA-256 前缀 32bf1201，团队 e9fd2ad5。单人同版与团队 2 对 2 各自通过种子 4399 的自测。\n')
    w('## 与主分支同场的五车赛\n')
    w('每场同时放入新版、主分支、Gemini、DeepSeek，最后一席由 Claude 和 MiniMax 轮换。预先约定两批各 100 张新地图均要领先主分支，合计胜场至少达到其 1.5 倍，并核查击杀与耗时。\n')
    table(pooled)
    heading()
    direct=Counter()
    for i,t in enumerate(tags,1):
        ds=duels(t,data[t],new,'chosen')
        direct+=ds
        split(data[t],f'第 {i} 批','chosen',ds)
    split(pooled,'合计','chosen',direct)
    c=agg(pooled);x=c[new];y=c['chosen']
    gate=(len(tags)==2 and all(len(data[t])==100 and agg(data[t])[new]['W']>agg(data[t])['chosen']['W'] for t in tags) and 2*x['W']>=3*y['W'])
    w(f"\n合计胜局为主分支的 {x['W']/max(1,y['W']):.3f} 倍，{'达到' if gate else '未达到'}约定的胜局门槛。\n")
    check(pooled)
    w('### 火力和阵亡\n')
    w('| 坦克 | 普通弹击杀 | 手控弹击杀 / 发射 | 爆裂弹击杀 / 发射 | 激光击杀 / 使用 | 普通弹死 | 手控弹死 | 爆裂弹死 | 激光死 | 空弹匣阵亡 |')
    w('|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|')
    for k in (new,'chosen'):
        a=c[k]
        w(f"| {labels[k]} | {a['K_bullet']} | {a['K_guided']} / {a['use_guided']} | {a['K_burst']+a['K_frag']} / {a['use_burst']} | {a['K_laser']} / {a['use_laser']} | {a['by_bullet']} | {a['by_guided']} | {a['by_burst']+a['by_frag']} | {a['by_laser']} | {direct[k,'empty']} |")
    w('\n爆裂弹含母弹和碎片，一次发射可击杀多辆车。阵亡按首个致命弹种归类，空弹匣是阵亡时的状态。击杀按裁判口径统计，同步多人致死不归给任何一人。\n')
    w(f"新版合计 {x['n']:,} 次计时，主分支 {y['n']:,} 次计时。新版重启 {x['restarts']} 次，主分支重启 {y['restarts']} 次。\n")
    from risk import section
    lines.extend(section([(t,data[t]) for t in tags],new))
    if other:
        w('## 与两个历史版同场的五车赛\n')
        w('用历史版替换主分支席位，其余条件与前表相同。这些场次独立统计。\n')
        heading()
        for ref in ('base','live'):
            trials=[t for t in other if ref in data[t][0]['names']]
            if not trials:continue
            tot=Counter()
            for j,t in enumerate(trials,1):
                rs=data[t]
                ds=duels(t,rs,new,ref)
                tot+=ds
                split(rs,labels[ref]+(f' 第 {j} 批' if len(trials)>1 else ''),ref,ds)
            if len(trials)>1:
                combo=[r for t in trials for r in data[t]]
                split(combo,labels[ref]+' 合计',ref,tot)
        w('')
        if len(other)>2:
            w('首轮与 372ce414 同场的 60 局胜局为 29 比 20。第二批原计划补 100 局，按用户要求在 19 局收尾，剩余 81 局未开打。末组少一个轮换座位，补测只作描述，不计入主分支合并门槛。\n')
    if heads:
        w('## 与主分支单挑\n')
        hs=data[heads]
        table(hs);check(hs)
        z=duels(heads,hs,new,'chosen')
        def wins(part):
            scores=agg(part)
            return str(scores[new]['W'])+' 比 '+str(scores['chosen']['W'])
        first,second=hs[:len(hs)//2],hs[len(hs)//2:]
        w(f"前后两半的胜局分别为 {wins(first)} 和 {wins(second)}。按新版所在座位拆分，0 号位为 {wins([r for r in hs if r['names'][0]==new])}，1 号位为 {wins([r for r in hs if r['names'][1]==new])}。新版空弹匣阵亡 {z[new,'empty']} 次，主分支 {z['chosen','empty']} 次。\n")
        a=agg(hs)
        selfkills=sum(c['self'] for c in a.values())
        shared=sum(c['D']-c['K'] for c in a.values())-selfkills
        w(f"双方合计 {selfkills} 次自杀，另有 {shared} 次阵亡来自同一步多个发射者的命中，均无个人击杀分，因此胜局数与击杀数不同。\n")
    if pairs:
        a,b=[data[t] for t in pairs]
        assert len(a)==len(b)
        w('## 同图同座位的常规五车赛\n')
        w('每张地图各打两局，固定座位和四名对手，只替换 ChatGPT 策略。两版共享地图、出生条件和初始道具随机种子，实际刷箱会随局面改变。\n')
        w('### 新版出场\n');table(a)
        w('### 主分支出场\n');table(b)
        def pairedstats(ab):
            counts=Counter()
            for r,s in ab:
                assert r['seed']==s['seed'] and r['mapseed']==s['mapseed'] and r['names']==[new if k=='chosen' else k for k in s['names']]
                seat=r['names'].index(new)
                counts[r['stats'][seat]['W'],s['stats'][seat]['W']]+=1
            return counts
        cnt=pairedstats(zip(a,b))
        i,j=cnt[1,0],cnt[0,1]
        w(f"仅新版获胜 {i} 张，仅主分支获胜 {j} 张，两版都获胜 {cnt[1,1]} 张，两版都没获胜 {cnt[0,0]} 张。配对胜率差为 {ci(i,j,len(a))}。配对单侧精确检验 p = {tail(i,j):.4g}。\n")
        clean=pairedstats((r,s) for r,s in zip(a,b) if ok(r) and ok(s))
        if clean.total()<len(a):
            w(f"排除任一场有响应异常的地图，余下 {clean.total()} 对，胜局为 {clean[1,0]+clean[1,1]} 比 {clean[0,1]+clean[1,1]}。\n")
        w('### 相同阵容下的武器表现\n')
        w('| 策略 | 普通弹击杀 / 发射 | 手控弹击杀 / 发射 | 爆裂弹击杀 / 发射 | 激光击杀 / 使用 | 手控弹阵亡 | 爆裂弹阵亡 | 空弹匣阵亡 |')
        w('|---|---:|---:|---:|---:|---:|---:|---:|')
        for tag,k in zip(pairs,(new,'chosen')):
            d=agg(data[tag])[k]
            deaths=duels(tag,data[tag],k,'gemini')
            w(f"| {labels[k]} | {d['K_bullet']} / {d['bullets']} | {d['K_guided']} / {d['use_guided']} | {d['K_frag']+d['K_burst']} / {d['use_burst']} | {d['K_laser']} / {d['use_laser']} | {d['by_guided']} | {d['by_frag']+d['by_burst']} | {deaths[k,'empty']} |")
        w('\n手控弹制导逻辑与主分支相同。交战位置、拾取时机和目标会随策略变化。此表以击杀数除以发射次数衡量火力，不能直接推断制导精度。\n')
        lines.extend(section([(t,data[t]) for t in pairs],new))
    w('## 口径与回放\n')
    w(f"合计 {len(tests)} 局、{len(unique)} 个不同地图种子。每局使用独立策略进程与启用道具的 v0.17 裁判，轮换出生座位，保留默认决策时限。胜率分母包含无人得分局。平均耗时按所有有计时记录的决策加权，包含本机通信开销，超时次数另列。\n")
    w('胜率差按每张地图上新版与对照的得分差计算，区间用地图间样本方差近似。检验针对各自列出的对局，多次筛选版本会增加偶然领先的可能。\n')
    w(f"本表所列对局均已回放并核验结局、击杀和阵亡，所有参赛者合计技术判负 {sum(len(r['ff']) for r in tests)} 次。\n")
    csvname=Path(dst).stem+'-games.csv'
    w(f'[逐局数据汇总]({csvname})\n')
    with (D.parent/csvname).open('w',encoding='utf-8-sig',newline='') as dest:
        output=csv.writer(dest)
        for j,tag in enumerate(alltags):
            w(f"- [{tag} 的 {len(data[tag])} 局](match-v017/{tag}/stats.csv)")
            with (D/tag/'stats.csv').open(encoding='utf-8-sig',newline='') as f:
                rows=csv.reader(f);header=next(rows)
                if not j:output.writerow(header)
                for row in rows:
                    row[5]=labels.get(row[5],row[5])
                    output.writerow(row)
    (D.parent/dst).write_text('\n'.join(lines)+'\n')
    print(identity,len(tests),'games',x['W'],y['W'],'gate',gate,compare(pooled,new,'chosen'))
if __name__=='__main__':digest(*sys.argv[1:])
