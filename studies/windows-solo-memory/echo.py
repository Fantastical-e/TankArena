"""Generate the movement-memory experiment and its matched, fixed-prior control."""
from builder import make,root
book=(root/'motion_book.part').read_text(encoding='utf8').rstrip('\n')+'\n\n\n'
def changes(variant):
    code=book
    if variant=='prior':
        code=code.replace("counts = self.bins.get(self.context(track, close))", "counts = None")
    edits=[
        ('class Opponents:',code+'class Opponents:'),
        ('        self.tracks = {}','        self.tracks = {}\n        self.books = {}\n        self.close = {}'),
        ('        self.tracks = seen', '''        for seat, track in seen.items():
            x, y = track.pose[:2]
            close = any(t["id"] != seat and (x-t["x"])**2 + (y-t["y"])**2 < 220**2
                        for t in obs["tanks"])
            self.close[seat] = close
            if seat not in self.books:
                self.books[seat] = MotionBook()
            self.books[seat].update(track, p, close)
        self.tracks = seen'''),
        ('            for index, (weight, control, duration, after) in enumerate(alternatives):',
         '''            if enemy.seat == preferred and self.close[enemy.seat]:
                alternatives = self.books[enemy.seat].alternatives(track, True)
            for index, (weight, control, duration, after) in enumerate(alternatives):''')]
    return edits

def lead_only():
    edits = changes("echo")[:3]
    edits.extend([
        ('    branches: list[Hypothesis] = field(default_factory=list)',
         '    branches: list[Hypothesis] = field(default_factory=list)\n    sight: list[Pose] | None = None'),
        ('                branch.weight /= total','''                branch.weight /= total
            # Only aim with the remembered route. Firing and item selection keep
            # the original uncertainty model, including its self-hit checks.
            if enemy.seat == preferred and self.close[enemy.seat] and perf_counter() < deadline:
                book = self.books[enemy.seat]
                support = book.bins.get(book.context(track, True))
                if support and sum(support) >= 2:
                    _, start, duration, after = book.alternatives(track, True)[0]
                    enemy.sight = self.p.path(enemy.pose, start, SHOT_TICKS + 8, self.p.radius,
                                              (duration, after))'''),
        ('        path = enemy.branches[0].path\n        step = 1',
         '        path = enemy.sight or enemy.branches[0].path\n        step = 1')])
    return edits
if __name__=='__main__':
    for name in ('echo','prior'):make(name,changes(name))
    make('pointer',lead_only())
