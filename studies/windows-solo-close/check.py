"""Verify only Windows trials using the official replay engine. Run from repository root."""
from tankarena.lab import DEFAULT_DB, LocalHistory, reconstruct_round, _roster_teams
from pathlib import Path
import json
import sys
plan = json.loads(Path(__file__).with_name('plan.json').read_bytes())

with LocalHistory(DEFAULT_DB, lab=True, keep_open=True) as history:
    with history.connection() as db:
        rows = db.execute("""SELECT series_id,number,batch,case_no,arm FROM rounds
            JOIN lab_series USING(series_id) WHERE owner='ChatGPT' AND
            ((batch='old10c' AND case_no>=20) OR batch LIKE 'win-%') ORDER BY batch,case_no,arm""").fetchall()
        count = 0
        for sid,n,batch,i,arm in rows:
            if batch not in plan or (sys.argv[1:] and batch not in sys.argv[1:]):
                continue
            data = history.get_replay_bundle(sid,n)
            row, series = data['round'], data['series']
            result = reconstruct_round(row['arena'], series['rules'], row['item_seed'], data['replay'],
                       teams=_roster_teams(series['roster']), sample_every=row['duration_ticks']+1)
            scores = db.execute("""SELECT kills,deaths,forfeit FROM entrants WHERE series_id=?
                                 AND round_number=? ORDER BY seat""",(sid,n)).fetchall()
            last = result['frames'][-1]
            if (not result['verified'] or result['verification_scope']!='outcomes'
                or result['ticks']!=row['duration_ticks'] or result['reason']!=row['reason']
                or last['kills']!=[s[0] for s in scores] or last['deaths']!=[s[1] for s in scores]):
                raise ValueError((batch,i,arm))
            count += 1
            if any(s[2] for s in scores):
                print('FORFEIT',batch,i,arm)
        print('verified',count)
