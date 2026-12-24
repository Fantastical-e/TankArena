"""Trusted mirror smoke only, never include smoke matches in the training database."""
import json,sys,subprocess
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
root=Path(__file__).resolve().parent

def run(name):
    target=root/("solo_"+name+".py")
    mirror=root/'bots'/('bot_chatgpt_'+name+'.py')
    mirror.parent.mkdir(exist_ok=True)
    if mirror.exists() and mirror.read_bytes()!=target.read_bytes():raise ValueError(name)
    if not mirror.exists():mirror.write_bytes(target.read_bytes())
    target=mirror
    out=root/("mirror-"+name+".json")
    command=[sys.executable,"-B","-m","tankarena","match","--trusted-local","--powerups",
        "--rounds","1","--seed","4399","--bot","MirrorA="+str(target),"--bot","MirrorB="+str(target),"--out",str(out)]
    job=subprocess.run(command,capture_output=True,timeout=240)
    if job.returncode: raise ValueError((name,job.stderr.decode(errors='replace')[-700:]))
    row=json.loads(out.read_bytes())["rounds"][0]
    assert not row["forfeits"],row["forfeits"]
    return name,row['result']['tick'],row["forfeits"]

if __name__=='__main__':
    with ThreadPoolExecutor(max_workers=3) as pool:
        for result in pool.map(run,sys.argv[1:]):print(*result,flush=True)
