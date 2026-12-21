from metrics import *
from verify import verify,export
import csv
labels=dict(base='ChatGPT · e160fc3a',live='ChatGPT · 372ce414',chosen='ChatGPT · 331de3a1',old='ChatGPT 旧版轮换席',v6safe='ChatGPT · f49bf0eb',deepseek='DeepSeek',gemini='Gemini',claude='Claude',minimax='MiniMax')
def pct(c):return c['W']/c['G']*100
def tail(x,y):
    return sum(math.comb(x+y,i) for i in range(x,x+y+1))/2**(x+y)
def read_verified(tag):
    rs=sorted(load(tag),key=lambda r:r['i']);meta=json.loads((D/tag/'verified.json').read_text())
    assert meta['games']==len(rs) and meta['rules']=='0.17' and hashlib.sha256((D/tag/'results.jsonl').read_bytes()).hexdigest()==meta['sha256']
    return rs
def stamp(rows,n):
    v={r['versions'][r['names'].index(n)] for r in rows if n in r['names']}
    assert len(v)==1
    return next(iter(v))
def generate(dst,new,mixed,other=None,control=None,ref='base'):
    groups=mixed.split('+')
    datasets=[read_verified(tag) for tag in groups]
    mix=[r for rr in datasets for r in rr]
    assert len({r['mapseed'] for r in mix})==len(mix)
    for r in mix:
        assert len(r['names'])==5 and sum(k in r['names'] for k in ('chosen','base','live'))==1
        assert all(k in r['names'] for k in (new,'gemini','deepseek'))
    for k in ('chosen','base','live'):
        if any(k in r['names'] for r in mix):
            assert stamp(mix,k)==hashlib.sha256(file(k).read_bytes()).hexdigest()[:8]
    for k in std:
        if any(k in r['names'] for r in mix):stamp(mix,k)
    identity=stamp(mix,new)
    assert hashlib.sha256(file(new).read_bytes()).hexdigest()[:8]==identity
    labels[new]=f'ChatGPT 新版 · {identity}'
    out=[];w=out.append
    w('# TankArena v0.17 实战复核\n')
    w(f'新版文件指纹为 `{identity}`，取单人策略 SHA-256 的前 8 位。每局从全新进程启动，启用道具和正式决策时限。每五局轮换一遍出生座位。\n')
    w('胜率按该车得分局数除以参赛局数，无人得分局计入分母。击杀采用裁判公开战绩口径，平均耗时按每一次有计时记录的决策加权，单位为毫秒。不同硬件和同时运行的对局数量会影响读数。\n')
    def table(rs,group=False,names=None):
        a=agg(rs,group=group)
        w('| 坦克 | 局数 | 胜局 | 胜率 | 击杀 | 场均杀 | 阵亡 | 自杀 | 平均耗时 | 超时 |')
        w('|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|')
        for nm in names or sorted(a,key=lambda k:-pct(a[k])):
            c=a[nm]
            w(f"| {labels.get(nm,nm)} | {c['G']} | {c['W']} | {pct(c):.1f}% | {c['K']} | {c['K']/c['G']:.2f} | {c['D']} | {c['self']} | {c['total_ms']/c['n']:.2f} | {c['err_timeout']} |")
        w('')
    w('## 新旧版同场的五车赛\n')
    w('每局有新版、一个旧版、Gemini 和 DeepSeek。最后一个席位由 Claude 和 MiniMax 轮换。下表将三个旧版合并为一个席位。\n')
    table(mix,True)
    w('### 同场比较\n')
    w('| 同一批地图 | 局数 | 新版胜 | 旧版胜 | 胜率差 | 新版杀 | 旧版杀 |')
    w('|---|---:|---:|---:|---:|---:|---:|')
    def cohort(label,data):
        if not data:return
        c=agg(data,group=True);x,y=c[new],c['old']
        assert x['G']==y['G']==len(data)
        w(f"| {label} | {len(data)} | {x['W']} | {y['W']} | {pct(x)-pct(y):+.1f} 个百分点 | {x['K']} | {y['K']} |")
    cohort('全部',mix)
    for index,data in enumerate(datasets,1):
        if len(groups)>1:cohort('第 '+str(index)+' 批',data)
        for start in range(0,len(data),60):
            cohort(f'第 {index} 批 {start+1}–{min(start+60,len(data))} 局',data[start:start+60])
    for k in ['base','chosen','live']:cohort(labels[k],[r for r in mix if k in r['names']])
    c=agg(mix,group=True);x,y=c[new]['W'],c['old']['W'];p=tail(x,y)
    w(f'\n在新版或旧版得分的 {x+y} 局中，按等胜率假设做单侧精确二项检验，p = {p:.4g}。该数值只衡量这一组对局，反复筛选策略会增加偶然领先的可能。\n')
    w('### 命中与道具\n')
    w('| 坦克 | 普通弹杀 | 手控弹杀 / 发射 | 爆裂弹杀 / 发射 | 激光杀 / 使用 | 普通弹死 | 手控弹死 | 爆裂弹死 | 激光死 |')
    w('|---|---:|---:|---:|---:|---:|---:|---:|---:|')
    for n in [new,'old','gemini','deepseek']:
        v=c[n]
        w(f"| {labels[n]} | {v['K_bullet']} | {v['K_guided']} / {v['use_guided']} | {v['K_frag']+v['K_burst']} / {v['use_burst']} | {v['K_laser']} / {v['use_laser']} | {v['by_bullet']} | {v['by_guided']} | {v['by_burst']+v['by_frag']} | {v['by_laser']} |")
    w('\n爆裂弹合计母弹与碎片。一次发射可能产生多次击杀。阵亡按首个致命来源归类。\n')
    tags=groups[:]
    def good(r):
        return not r['ff'] and not any(any(k.startswith("err_") and v for k,v in x.items()) or x.get('restarts') for x in r['stats'])
    clean=[r for r in mix if good(r)]
    if clean and len(clean)!=len(mix):
        cs=agg(clean,group=True)
        w(f"共 {len(mix)-len(clean)} 局至少有一名参赛者出现过响应异常，主表全部保留。仅看没有响应异常的 {len(clean)} 局，新旧版胜局为 {cs[new]['W']} 比 {cs['old']['W']}。\n")
    w('### 各个旧版实际出场的数据\n')
    table(mix,False,[k for k in ('base','chosen','live') if any(k in r['names'] for r in mix)])
    w('### 计时与决策样本\n')
    w(f"新版在轮换赛共有 {c[new]['n']:,} 次计时，最高单次耗时 {c[new]['peak_ms']:.2f} 毫秒，重启 {c[new]['restarts']} 次。旧版合计 {c['old']['n']:,} 次计时。\n")
    if other:
        rs=read_verified(other);assert stamp(rs,new)==identity
        assert not {r['mapseed'] for r in mix} & {r['mapseed'] for r in rs}
        tags.append(other)
        w('## 常规五车赛\n')
        table(rs)
        if control:
            ctrl=read_verified(control);tags.append(control)
            w('### 相同地图与座位换回旧版\n')
            table(ctrl)
            paired=Counter()
            assert len(rs)==len(ctrl)
            for a,b in zip(rs,ctrl):
                assert a['seed']==b['seed'] and a['mapseed']==b['mapseed'] and [new if x==ref else x for x in b['names']]==a['names']
                u=a['names'].index(new)
                assert a['versions'][:u]+a['versions'][u+1:]==b['versions'][:u]+b['versions'][u+1:]
                paired[a['stats'][u]['W'],b['stats'][u]['W']]+=1
            x,y=paired[1,0],paired[0,1]
            w(f'两组使用相同地图、出生座位、道具随机种子及对手。仅新版获胜 {x} 张，仅旧版获胜 {y} 张，两版都获胜 {paired[1,1]} 张，两版都未获胜 {paired[0,0]} 张。配对单侧精确检验 p = {tail(x,y):.4g}。\n')
    # Preserve full-precision seeds for downstream analysis.
    with (D.parent/(Path(dst).stem+'-games.csv')).open('w',encoding='utf-8-sig',newline='') as dest:
        output=csv.writer(dest)
        for j,tag in enumerate(tags):
            with (D/tag/'stats.csv').open(encoding='utf-8-sig',newline='') as f:
                rows=csv.reader(f);header=next(rows)
                if not j:output.writerow(header)
                for row in rows:
                    row[5]=labels.get(row[5],row[5])
                    output.writerow(row)
    w('## 核验记录\n')
    for tag in tags:
        rs=read_verified(tag);w(f"- [{tag} 逐局 CSV](match-v017/{tag}/stats.csv) 共 {len(rs)} 局，技术判负 {sum(len(r['ff']) for r in rs)} 次。所有对局均已重新播放并核对结算、击杀和阵亡。")
    (D.parent/dst).write_text('\n'.join(out)+'\n')
if __name__=='__main__':generate(*sys.argv[1:])
