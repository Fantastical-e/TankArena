"""Profile losses in v0.17 archival matches without mixing in new test maps."""
import sqlite3
db=sqlite3.connect('file:out/lab.sqlite3?mode=ro',uri=True)
query="""select l.batch,e.case_no,e.tick,e.weapon,e.bounces,e.dead_end_depth,e.cell_degree,
round(e.shooter_dist),e.nearby_enemies,e.victim_ammo,e.is_self_kill from
(select a.*,b.case_no from eliminations a join lab_series b using(series_id)) e
join lab_series l using(series_id) where victim_sha='32bf1201' and e.series_id like 'chatgpt-%'
and (e.is_self_kill or e.weapon='guided') order by l.batch,e.case_no"""
rows=db.execute(query).fetchall()
for k in ('guided','bullet','frag'):
    subset=[r for r in rows if r[3]==k]
    print(k,len(subset),'dead-end-depth>0',sum(r[5]>0 for r in subset),
          'degree<=1',sum(r[6]<=1 for r in subset),'bounces',[r[4] for r in subset if r[10]])
    if k=='bullet':
        for r in subset:
            print(*r)
