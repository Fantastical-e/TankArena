"""Retrospective calibration on paths after wall collisions and sliding."""
from builder import make,root
from echo import changes

forecast=(root/'forecast_memory.part').read_text(encoding='utf8').rstrip()
update='''        for enemy_id, track in seen.items():
            if enemy_id not in self.memory:
                self.memory[enemy_id] = ForecastMemory()
            self.memory[enemy_id].settle(track)
        me = next(v for v in obs["tanks"] if v["id"] == self.seat)
        self.here = me["x"], me["y"]
        self.tracks = seen'''
grade='''                branch.weight /= total
            if enemy.seat == preferred and distance(self.here, enemy.pose) < 220:
                gap = distance(self.here, enemy.pose) - self.p.muzzle_offset
                horizon = min(18, max(8, round(gap / self.p.bullet_step)))
                self.memory[enemy.seat].apply(track, enemy.branches, horizon)'''

def edits(name):
    result=[
        ('class Opponents:',forecast+'\n\n\nclass Opponents:'),
        ('        self.tracks = {}','        self.tracks = {}\n        self.memory = {}'),
        ('        self.tracks = seen',update),
        ('                branch.weight /= total',grade)]
    if name=='trace':
        # Fixed-prior control's five existing choices, without its unused sampler.
        func=changes("prior")[0][1].split('    def alternatives',1)[1].split('class Opponents:')[0]
        func=func.split('        counts = None')[0]+'        return [(w, *c) for w, c in zip(priors, choices)]'
        anchor='    def predict(self, enemies, preferred, deadline):'
        point='            for index, (weight, control, duration, after) in enumerate(alternatives):'
        result.extend([(anchor,'    def alternatives'+func.replace('track, close','track')+'\n\n'+anchor),
            (point,'''            if enemy.seat == preferred and distance(self.here, enemy.pose) < 220:
                alternatives = self.alternatives(track)
'''+point)])
    elif name!='ledger':
        raise ValueError(name)
    return result

if __name__=='__main__':
    for key in ('ledger','trace'):make(key,edits(key))
