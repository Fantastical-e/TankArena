from dataclasses import dataclass

MAX_ACTION_BYTES = 4096


@dataclass(frozen=True)
class Action:
    move: int = 0
    turn: int = 0
    fire: bool = False
    use_item: bool = False
    hold_ticks: int = 1
    missile_move: int = 0
    missile_turn: int = 0

    @classmethod
    def parse(cls, message, tick, time_left):
        if not isinstance(message, dict) or set(message) != {
            "type", "tick", "move", "turn", "fire", "use_item", "hold_ticks", "missile_move", "missile_turn",
        }:
            raise ValueError("unexpected action fields")
        if message["type"] != "action" or type(message["tick"]) is not int or message["tick"] != tick:
            raise ValueError("unexpected action tick")
        if any(type(message[key]) is not int or message[key] not in (-1, 0, 1)
               for key in ("move", "turn", "missile_move", "missile_turn")):
            raise ValueError("movement and turn controls must be -1, 0 or 1")
        if any(type(message[key]) is not bool for key in ("fire", "use_item")):
            raise ValueError("fire and use_item must be booleans")
        if type(message["hold_ticks"]) is not int or not 1 <= message["hold_ticks"] <= time_left:
            raise ValueError("hold_ticks must fit within the rest of the round")
        return cls(**{key: value for key, value in message.items() if key not in ("type", "tick")})

    def message(self, tick):
        return {
            "type": "action", "tick": tick, "move": self.move, "turn": self.turn,
            "fire": self.fire, "use_item": self.use_item,
            "hold_ticks": self.hold_ticks, "missile_move": self.missile_move,
            "missile_turn": self.missile_turn,
        }


IDLE = Action()
