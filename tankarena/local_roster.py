"""Discover single-file strategies for local browser matches."""

import ast
from datetime import datetime, timezone
from hashlib import sha256
from json import loads

from .runner import Entry


COLORS_ORDER = (1, 0, 2, 3, 4)
COLOR_KEYS = ("green", "red", "blue", "purple", "orange")
CONFIG_NAMES = ("roster.json", "local_roster.json")
BOT_DIR_NAME = "bots"
TEAM_DIR_NAME = "team"
TEAM_COLORS = {"red": "#e34849", "blue": "#387de0"}
TEAM_MAX_TOTAL = 6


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
    rel = filename.replace("\\", "/")
    if "/" in rel:
        parts = rel.split("/")
        if len(parts) != 2 or parts[0] != TEAM_DIR_NAME or not parts[1]:
            raise ValueError("策略文件必须位于 bots/ 或 bots/team/ 目录内。")
        path = base / parts[0] / parts[1]
        if path.name != parts[1]:
            raise ValueError("策略文件必须位于 bots/ 或 bots/team/ 目录内。")
    else:
        path = base / rel
        if path.name != rel:
            raise ValueError("策略文件必须位于 bots/ 或指定策略目录内。")
    Entry(path.name, path)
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


def model_name_for_path(path):
    name = path.stem[4:].replace("_", " ")
    return {
        "chatgpt": "ChatGPT",
        "codex": "ChatGPT",
        "deepseek": "DeepSeek",
        "minimax": "MiniMax",
    }.get(name.casefold(), name[:1].upper() + name[1:])


def discover_team_strategies(root):
    """Discover team-mode single-file strategies under `bots/team/`."""
    base = resolve_strategy_dir(root)
    team_dir = base / TEAM_DIR_NAME
    if not team_dir.is_dir():
        return []
    paths = []
    for path in sorted(team_dir.glob("bot_*.py"), key=lambda p: (model_name_for_path(p).casefold(), p.name)):
        try:
            paths.append(strategy_path(base, f"{TEAM_DIR_NAME}/{path.name}"))
        except ValueError:
            continue
    return paths


def entrant(path, *, source=None):
    name = model_name_for_path(path)
    digest = sha256(path.read_bytes()).hexdigest()
    updated_at = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat(timespec="seconds")
    return {
        "name": name, "kind": "ai", "controller": "strategy", "source": source or path.name,
        "sha256": digest, "sha8": digest[:8], "updated_at": updated_at,
    }


def strategy_stats(paths):
    """Return structural counts only. Never import or run local strategies."""
    rows = []
    for path in paths:
        row = {"name": model_name_for_path(path)}
        try:
            source = path.read_bytes()
            row.update(sha8=sha256(source).hexdigest()[:8], lines=len(source.splitlines()))
            tree = ast.parse(source)
        except (OSError, SyntaxError, ValueError, RecursionError):
            rows.append(row)
            continue
        nodes = list(ast.walk(tree))
        row.update(
            functions=sum(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) for n in nodes),
            classes=sum(isinstance(n, ast.ClassDef) for n in nodes),
            branches=sum(isinstance(n, ast.If) for n in nodes),
        )
        rows.append(row)
    return sorted(rows, key=lambda r: -r.get("lines", 0))


def make_team_roster(team_paths, red_model, red_count, blue_model, blue_count):
    """Build a 2..6 tank Red-vs-Blue roster using team-mode strategies."""
    if not team_paths:
        raise ValueError("未找到团战策略文件（bots/team/bot_*.py）。")
    if (type(red_count) is not int or type(blue_count) is not int
            or red_count < 1 or blue_count < 1
            or red_count + blue_count > TEAM_MAX_TOTAL):
        raise ValueError(f"红蓝两队每队至少 1 辆，且总车数不能超过 {TEAM_MAX_TOTAL} 辆。")
    by_model = {}
    for path in team_paths:
        mname = model_name_for_path(path)
        by_model[mname.casefold()] = (mname, path)
    if "chatgpt" in by_model:
        by_model.setdefault("codex", by_model["chatgpt"])

    def resolve_model(raw):
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("请为红队和蓝队各自选择一个 AI 模型。")
        found = by_model.get(raw.strip().casefold())
        if found is None:
            raise ValueError(f"找不到团战模型 {raw}。")
        return found

    red_name, red_path = resolve_model(red_model)
    blue_name, blue_path = resolve_model(blue_model)
    red_base = entrant(red_path, source=f"{TEAM_DIR_NAME}/{red_path.name}")
    blue_base = entrant(blue_path, source=f"{TEAM_DIR_NAME}/{blue_path.name}")

    roster = []
    for idx in range(1, red_count + 1):
        roster.append({
            **red_base,
            "name": f"{red_name}-{idx}号",
            "model": red_name,
            "team": "red",
            "team_index": idx,
            "color": TEAM_COLORS["red"],
        })
    for idx in range(1, blue_count + 1):
        roster.append({
            **blue_base,
            "name": f"{blue_name}-{idx}号",
            "model": blue_name,
            "team": "blue",
            "team_index": idx,
            "color": TEAM_COLORS["blue"],
        })
    return roster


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
