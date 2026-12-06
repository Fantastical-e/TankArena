from dataclasses import dataclass

MAX_ACTION_BYTES = 4096


@dataclass(frozen=True)
class Action:
    move: int = 0
    turn: int = 0
    fire: bool = False
    use_item: bool = False

    @classmethod
    def parse(cls, message, tick):
        if not isinstance(message, dict) or set(message) != {
            "type", "tick", "move", "turn", "fire", "use_item",
        }:
            raise ValueError("unexpected action fields")
        if message["type"] != "action" or type(message["tick"]) is not int or message["tick"] != tick:
            raise ValueError("unexpected action tick")
        if any(type(message[key]) is not int or message[key] not in (-1, 0, 1)
               for key in ("move", "turn")):
            raise ValueError("move and turn must be -1, 0 or 1")
        if any(type(message[key]) is not bool for key in ("fire", "use_item")):
            raise ValueError("fire and use_item must be booleans")
        return cls(message["move"], message["turn"], message["fire"], message["use_item"])

    def message(self, tick):
        return {
            "type": "action", "tick": tick, "move": self.move, "turn": self.turn,
            "fire": self.fire, "use_item": self.use_item,
        }


IDLE = Action()
