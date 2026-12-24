"""Build only our own single-file strategies on the verified v0.17 base."""
from pathlib import Path
from hashlib import sha256
import json,sys

root=Path(__file__).resolve().parent
pins={'solo':'32bf12012c5b6f15be6e14484850b1a34e8daf94352559c6aba1fe79bbf279cf',
      'team':'e9fd2ad56812a0cf1cff2113926c8ab64ca94b53fd0531ce3ee813bb27b59b2f'}

def make(name,changes,mode='solo'):
    path=Path('bots/'+('team/' if mode=='team' else '')+'bot_chatgpt.py')
    raw=path.read_bytes()
    assert sha256(raw).hexdigest()==pins[mode],mode
    text=raw.decode('utf-8')
    for key,replacement in changes:
        if text.count(key)!=1: raise ValueError((name,repr(key[:80]),text.count(key)))
        text=text.replace(key,replacement)
    target=root/(mode+'_'+name+'.py')
    compile(text,str(target),'exec')
    if target.exists() and target.read_bytes()!=text.encode():
        raise ValueError('do not overwrite '+str(target))
    if not target.exists(): target.write_bytes(text.encode())
    print(target.name,sha256(text.encode()).hexdigest()[:8])
    return text

def patch(old,new):
    return old,old+new

def team(name,changes):
    return make(name,changes,'team')
