"""Build independent tactics from frozen ChatGPT v0.17 sources."""
from pathlib import Path
from hashlib import sha256
root = Path(__file__).resolve().parent
for folder, prefix, signature in [('','solo','32bf1201'), ('team','team','e9fd2ad5')]:
    data = (Path('bots')/folder/'bot_chatgpt.py').read_bytes()
    if not sha256(data).hexdigest().startswith(signature):
        raise ValueError('baseline changed')
    for name,old,new in [
        ('spacing','                spacing = 148\n','                spacing = 148 if me["item"] == "laser" else 112 if exposed else 98\n'),
        ('aim','                        if gap > 43:\n','                        if gap > 44 - step * 0.49:\n')]:
        if data.count(old.encode()) != 1:
            raise ValueError(name)
        candidate = data.replace(old.encode(),new.encode())
        path = root / f'{prefix}_{name}.py'
        compile(candidate,str(path),'exec')
        path.write_bytes(candidate)
        print(path.name,sha256(candidate).hexdigest()[:8])
    # Concede less space to just the current target while its gun is dry.
    # Account for delayed observations on both the one-round and full reload clocks.
    changes = [
        ('    anchored_at: int = 0', '''    anchored_at: int = 0
    uncertain_until: int = 0
    dry_window: bool = False'''),
        ('                track.picked_at = old.picked_at', '''                track.picked_at = old.picked_at
                track.uncertain_until = old.uncertain_until
                if tick - old.tick > REACTION:
                    track.uncertain_until = tick + p.reload'''),
        ('        if (direct and gap < 170 and not shield and exposed and not enemy.track.guiding', '''        # Only relax the selected gun lane. Live rounds and crossfire still matter.
        track = enemy.track
        if (direct and not vulnerable and me["ammo"] and not me["item"]
                and not track.ammo and not track.item and not track.guiding
                and tick >= track.uncertain_until and tick - track.picked_at > REACTION
                and min(track.regen_at, track.last_shot + self.p.reload) - tick > 15 + REACTION):
            track.dry_window = True
            exposed = False
        if (direct and gap < 170 and not shield and exposed and not enemy.track.guiding'''),
        ('            if distance(pose, shooter) > 260 or enemy.track.guiding:', '            if distance(pose, shooter) > 260 or enemy.track.guiding or enemy.track.dry_window:'),
    ]
    candidate = data
    for old,new in changes:
        if candidate.count(old.encode()) != 1:
            raise ValueError(old)
        candidate = candidate.replace(old.encode(),new.encode())
    path = root / f'{prefix}_dry.py'
    compile(candidate,str(path),'exec')
    path.write_bytes(candidate)
    print(path.name,sha256(candidate).hexdigest()[:8])
    # Peel leaf corridors once per map. Keep the original fallback for trees.
    candidate = data
    for old,new in [
        ('        self.distances = []','''        # Mark routes with a continuing exit, including bends beyond the next cell.
        degree = [len(ns) for ns in self.links]
        leaves = deque(i for i, d in enumerate(degree) if d == 1)
        while leaves:
            leaf = leaves.popleft()
            for other in self.links[leaf]:
                if degree[other] > 1:
                    degree[other] -= 1
                    if degree[other] == 1:
                        leaves.append(other)
        self.through = [d > 1 for d in degree]
        self.distances = []'''),
        ('''            if not maze.clear(*source[:2], *point, self.p.bullet_radius):
                value += 64''','''            hidden = not maze.clear(*source[:2], *point, self.p.bullet_radius)
            if hidden:
                value += 64
            if kind == "guided" and maze.through[node]:
                # At a fork, avoid distance gained by entering a blind branch.
                value += 82 + 47 * hidden''')]:
        if candidate.count(old.encode()) != 1:
            raise ValueError(old)
        candidate = candidate.replace(old.encode(),new.encode())
    path = root / f'{prefix}_cover.py'
    compile(candidate,str(path),'exec')
    path.write_bytes(candidate)
    print(path.name,sha256(candidate).hexdigest()[:8])
    # Evaluate opposite ammunition choices independently on the same starting poses.
    for name,extra in [
        ('reserve','''        # Keep one response available when the next refill is far away.
        if ammo <= 3 and me["regen_ticks"] > 18 and rating.urgent < 0.38:
            cost += 10 + (8 if ammo == 1 else 0)
'''),
        ('quick','''        # Take a near-term hit opportunity when a replacement round is already due.
        if ammo <= 3 and 0 < me["regen_ticks"] <= 14 and rating.urgent >= 0.21:
            cost = min(cost, 20)
''')]:
        marker = b'        if rating.urgent > 0.64:\n'
        assert data.count(marker)==1
        candidate = data.replace(marker,extra.encode()+marker)
        path = root / f'{prefix}_{name}.py'
        compile(candidate,str(path),'exec')
        path.write_bytes(candidate)
        print(path.name,sha256(candidate).hexdigest()[:8])
    # Combine only the two changes that improved their separate 20-map pilots.
    quick = (root / f'{prefix}_quick.py').read_bytes()
    spacing = (root / f'{prefix}_spacing.py').read_bytes()
    marker = b'        if rating.urgent > 0.64:\n'
    delta = quick[len(data.split(marker)[0]):quick.index(marker)]
    combo = spacing.replace(marker,delta+marker)
    assert combo.replace(delta,b'')==spacing
    assert combo.replace(b'148 if me["item"] == "laser" else 112 if exposed else 98',b'148')==quick
    path = root / f'{prefix}_combo.py'
    compile(combo,str(path),'exec')
    path.write_bytes(combo)
    print(path.name,sha256(combo).hexdigest()[:8])
