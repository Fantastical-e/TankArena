"""Compare identical historical starts. No losses are dropped from the all-rows view."""
import csv,json,sys
from collections import defaultdict
from pathlib import Path
root=Path(__file__).resolve().parent

def score(rows):
    return dict(n=len(rows),prepared=sum(bool(r['prepared']) for r in rows),
                changed=sum(bool(r['first_change']) for r in rows),
                got=sum(r['got'] for r in rows),kills=sum(r['kills'] for r in rows),
                dead=sum(r['dead'] for r in rows),early=sum(r['before_race'] for r in rows),
                self=sum(r['self'] for r in rows),old_inputs_ended=sum(bool(r['due_frozen']) for r in rows),
                mean_ms=round(sum(r['ms'] for r in rows)/max(1,sum(r['calls'] for r in rows)),2),
                peak_ms=max((r['peak'] for r in rows),default=0))
def compare(path):
    group=defaultdict(dict)
    names=set()
    with path.open(encoding='utf8') as f:
        for row in csv.DictReader(f):
            group[row['batch'],row['case']][row['version']]={k:float(v) for k,v in row.items()
                if k not in ('batch','case','version','arm','seat','item')}
            names.add(row['version'])
    finished=[v for v in group.values() if set(v)==names]
    report={}
    for key,units in [('all',finished),('complete_inputs',[v for v in finished if not any(r['due_frozen'] for r in v.values())])]:
        variants={}
        for name in sorted(names):
            result=score([v[name] for v in units])
            result['gain']=sum(v[name]['got']>v['main']['got'] for v in units)
            result['lost']=sum(v[name]['got']<v['main']['got'] for v in units)
            variants[name]=result
        report[key]=variants
    return report

if __name__=='__main__':
    reports={}
    for path in sorted(root.glob("opening-*.csv")):
        if sys.argv[1:] and not any(v in path.stem for v in sys.argv[1:]):continue
        summary=compare(path)
        reports[path.stem]=summary
        print(path.stem,'n changed picked gained lost kills dead missing','complete n picked kills dead')
        for n,v in summary['all'].items():
            clean=summary['complete_inputs'][n]
            print(n,*(int(v[k]) for k in ('n','changed','got','gain','lost','kills','dead','old_inputs_ended')),
                  '/',*(int(clean[k]) for k in ('n','got','kills','dead')))
    if not sys.argv[1:]:
        (root/'openings.json').write_text(json.dumps(reports,indent=1)+'\n',encoding='utf8',newline='\n')
