from contextlib import ExitStack
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from tempfile import NamedTemporaryFile
import json
import os

from . import __version__
from .engine import Game
from .maps import PLAYER_COUNTS, ArenaMap, derive_seed, next_map
from .protocol import Action, IDLE
from .rules import PROTOCOL, RULESET
from .runner import isolated_bot, require_isolation, stage_strategy, trusted_bot

BOOT_TIMEOUT = 2.0
DECISION_TIMEOUT = 0.05
FAILURE_LIMIT = 3


@dataclass(frozen=True)
class RoundPlan:
    number: int
    arena: ArenaMap
    map_seed: int
    item_seed: int
    bot_seeds: tuple

    @property
    def identifier(self):
        return f"{self.map_seed}-{self.number}"


def schedule(seed, size, rounds):
    used_maps = set()
    for number in range(1, rounds + 1):
        yield plan_round(seed, size, number, used_maps)


def plan_round(seed, size, number, used_maps):
    round_seed = derive_seed(seed, f"round:{number}")
    map_seed, arena = next_map(derive_seed(round_seed, "map"), size, used_maps)
    item_seed = derive_seed(round_seed, "items")
    bot_seeds = tuple(derive_seed(round_seed, f"bot:{i}") % (2 ** 53) for i in range(size))
    return RoundPlan(number, arena, map_seed, item_seed, bot_seeds)


def ready(bot, request, timeout):
    message, error = bot.receive(request, timeout)
    if error is not None:
        return error
    if (message != {"type": "ready", "protocol": PROTOCOL}
            or type(message["protocol"]) is not int):
        return "invalid_ready"
    return None


def play_round(plan, rules, bots, timeout=DECISION_TIMEOUT, *, observe=None,
               on_step=None, on_decision=None, teams=None):
    game = Game(plan.arena, rules, range(len(bots)), plan.item_seed, teams=teams)
    failures = [0] * len(bots)
    due_at = [0] * len(bots)
    penalties = {}
    pending = {}
    held = {}
    initial_requests = []
    team_list = list(teams) if teams is not None else None
    for seat, bot in enumerate(bots):
        init_msg = {
            "type": "init", "protocol": PROTOCOL, "self_id": seat, "match_id": plan.identifier,
            "bot_seed": plan.bot_seeds[seat], "arena": plan.arena.public(), "rules": rules.public(),
        }
        if team_list is not None:
            init_msg["self_team"] = team_list[seat]
            init_msg["teams"] = team_list
        initial_requests.append(bot.send(init_msg))
    for seat, bot in enumerate(bots):
        error = ready(bot, initial_requests[seat], BOOT_TIMEOUT)
        if error is not None:
            pending[seat] = error
    if observe is not None:
        observe(game)
    while game.reason is None:
        forfeits, pending = pending, {}
        requests = {}
        for tank in game.alive():
            seat = tank.id
            if seat in forfeits:
                continue
            if bots[seat].disconnected:
                forfeits[seat] = bots[seat].failure()
            elif game.tick == due_at[seat]:
                requests[seat] = bots[seat].send(game.snapshot(seat))
        for seat, request in requests.items():
            message, error = bots[seat].receive(request, timeout, game.tick)
            action = IDLE
            if error is None:
                try:
                    action = Action.parse(message, game.tick, rules.round_limit_ticks - game.tick)
                except ValueError:
                    error = "invalid_action"
            failures[seat] = failures[seat] + 1 if error else 0
            if on_decision is not None:
                on_decision(seat, game.tick, getattr(bots[seat], "last_latency_ms", None), error)
            if error == "process_exit" or failures[seat] >= FAILURE_LIMIT:
                forfeits[seat] = error
            else:
                held[seat] = action
                due_at[seat] = game.tick + action.hold_ticks
        penalties.update(forfeits)
        if on_step is not None:
            on_step(game, held, forfeits)
        game.step(held, forfeits)
        if observe is not None:
            observe(game)
    ending = []
    for seat, bot in enumerate(bots):
        score = game.scores[seat]
        ending.append(bot.send({
            "type": "end", "tick": game.tick, "reason": game.reason,
            "self_state": game.tanks[seat].state,
            "score_num": score.numerator, "score_den": score.denominator,
        }))
    for ticket in ending:
        if ticket is not None:
            ticket.sent.wait(0.05)
    return {
        "round": plan.number, "map_seed": plan.map_seed, "item_seed": plan.item_seed,
        "spawns": plan.arena.spawns, "forfeits": penalties, "result": result(game),
    }


def result(game):
    scores = [[game.scores[seat].numerator, game.scores[seat].denominator]
              for seat in range(len(game.tanks))]
    return {
        "tick": game.tick, "reason": game.reason, "scores": scores,
        "states": [tank.state for tank in game.tanks],
    }


def tally(rounds, seats):
    totals = [sum((Fraction(*record["result"]["scores"][seat]) for record in rounds), Fraction(0))
              for seat in range(seats)]
    return [[score.numerator, score.denominator] for score in totals]


def run_match(entries, seed, rules, round_count, *, trusted, image=None):
    if len(entries) not in PLAYER_COUNTS or len({e.name.casefold() for e in entries}) != len(entries):
        raise ValueError("enter 2 to 4 strategies with distinct names")
    if round_count < 1:
        raise ValueError("rounds must be positive")
    if not trusted:
        require_isolation(image)
    rounds = []
    with ExitStack() as staging:
        sources = [e.script if trusted else staging.enter_context(stage_strategy(e)) for e in entries]
        for plan in schedule(seed, len(entries), round_count):
            with ExitStack() as running:
                bots = []
                for source in sources:
                    bot = trusted_bot(source) if trusted else isolated_bot(source, image)
                    running.callback(bot.close)
                    bots.append(bot)
                rounds.append(play_round(plan, rules, bots))
    return {
        "engine": __version__, "ruleset": RULESET, "rules": rules.public(),
        "status": "local_trial" if trusted else "isolated_match",
        "seed": seed, "image": None if trusted else image,
        "entries": [{"name": entry.name, "script": entry.script.name, "commit": entry.commit} for entry in entries],
        "rounds": rounds,
        "totals": tally(rounds, len(entries)),
    }


def write_text(path, text):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(text)
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def save_result(path, summary):
    write_text(path, json.dumps(summary, ensure_ascii=False, allow_nan=False, indent=2))
