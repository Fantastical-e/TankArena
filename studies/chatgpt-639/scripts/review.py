from events import *
from collections import defaultdict,Counter
from statistics import median,mean
def summarize(tags):
    agg=defaultdict(Counter)
    vs=defaultdict(Counter);shots=defaultdict(list)
    for tag in tags:
        for r in rows(tag):
            rec=json.loads((D/tag/f"{r['i']:04}.json").read_text())
            names=r['names']
            won=next((names[j] for j,x in enumerate(r['stats']) if x['W']),None)
            cnt=len(names)
            pickup={};use={};start2=0
            alive=set(names)
            for nm,st in zip(names,r['stats']):
                c=agg[nm]
                c.update(st)
                c['games']+=1
                c['total_time']+=st['survival']/60
                c['max_time']+=r['result']['tick']/60
            for e in rec['events']:
                k=e['kind'];s=e.get('seat');t=e['tick']
                if k=='box_spawned':
                    for p in alive:
                        agg[p]['boxes']+=1;agg[p][f'b{cnt}']+=1
                    if cnt==2:
                        for p in alive:agg[p]['endbox']+=1
                if s is None:continue
                n=names[s];a=agg[n]
                if k=='pickup':
                    a['pick']+=1;a[f'p{cnt}']+=1;pickup[n]=(e['item'],t)
                    if cnt==2:a['endpick']+=1
                if k=='used':
                    kk=e['item']; use[n]=(kk,t)
                    shots[(n,kk)].append(t-pickup[n][1])
                    a[f'{kk}_win']+=n==won
                if k=='eliminated':
                    h=e['hits'][0]; p=names[h['owner_id']];proj=h['projectile'];b=agg[p]
                    a['early']+=t<600
                    a['last']+=cnt==2
                    a['empty']+=not e['ammo']
                    if p!=n:
                        b['earlyK']+=t<600
                        b['lastK']+=cnt==2
                        vs[p,n][proj]+=1
                        if cnt==2:vs[p,n]['last']+=1
                        if p in use and use[p][0]=='shield' and t - use[p][1]<=390 and proj=='bullet':
                            b['shieldK']+=1
                    if proj=='bullet':
                        a['direct']+=not h['bounces'];a['empty_bl']+=e['ammo']<=1
                    cnt-=1;alive.remove(n)
                    if cnt==2:
                        start2=t
                        for z in alive:
                            agg[z]['endgames']+=1
                            agg[z]['endwin']+=won==z
                            agg[z]['endtime']+=(r['result']['tick']-t)/60
            if start2 and t-start2<360:
                agg[n]['live6']+=1
    print('name G W K earlyK earlyD 1v1W/G time(s) pickups/all(end) KD-bullet directD ammo0-1D/ totBl shots/bkill  laser guided burst shield(6s):kill/use/win median wait')
    for n,c in agg.items():
        print(n,c['games'],c['W'],c['K'],c['earlyK'],c['early'],f"{c['endwin']}/{c['endgames']}", round(c['endtime']/max(1,c['endgames'])),f"{c['pick']}/{c['boxes']}({c['endpick']}/{c['endbox']})",f"{c['K_bullet']}/{c['by_bullet']}",c['direct'],c['empty_bl'],round(c['bullets']/max(1,c['K_bullet'])),*[f"{c['K_'+k] if k!='shield' else c['shieldK']}/{c['use_'+k]}/{c[k+'_win']}({round(median(shots[n,k])) if shots[n,k] else 0})" for k in ['laser','guided','burst','shield']],c['K_frag'])
    if 'VS' in os.environ:
        for (p,n),v in vs.items():
            if p in std or n in std:continue
            print(p,n,dict(v))
if __name__=='__main__':summarize(sys.argv[1:])
