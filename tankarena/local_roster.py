"""Discover single-file strategies for local browser matches."""

from datetime import datetime, timezone
from hashlib import sha256
from json import loads

from .runner import Entry


COLORS_ORDER = (1, 0, 2, 3, 4)
COLOR_KEYS = ("green", "red", "blue", "purple", "orange")
CONFIG_NAMES = ("roster.json", "local_roster.json")
BOT_DIR_NAME = "bots"


def resolve_strategy_dir(root):
    """Return `root/bots` when present and populated, otherwise `root` directly."""
    bots_dir = root / BOT_DIR_NAME
    if bots_dir.is_dir():
        has_local_bots = any(root.glob("bot_*.py")) or any((root / cfg).is_file() for cfg in CONFIG_NAMES)
        has_sub_bots = any(bots_dir.glob("bot_*.py")) or any((bots_dir / cfg).is_file() for cfg in CONFIG_NAMES)
        if has_sub_bots or not has_local_bots:
            return bots_dir
    return root


def strategy_path(root, filename):
    if not isinstance(filename, str):
        raise ValueError("策略文件名必须符合 bot_<模型名>.py。")
    base = resolve_strategy_dir(root)
    path = base / filename
    if path.name != filename:
        raise ValueError("策略文件必须位于 bots/ 或指定策略目录内。")
    Entry(filename, path)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"找不到策略文件 {filename}。")
    return path


def _find_config(base, root):
    for directory in (base, root):
        for cfg in CONFIG_NAMES:
            candidate = directory / cfg
            if candidate.is_file():
                return candidate
    return None


def discover(root, preferred_green=None):
    base = resolve_strategy_dir(root)
    config = _find_config(base, root)
    filenames = [preferred_green] if preferred_green is not None else []
    if preferred_green is None and config is not None:
        try:
            settings = loads(config.read_text(encoding="utf-8"))
            if not isinstance(settings, dict) or not settings or set(settings) - set(COLOR_KEYS):
                raise ValueError("unknown seat")
            # The arena with N entrants always uses the first N seats in this order.
            # A contiguous prefix keeps sorted, unconfigured bots compatible.
            order = COLOR_KEYS[:len(settings)]
            filenames = [strategy_path(base, settings[color]).name for color in order]
            if len(set(filenames)) != len(filenames):
                raise ValueError("duplicate strategy")
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ValueError(f"{config.name} 请按 green、red、blue、purple、orange 顺序指定各自存在且不同的策略。") from error
    order = {filename: index for index, filename in enumerate(filenames)}
    paths = []
    for path in sorted(base.glob("bot_*.py"), key=lambda p: (p.name.casefold(), p.name)):
        try:
            paths.append(strategy_path(base, path.name))
        except ValueError:
            continue
    paths.sort(key=lambda path: order.get(path.name, len(order)))
    return paths


def entrant(path):
    name = path.stem[4:].replace("_", " ")
    name = {
        "chatgpt": "ChatGPT",
        "codex": "ChatGPT",
        "deepseek": "DeepSeek",
        "minimax": "MiniMax",
    }.get(name.casefold(), name[:1].upper() + name[1:])
    digest = sha256(path.read_bytes()).hexdigest()
    updated_at = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat(timespec="seconds")
    return {
        "name": name, "kind": "ai", "controller": "strategy", "source": path.name,
        "sha256": digest, "sha8": digest[:8], "updated_at": updated_at,
    }


def make_roster(paths, names, mode, player_seat=None):
    ai_names = names[:len(COLORS_ORDER)]
    if mode == "ai":
        if player_seat is not None or not 2 <= len(paths) <= len(ai_names):
            raise ValueError("全 AI 对战需要放入 2 至 5 份策略文件。")
        roster = [None] * len(paths)
        for seat, path in zip(COLORS_ORDER, paths):
            roster[seat] = entrant(path)
        return roster
    if mode != "human":
        raise ValueError("未知的对战模式。")
    # Player mode: seats 0..4 keep the 5 AI colors & strategies, seat 5 is the Black player tank.
    roster = [{"name": name, "kind": "ai", "source": "stationary", "controller": "stationary"}
              for name in ai_names]
    for seat, path in zip(COLORS_ORDER, paths):
        roster[seat] = entrant(path)
    player_name = names[len(ai_names)] if len(names) > len(ai_names) else "Player"
    roster.append({"name": player_name, "kind": "human", "source": "keyboard"})
    return roster
