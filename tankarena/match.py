from contextlib import ExitStack
from dataclasses import dataclass
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
import json
import os

from . import __version__
from .engine import Game
from .maps import ArenaMap, derive_seed, make_map, spawn_order
from .protocol import Action, IDLE
from .rules import BulletRules, PowerupRules, PROTOCOL, RULESET, Rules, TankRules
from .runner import isolated_bot, require_isolation, stage_strategy, trusted_bot

FORMAT = 1
BOOT_TIMEOUT = 2.0
DECISION_TIMEOUT = 0.05
FAILURE_LIMIT = 3


@dataclass(frozen=True)
class RoundPlan:
    group: int
    rotation: int
    arena: ArenaMap
    map_seed: int
    item_seed: int
    seats: tuple
    bot_seeds: tuple

    @property
    def identifier(self):
        return f"{self.map_seed}-{self.rotation + 1}"


def schedule(seed, size, groups):
    for index in range(groups):
        group_seed = derive_seed(seed, f"group:{index}")
        map_seed = derive_seed(group_seed, "map")
        arena = make_map(map_seed, size)
        item_seed = derive_seed(group_seed, "items")
        for rotation in range(size):
            seats = spawn_order(group_seed, size, rotation)
            # The provided seeds are independent of the arena and loot generators.
            bot_seeds = tuple(derive_seed(group_seed, f"bot:{rotation}:{i}") % (2 ** 53)
                              for i in range(size))
            yield RoundPlan(index + 1, rotation, arena, map_seed, item_seed, seats, bot_seeds)


def ready(bot, request, timeout):
    message, error = bot.receive(request, timeout)
    if error is not None:
        return error
    if (message != {"type": "ready", "protocol": PROTOCOL}
            or type(message["protocol"]) is not int):
        return "invalid_ready"
    return None


def play_round(plan, rules, bots, timeout=DECISION_TIMEOUT):
    game = Game(plan.arena, rules, plan.seats, plan.item_seed)
    failures = [0] * len(bots)
    history = []
    events = []
    pending = {}
    held = {}
    initial_requests = []
    for seat, bot in enumerate(bots):
        initial_requests.append(bot.send({
            "type": "init", "protocol": PROTOCOL, "self_id": seat, "match_id": plan.identifier,
            "bot_seed": plan.bot_seeds[seat], "arena": plan.arena.public(), "rules": rules.public(),
        }))
    for seat, bot in enumerate(bots):
        error = ready(bot, initial_requests[seat], BOOT_TIMEOUT)
        if error is not None:
            pending[seat] = error
    while game.reason is None:
        forfeits = {}
        if game.tick % rules.decision_step == 0:
            held = {}
            forfeits, pending = pending, {}
            requests = {}
            for tank in game.alive():
                if tank.id not in forfeits:
                    requests[tank.id] = bots[tank.id].send(game.snapshot(tank.id))
            for seat, request in requests.items():
                message, error = bots[seat].receive(request, timeout, game.tick)
                action = IDLE
                if error is None:
                    try:
                        action = Action.parse(message, game.tick)
                    except ValueError:
                        error = "invalid_action"
                failures[seat] = failures[seat] + 1 if error else 0
                if error == "process_exit" or failures[seat] >= FAILURE_LIMIT:
                    forfeits[seat] = error
                else:
                    held[seat] = action
            history.append({"tick": game.tick,
                            "controls": {str(seat): action.message(game.tick) for seat, action in held.items()},
                            "forfeits": {str(seat): reason for seat, reason in forfeits.items()}})
        events.extend(game.step(held, forfeits))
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
    final = result(game, events)
    return {
        "group": plan.group, "rotation": plan.rotation + 1, "arena": plan.arena.record(),
        "map_seed": plan.map_seed, "item_seed": plan.item_seed, "seats": plan.seats,
        "actions": history, "events": events, "result": final,
    }


def result(game, events):
    scores = [[game.scores[seat].numerator, game.scores[seat].denominator]
              for seat in range(len(game.tanks))]
    return {
        "tick": game.tick, "reason": game.reason, "scores": scores,
        "states": [tank.state for tank in game.tanks],
        "digest": digest([game.snapshot(spectator=True), events]),
    }


def digest(data):
    encoded = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return sha256(encoded).hexdigest()


def tally(rounds, seats):
    totals = [sum((Fraction(*record["result"]["scores"][seat]) for record in rounds), Fraction(0))
              for seat in range(seats)]
    return [[score.numerator, score.denominator] for score in totals]


def verify_recording(recording):
    for index in range(len(recording["rounds"])):
        replay_round(recording, index)
    if tally(recording["rounds"], len(recording["entries"])) != recording["totals"]:
        raise ValueError("recording totals do not match the round results")


def restore_rules(data):
    return Rules(
        ticks_per_second=data["ticks_per_second"], decision_step=data["decision_step"],
        round_limit_ticks=data["round_limit_ticks"], powerups_enabled=data["powerups_enabled"],
        tank=TankRules(**data["tank"]), bullet=BulletRules(**data["bullet"]),
        powerups=PowerupRules(**data["powerups"]),
    )


def replay_round(recording, selected, capture=False):
    record = recording["rounds"][selected]
    rules = restore_rules(recording["rules"])
    game = Game(ArenaMap.restore(record["arena"]), rules, record["seats"], record["item_seed"])
    frames = [[game.snapshot(spectator=True), []]] if capture else None
    decisions = iter(record["actions"])
    held = {}
    events = []
    while game.reason is None:
        forfeits = {}
        if game.tick % rules.decision_step == 0:
            decision = next(decisions, None)
            if decision is None or decision["tick"] != game.tick:
                raise ValueError(f"recording is missing actions at tick {game.tick}")
            held = {int(seat): Action.parse(action, game.tick)
                    for seat, action in decision["controls"].items()}
            forfeits = {int(seat): outcome for seat, outcome in decision["forfeits"].items()}
        step_events = game.step(held, forfeits)
        events.extend(step_events)
        if capture:
            frames.append([game.snapshot(spectator=True), step_events])
    if (next(decisions, None) is not None or result(game, events) != record["result"]
            or digest(events) != digest(record["events"])):
        raise ValueError(f"replay verification failed for round {selected + 1}")
    return frames


def run_match(entries, seed, rules, groups, *, trusted, image=None, single=False):
    if len(entries) < 2 or len({e.name.casefold() for e in entries}) != len(entries):
        raise ValueError("enter at least two strategies with distinct names")
    if groups < 1:
        raise ValueError("groups must be positive")
    if not trusted:
        if single:
            raise ValueError("formal matches require a complete spawn rotation")
        require_isolation(image)
    rounds = []
    with ExitStack() as staging:
        sources = [e.directory if trusted else staging.enter_context(stage_strategy(e)) for e in entries]
        for plan in schedule(seed, len(entries), groups):
            with ExitStack() as running:
                bots = []
                for source in sources:
                    bot = trusted_bot(source) if trusted else isolated_bot(source, image)
                    running.callback(bot.close)
                    bots.append(bot)
                rounds.append(play_round(plan, rules, bots))
            if single:
                break
    return {
        "format": FORMAT, "engine": __version__, "ruleset": RULESET, "rules": rules.public(),
        "status": "local_trial" if trusted else "isolated_match",
        "seed": seed, "image": None if trusted else image,
        "entries": [{"name": entry.name, "commit": entry.commit} for entry in entries],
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


def save_recording(path, recording):
    write_text(path, json.dumps(recording, ensure_ascii=False, allow_nan=False, separators=(",", ":")))


def load_recording(path):
    with Path(path).open(encoding="utf-8") as file:
        data = json.load(file)
    if data.get("format") != FORMAT or data.get("engine") != __version__ or data.get("ruleset") != RULESET:
        raise ValueError("recording uses a different TankArena engine or format")
    if not data.get("rounds"):
        raise ValueError("recording has no rounds")
    return data
