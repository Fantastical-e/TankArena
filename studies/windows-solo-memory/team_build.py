"""Generate a matching team strategy and preserve guarded launches."""
import sys,subprocess
from pathlib import Path
from builder import root,team
import echo,timing,grade,supply,pulse,speed

def strategy(name):
    if name=='pointer':return echo.lead_only()
    if name in ('echo','prior'):return echo.changes(name)
    if name in ('tempo','temper'):return timing.edits(name)
    if name in ('trace','ledger'):return grade.edits(name)
    if name in ('caddy','reserve'):return supply.edits(name)
    if name in ('wake','pulse'):return pulse.edits(name)
    if name=='swift':return speed.changes(name)
    raise ValueError(name)

if __name__=='__main__':
    guard=Path('bots/team/_team_guard.py')
    target=root/guard.name
    if target.exists():
        assert target.read_bytes()==guard.read_bytes()
    else:
        target.write_bytes(guard.read_bytes())
    for name in sys.argv[1:]:
        team(name,strategy(name))
    if 'temper' in sys.argv[1:]:
        subprocess.run([sys.executable,'-B',str(root/'team_pair.py'),'temper'],check=True)
    subprocess.run([sys.executable,'-B',str(root/'team_pair.py'),'--overlap',*sys.argv[1:]],check=True)
    for name in sys.argv[1:]:
        subprocess.run([sys.executable,'-B',str(root/'team_probe.py'),name,'safe'],check=True)
