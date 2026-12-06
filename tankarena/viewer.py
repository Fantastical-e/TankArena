import json
from pathlib import Path

from .maps import ArenaMap
from .match import replay_round, write_text
from .rules import COLORS


def palette(seats):
    colors = list(COLORS[:seats])
    for index in range(len(colors), seats):
        hue = (index * 137 + 29) % 360
        colors.append(f"hsl({hue} 65% 43%)")
    return colors


def export_view(path, recording, index):
    round_data = recording["rounds"][index]
    scene = {
        "round": index + 1, "round_count": len(recording["rounds"]),
        "status": recording["status"], "arena": ArenaMap.restore(round_data["arena"]).public(),
        "frames": replay_round(recording, index, capture=True),
        "ticks": recording["rules"]["ticks_per_second"],
        "entries": recording["entries"], "colors": palette(len(recording["entries"])),
        "result": round_data["result"],
        "powerups": recording["rules"]["powerups_enabled"],
        "bullet_radius": recording["rules"]["bullet"]["radius"],
    }
    payload = json.dumps(scene, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    payload = payload.replace("<", "\\u003c")
    template = (Path(__file__).with_name("web") / "viewer.html").read_text(encoding="utf-8")
    write_text(path, template.replace("__TANKARENA_SCENE__", payload, 1))
