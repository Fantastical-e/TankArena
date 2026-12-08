"""Discover single-file strategies for local browser matches."""

from hashlib import sha256
from json import loads

from .runner import Entry


COLORS_ORDER = (1, 0, 2, 3)
COLOR_KEYS = ("green", "red", "blue", "purple")


def strategy_path(root, filename):
    if not isinstance(filename, str):
        raise ValueError("策略文件名必须符合 bot_<模型名>.py。")
    path = root / filename
    if path.name != filename:
        raise ValueError("策略文件必须位于仓库根目录。")
    Entry(filename, path)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"找不到策略文件 {filename}。")
    return path


def discover(root, preferred_green=None):
    config = root / "local_roster.json"
    filenames = [preferred_green] if preferred_green is not None else []
    if preferred_green is None and config.is_file():
        try:
            settings = loads(config.read_text(encoding="utf-8"))
            if not isinstance(settings, dict) or not settings or set(settings) - set(COLOR_KEYS):
                raise ValueError("unknown seat")
            # The arena with N entrants always uses the first N seats in this order.
            # A contiguous prefix keeps sorted, unconfigured bots compatible.
            order = COLOR_KEYS[:len(settings)]
            filenames = [strategy_path(root, settings[color]).name for color in order]
            if len(set(filenames)) != len(filenames):
                raise ValueError("duplicate strategy")
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ValueError("local_roster.json 请按 green、red、blue、purple 顺序指定各自存在且不同的策略。") from error
    order = {filename: index for index, filename in enumerate(filenames)}
    paths = []
    for path in sorted(root.glob("bot_*.py"), key=lambda p: (p.name.casefold(), p.name)):
        try:
            paths.append(strategy_path(root, path.name))
        except ValueError:
            continue
    paths.sort(key=lambda path: order.get(path.name, len(order)))
    return paths


def entrant(path):
    name = path.stem[4:].replace("_", " ")
    name = {"deepseek": "DeepSeek", "minimax": "MiniMax"}.get(name, name[:1].upper() + name[1:])
    return {
        "name": name, "kind": "ai", "controller": "strategy", "source": path.name,
        "sha256": sha256(path.read_bytes()).hexdigest(),
    }


def make_roster(paths, names, mode, player_seat):
    if mode == "ai":
        if player_seat is not None or not 2 <= len(paths) <= len(names):
            raise ValueError("全 AI 对战需要放入 2 至 4 份策略文件。")
        roster = [None] * len(paths)
        for seat, path in zip(COLORS_ORDER, paths):
            roster[seat] = entrant(path)
        return roster
    if mode != "human" or type(player_seat) is not int or not 0 <= player_seat < len(names):
        raise ValueError("请选择要接管的坦克。")
    if paths and player_seat == COLORS_ORDER[0]:
        raise ValueError("有 AI 策略时，绿车留给首选策略。请选择其他颜色。")
    roster = [{"name": name, "kind": "ai", "source": "stationary", "controller": "stationary"}
              for name in names]
    roster[player_seat] = {"name": names[player_seat], "kind": "human", "source": "keyboard",
                           "replaces": roster[player_seat]}
    for seat, path in zip((seat for seat in COLORS_ORDER if seat != player_seat), paths):
        roster[seat] = entrant(path)
    return roster
