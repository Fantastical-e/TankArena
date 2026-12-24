"""Summarize both seats' opening contest, timing and duel opportunities in past and new melees."""
from phases import describe,samples,root
import sqlite3,json,sys
from collections import defaultdict,Counter

def pack(rows):
    total=Counter()
    for v in rows:
        kind=v['kind']
        total['games']+=1
        total['won']+=v['won']
        total['before600']+=v['early']
        total['reached']+=v['duel']
        total['heads_up']+=v['both']
        total['heads_won']+=v['won'] and v['both']
        total['after_drop_lost']+=600<=v['t']<1200
        total['early_direct']+=v['near'] and not v['duel']
        total['picked']+=v['weapons']
        total['died_carrying']+=int(bool(v['held']))
        total['to_plain']+=v['weapon']=='bullet'
        total['to_bonus']+=v['weapon'] in ('frag','laser','guided')
        total['low_ammo']+=v['weapon']=='bullet' and v['ammo'] is not None and v['ammo']<=1
        if v['first_alive']:
            total['both_in']+=1
            role=v['first']
            total[role]+=1
            total[role+'_won']+=v['won']
            total[role+'_lost180']+=v['t']-v['first_t']<180
            if role=='me':
                total[kind]+=1
                total[kind+'_won']+=v['won']
        if v['both'] and v['duel_box']=='me':
            total['duel_picked']+=1
            total['duel_picked_won']+=v['won']
    return total

def write():
    result=defaultdict(lambda:defaultdict(list))
    with sqlite3.connect('file:out/lab.sqlite3?mode=ro',uri=True) as db:
        db.row_factory=sqlite3.Row
        for active in (False,True):
            for sid,a,b,players,ev,kills in samples(db,active):
                ver,kind,num=a['batch'].split('-')[-3:]
                stage={'scout':'小批','trial':'小批','a':'验收','b':'验收'}[kind]
                key=ver+' '+stage+(' '+num if num!='01' else '')
                result[key]['A'].append(describe(a,b,players,ev,kills))
                result[key]['B'].append(describe(b,a,players,ev,kills))
    report={g:{k:pack(v) for k,v in group.items()} for g,group in result.items()}
    out=['# 首箱和进入残局的机会','',
        '仅统计有主线和候选同场的五车个人赛。每格先写候选，再写主线。以下所有已结算局均保留。','',
        '| 版本 | 对局 | 胜局 | 首箱可比局 | 拿到首箱 | 拿首箱后赢 | 对方拿首箱后三秒内阵亡 | 600 步前阵亡 | 第 600 至 1199 步阵亡 | 多人近身直射阵亡 | 进入残局 | 双方同进残局 | 同进后获胜 |',
        '|'+(' --- |'*13)]
    for g,v in report.items():
        x,y=v['B'],v['A']
        assert x['heads_up']==y['heads_up'] and x['games']==y['games']
        assert x['me']==y['other'] and x['other']==y['me'] and x['both_in']==y['both_in']
        def pair(k):return f"{x[k]} / {y[k]}"
        row=[g,x['games'],pair('won'),x['both_in'],*(pair(k) for k in ('me','me_won','other_lost180',
             'before600','after_drop_lost','early_direct','reached')),x['heads_up'],pair('heads_won')]
        out.append('| '+' | '.join(map(str,row))+' |')
    out+=['','首箱可比局按两方在第一箱首次拾取时还存活计算，包括第三方捡到的局。第三方拿箱的次数等于可比局减去双方拿到的次数。拿首箱后赢是次数，分母为各自拿到首箱的局数。','',
        '进入残局要求至少一个时刻场上恰好两辆车。若同一步直接从三车减为一车则没有经过这段。近身直射限同一步淘汰前至少三辆、射手距离小于 100 像素的未反弹普通弹。','',
        '站位和敌我强弱同时影响捡箱及胜局，条件统计只用来确定后续试验方向。完整分项见 [机会统计](opportunities.json)。']
    (root/'OPPORTUNITIES.md').write_text('\n'.join(out)+'\n',encoding='utf8',newline='\n')
    (root/'opportunities.json').write_text(json.dumps(report,ensure_ascii=False,indent=1)+'\n',encoding='utf8',newline='\n')
    if len(sys.argv)>1:
        for line in out:
            if any(line.startswith('| '+v+' ') for v in sys.argv[1:]):print(line)
if __name__=='__main__':write()
