from metrics import *
def study(tags,n,op):
    stats=defaultdict(Counter)
    for tag in tags:
        for r in load(tag):
            nm=r['names']
            if n not in nm or op not in nm:continue
            sides=[n,op];active=set(nm)
            rec=json.loads((D/tag/f"{r['i']:04}.json").read_text())['events']
            for j in sides:
                i=nm.index(j);c=stats[j];c.update(r['stats'][i]);c['N']+=1
            final=False;after=False
            for e in rec:
                k=e['kind'];s=nm[e['seat']] if 'seat' in e else ''
                if k=='pickup' and s in sides:stats[s]['picks']+=1;stats[s]['endpick']+=final
                if k=='used' and s in sides:stats[s]['enduse_'+e['item']]+=final
                if k!='eliminated':continue
                hit=e['hits'][0];b=nm[hit['owner_id']];p=hit['projectile']
                if s in sides:
                    c=stats[s];c['before10']+=e['tick']<600;c['empty']+=e['ammo']==0
                    if not after:c['firstout']+=1
                    if not final and b not in sides:c['othersD']+=1;c['otherD_'+p]+=1
                    if s==b:c['own']+=1
                    if final:c['endD']+=1
                    if b in sides and s!=b:
                        c=stats[b];c['direct']+=1;c['last']+=final;c['duel'+p]+=1;c['end'+p]+=final
                    after=True
                elif b in sides:stats[b]['outsideK']+=1
                active.remove(s)
                if active==set(sides):
                    final=True
                    for j in sides:stats[j]['end']+=1
    for j,c in stats.items():
        print(j,*(f'{k}:{c[k]}' for k in ('N','W','K','D','self','before10','empty','picks','firstout','outsideK','othersD','otherD_bullet','otherD_laser','direct','duelbullet','duelguided','duelfrag','duellaser','end','last','endbullet','endguided','endfrag','endlaser','endpick')))
if __name__=='__main__':study(sys.argv[3:],*sys.argv[1:3])
